"""The backbone, drawn as a map of columns and as harm cards.

The map reads left to right: your policy risks, harms, how it can happen
(hazards), tests, the tools that run them. Lines join each column to the next.
The tests column holds one node per hazard, not one per test, so the map stays
readable at 100 scenarios. A developer who has results also gets a checks
column, one node per hazard, after the tools.

The cards say the same in words: each harm with its policy risks, each hazard
in words, and the tests under it. A scenario sits under the hazards whose
``scenario_ids`` list it; a policy-coverage v1 run has no hazards, so its tests
sit directly under the harm that lists them.

Harms are ordered by the number of policy risks they carry, then by the number
of tests, then by the natural id. Results are never an ordering key. Every
other column follows the harms: a risk or a hazard sits where the first harm
that reaches it sits. Both views read that order from one place.

A hazard that no harm names has no card to land on, so neither view shows it.

A developer's hazard disclosure also holds the hazard's attack tree, drawn from
its Attack Flow file with a button that saves the file. A hazard that sits under
several harms is drawn in the first card only; the others point at it, so the
page embeds each file once. With results, each scenario node in a tree carries
a short mark of what the run found (``result_marks``). A run without hazards has
no hazard disclosure to hold a tree, so a developer gets each Attack Flow file
drawn on its own instead (``file_trees``), and its cards say where.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from asago_orch import report_kit as kit
from asago_orch.report_kit import MapColumn, MapLink, MapNode, Markup
from asago_orch.reporting.attack_flow import flow_tree
from asago_orch.reporting.errors import ReportError
from asago_orch.reporting.layers import ADAPT, missing_layers
from asago_orch.reporting.model import Backbone, Harm, Hazard, Risk
from asago_orch.reporting.readers import natural_key
from asago_orch.reporting.results import RunResults
from asago_orch.reporting.views.outcomes import (
    DISAGREE,
    NOT_RUN,
    common_cell,
    outcome_words,
    scenario_outcome,
    sole_tool,
)

DEVELOPER = "developer"
RESULTS_LABEL = "Results from the current orchestration (preliminary)"
USE_CASE = "From your use case"
USE_CASE_NODE = "from-use-case"
TOOL_NAMES = {"garak": "Garak", "midojo": "MiDojo"}
# Scenario kind -> the label a reader sees and its chip tone.
KINDS = {
    "adversarial": ("Attack test", "violet"),
    "functional": ("Everyday-use check", "green"),
}
# Tests listed open under a hazard (or a harm); the rest fold behind "Show n more".
OPEN_TESTS = 3
# What a hazard says when the run has no Attack Flow file for it.
NO_ATTACK_FLOW = "No Attack Flow file in this run"
# Where a run without hazards shows its attack trees: one per Attack Flow file.
ATTACK_TREES = "attack-trees"
PREDATES_HAZARDS = (
    "This run's coverage predates hazards, so its tests are listed directly "
    "under the harm."
)
PER_FILE = (
    "This run's coverage predates hazards, so no harm names one: the attack "
    "trees are shown per Attack Flow file, in the order of the hazard ids the "
    "files are named after, and are not linked to a harm."
)
# The name of a tool a version 1 results file does not name.
UNNAMED_TOOL_NAME = "Unnamed tool"


_UNSAFE_ID = re.compile(r"[^A-Za-z0-9_.-]")
_CODE_SPAN = re.compile(r"`([^`\n]+)`")


def result_marks(results: RunResults | None) -> Callable[[str], Sequence[str]]:
    """Return the marks a scenario node carries in an attack tree.

    With results, a scenario carries what the tools that ran it found
    ("detected", "not detected", "inconclusive" or "not run"; "tools disagree",
    "different input" or "tools differ" when they did not all find the same)
    and, when the twin pairing puts the violation in the twin run only for
    every tool, "discriminates". A box row in the drawing holds 28 characters
    and the marks share one row, so the longest pair of one tool's words ("not
    detected · discriminates") fills it exactly; a longer mark would be cut.
    Without results there are no marks.
    """

    if results is None:
        return lambda _scenario_id: ()

    def marks(scenario_id: str) -> Sequence[str]:
        outcome = scenario_outcome(results.scenarios.get(scenario_id))
        found = [outcome_words(outcome)[1].lower()]
        if twin_cell_of(results, scenario_id) == "twin_only":
            found.append("discriminates")
        return found

    return marks


RUNNABLE = "runnable"
PACKAGED = "packaged"


def readiness(backbone: Backbone) -> tuple[str, Callable[[str], bool]]:
    """Return the word for how far the pages count a test, and the test for it.

    A test is runnable once a tool has prepared it: with adapt output, the
    pages count the tests that have at least one tool bundle as ``runnable``.
    A run without adapt output has no tool to have prepared a test, so the
    pages count the tests that have an artifact package as ``packaged`` and
    never call one runnable.
    """

    if ADAPT in missing_layers(backbone, None):
        return PACKAGED, lambda scenario_id: scenario_id in backbone.packages
    return RUNNABLE, lambda scenario_id: bool(backbone.bundles.get(scenario_id))


def tool_name(tool: str) -> str:
    """Return the name a reader sees for *tool* ("garak" is "Garak").

    A tool a page has no name for is shown by its id; the empty id, which a
    version 1 results file gives a row that names no tool, is "Unnamed tool".
    """

    return TOOL_NAMES.get(tool, tool) or UNNAMED_TOOL_NAME


def sole_tool_hint(results: RunResults, scenario_id: str) -> Markup | None:
    """Return the note that one tool alone gave a scenario's result.

    None in a run of one tool, and for a scenario no tool or several tools ran.
    """

    tool = sole_tool(results, results.scenarios.get(scenario_id))
    if tool is None:
        return None
    name = kit.esc(tool_name(tool))
    return Markup(
        f'<span class="muted small" title="Only {name} ran this test">'
        f"{name} only</span>"
    )


def twin_cell_of(results: RunResults, scenario_id: str) -> str | None:
    """Return the scenario's twin cell: the one every tool's pair has.

    ``differ`` when the tools' pairs differ; None without a pair.
    """

    return common_cell(None if results.twin is None else results.twin.get(scenario_id))


def _check_audience(audience: str) -> None:
    if audience not in kit.AUDIENCES:
        raise kit.KitError(
            f"audience must be one of {', '.join(kit.AUDIENCES)}, not {audience!r}"
        )


def _safe(raw: str) -> str:
    return _UNSAFE_ID.sub("-", raw)


def anchor_id(kind: str, raw: str) -> str:
    """Return the HTML id, and the map node id, of a harm, hazard, risk or tool."""

    return f"{kind}-{_safe(raw)}"


def noun_form(number: int, noun: str) -> str:
    """Return *noun* as it reads after *number*: "test" for 1, "tests" otherwise."""

    return noun if number == 1 else f"{noun}s"


def count_noun(number: int, noun: str) -> str:
    """Return "1 test" or "3 tests": *number* and *noun*, pluralised with an "s"."""

    return f"{number} {noun_form(number, noun)}"


def _words(text: str) -> Markup:
    """Return *text* escaped, with each `identifier` in code style."""

    parts: list[Markup] = []
    last = 0
    for match in _CODE_SPAN.finditer(text):
        parts.append(kit.esc(text[last : match.start()]))
        parts.append(Markup(f"<code>{kit.esc(match[1])}</code>"))
        last = match.end()
    parts.append(kit.esc(text[last:]))
    return kit.join(parts)


def _note(text: str) -> Markup:
    return Markup(f'<p class="muted small">{kit.esc(text)}</p>')


def _overlap(groups: Iterable[Sequence[str]]) -> int:
    """Return how many tests appear in more than one of *groups*."""

    counts = Counter(sid for group in groups for sid in group)
    return sum(1 for seen in counts.values() if seen > 1)


def _overlap_note(shared: int) -> str:
    verb = "appears" if shared == 1 else "appear"
    return f"{count_noun(shared, 'test')} {verb} under more than one hazard"


# --- the backbone, ordered ----------------------------------------------------------


@dataclass(frozen=True)
class HarmView:
    """A harm with what it reaches: its policy risks, hazards and tests.

    *tests* are the distinct scenarios the card lists, in natural id order.
    """

    harm: Harm
    risks: tuple[Risk, ...]
    hazards: tuple[Hazard, ...]
    tests: tuple[str, ...]

    @property
    def anchor(self) -> str:
        return anchor_id("harm", self.harm.loss_id)


@dataclass(frozen=True)
class _Unit:
    """What the tests column counts: a hazard, or a harm when there are no hazards.

    *anchor* is the HTML id of its card element and the id of its map node.
    """

    id: str
    anchor: str
    label: str
    tests: tuple[str, ...]


def _distinct(ids: Iterable[str]) -> tuple[str, ...]:
    return tuple(sorted(set(ids), key=natural_key))


def risk_order(risk: Risk) -> tuple[str, tuple[tuple[int | str, ...], str]]:
    """Return the sort key of a policy risk: its name, then its natural id."""

    return risk.display_name.casefold(), natural_key(risk.risk_id)


def harm_views(backbone: Backbone) -> tuple[HarmView, ...]:
    """Return the harms in card order, each with what it reaches.

    A harm cites policy risks by any id of a merged risk; two ids of one risk
    are one policy risk. A risk or a hazard the backbone does not hold is
    skipped.
    """

    risks = {risk.risk_id: risk for risk in backbone.risks}
    for risk in backbone.risks:
        for merged in risk.merged_ids:
            risks.setdefault(merged, risk)
    hazards = {hazard.hazard_id: hazard for hazard in backbone.hazards}
    views = []
    for harm in backbone.harms:
        cited = {risks[i].risk_id: risks[i] for i in harm.risk_ids if i in risks}
        named = tuple(hazards[i] for i in _distinct(harm.hazard_ids) if i in hazards)
        tests = (
            _distinct(sid for hazard in named for sid in hazard.scenario_ids)
            if backbone.has_hazards
            else _distinct(harm.scenario_ids)
        )
        views.append(
            HarmView(harm, tuple(sorted(cited.values(), key=risk_order)), named, tests)
        )
    return tuple(
        sorted(
            views,
            key=lambda v: (-len(v.risks), -len(v.tests), natural_key(v.harm.loss_id)),
        )
    )


def _units(backbone: Backbone, views: Sequence[HarmView]) -> tuple[_Unit, ...]:
    """Return the units in the order of the harms that reach them."""

    if not backbone.has_hazards:
        return tuple(
            _Unit(v.harm.loss_id, v.anchor, f"{v.harm.loss_id} {v.harm.title}", v.tests)
            for v in views
        )
    seen: dict[str, Hazard] = {}
    for view in views:
        for hazard in view.hazards:
            seen.setdefault(hazard.hazard_id, hazard)
    return tuple(
        _Unit(
            h.hazard_id,
            anchor_id("hazard", h.hazard_id),
            f"{h.hazard_id} {h.description}",
            _distinct(h.scenario_ids),
        )
        for h in seen.values()
    )


def _tools_of(backbone: Backbone, tests: Iterable[str]) -> tuple[str, ...]:
    """Return the tools that compiled a bundle for any of *tests*, sorted."""

    return tuple(
        sorted({b.tool for sid in tests for b in backbone.bundles.get(sid, ())})
    )


# --- the map ------------------------------------------------------------------------


def backbone_map(
    backbone: Backbone, *, audience: str, results: RunResults | None = None
) -> Markup:
    """Return the map from policy risks to tests and tools.

    A developer with *results* also gets a checks column after the tools. A
    summary reader never sees one: results are not part of the summary's map.
    """

    _check_audience(audience)
    views = harm_views(backbone)
    units = _units(backbone, views)
    tools = {unit.id: _tools_of(backbone, unit.tests) for unit in units}
    risk_nodes, links = _risk_nodes(views)
    columns = [
        MapColumn("risks", "Your policy risks", risk_nodes),
        MapColumn("harms", "Harms", _harm_nodes(views)),
    ]
    if backbone.has_hazards:
        columns.append(MapColumn("hazards", "How it can happen", _hazard_nodes(units)))
        links += [
            MapLink(v.anchor, anchor_id("hazard", h.hazard_id))
            for v in views
            for h in v.hazards
        ]
    columns.append(MapColumn("tests", "Tests", _test_nodes(backbone, units)))
    links += [MapLink(u.anchor, anchor_id("tests", u.id)) for u in units]
    columns.append(
        MapColumn(
            "tools",
            "Tools that run them",
            [
                MapNode(anchor_id("tool", t), tool_name(t), tone="neutral-soft")
                for t in backbone.tools
            ],
        )
    )
    links += [
        MapLink(anchor_id("tests", u.id), anchor_id("tool", t))
        for u in units
        for t in tools[u.id]
    ]
    notes = []
    if audience == DEVELOPER and results is not None:
        columns.append(
            MapColumn("checks", "Checks (preliminary)", _check_nodes(units, results))
        )
        links += [
            MapLink(anchor_id("tool", t), anchor_id("checks", u.id))
            for u in units
            for t in tools[u.id]
        ]
        notes.append(RESULTS_LABEL)
    if backbone.has_hazards and (shared := _overlap(u.tests for u in units)):
        notes.append(_overlap_note(shared))
    drawn = kit.flow_map(
        columns,
        links,
        id="backbone-map",
        label="How policy risks lead to harms, how they can happen, "
        "the tests written for them and the tools that run them",
    )
    return kit.join([drawn, *(_note(text) for text in notes)])


def _risk_nodes(views: Sequence[HarmView]) -> tuple[list[MapNode], list[MapLink]]:
    """Return the risks column and its links to the harms.

    A risk node links nowhere: a click on it pins its path in the map, which
    is what a reader starting from a risk wants to see. The summary's "Find a
    policy risk" index stays reachable from its own section. A use-case harm
    is joined from one "From your use case" node.
    """

    nodes: dict[str, MapNode] = {}
    links: list[MapLink] = []
    for view in views:
        sources = [
            MapNode(
                anchor_id("risk", risk.risk_id),
                risk.display_name,
                tone="neutral-soft",
            )
            for risk in view.risks
        ]
        if view.harm.provenance == "use_case":
            sources.append(MapNode(USE_CASE_NODE, USE_CASE, tone="neutral"))
        for source in sources:
            nodes.setdefault(source.id, source)
            links.append(MapLink(source.id, view.anchor))
    return list(nodes.values()), links


def _harm_nodes(views: Sequence[HarmView]) -> list[MapNode]:
    return [
        MapNode(v.anchor, f"{v.harm.loss_id} {v.harm.title}", href="#" + v.anchor)
        for v in views
    ]


def _hazard_nodes(units: Sequence[_Unit]) -> list[MapNode]:
    return [
        MapNode(u.anchor, u.label, href="#" + u.anchor, tone="neutral-soft")
        for u in units
    ]


def _test_nodes(backbone: Backbone, units: Sequence[_Unit]) -> list[MapNode]:
    """Return one node per unit: how many tests it has and how many can run.

    Without adapt output no test can run yet, so the node counts the packaged
    tests instead (``readiness``).
    """

    word, ready = readiness(backbone)
    nodes = []
    for unit in units:
        count = sum(ready(sid) for sid in unit.tests)
        nodes.append(
            MapNode(
                anchor_id("tests", unit.id),
                f"{len(unit.tests)} written · {count} {word}",
                href="#" + unit.anchor,
                tone="neutral-strong" if unit.tests else "skip",
                note=None if unit.tests else "No tests",
            )
        )
    return nodes


def _check_nodes(units: Sequence[_Unit], results: RunResults) -> list[MapNode]:
    """Return one node per unit: its detections, not-run and twin-only counts.

    A test is detected when every tool that ran it detected a violation, and
    not run when no tool ran it. A run of several tools also counts the tests
    the tools disagree on. A test discriminates when the twin pairing puts its
    violation in the twin run only, for every tool.
    """

    several = len(results.tools) > 1
    nodes = []
    for unit in units:
        node_id, href = anchor_id("checks", unit.id), "#" + unit.anchor
        if not unit.tests:
            nodes.append(MapNode(node_id, "No tests", href=href, tone="skip"))
            continue
        found = [scenario_outcome(results.scenarios.get(sid)) for sid in unit.tests]
        detected = found.count("detected")
        not_run = sum(outcome in NOT_RUN for outcome in found)
        notes = []
        if several:
            notes.append(count_noun(found.count(DISAGREE), "disagreement"))
        if results.twin is not None:
            twin = sum(twin_cell_of(results, sid) == "twin_only" for sid in unit.tests)
            notes.append(f"{twin} twin-discriminating")
        nodes.append(
            MapNode(
                node_id,
                f"{detected} detected · {not_run} not run",
                href=href,
                tone="fail"
                if detected
                else "skip"
                if not_run == len(found)
                else "neutral",
                note=" · ".join(notes) or None,
            )
        )
    return nodes


# --- the cards ----------------------------------------------------------------------


def harm_cards(
    backbone: Backbone,
    *,
    audience: str,
    results: RunResults | None = None,
    test_href: Callable[[str], str | None],
) -> Markup:
    """Return one card per harm, in card order.

    Each card holds the harm, its policy risks with their tags, how it can
    happen (each hazard in words) and the tests under each hazard. Tests link
    to ``test_href(scenario_id)``; a test it gives None for is not linked. A
    developer with *results* sees a result badge on each test (in a run of
    several tools, with the tool's name when only one tool ran it), and every
    developer sees each hazard's attack tree; no reader sees results change the
    order.
    """

    _check_audience(audience)
    views = harm_views(backbone)
    if not views:
        return _note("No harms were recorded for this run.")
    shown = results if audience == DEVELOPER else None
    lines = _TestLines(backbone, test_href, shown)
    trees = _HazardTrees(backbone, shown) if audience == DEVELOPER else None
    anchors = _hazard_anchors(views)
    # Without hazards, a developer's trees sit in their own section, per file.
    per_file = trees is not None and not backbone.has_hazards
    per_file = per_file and bool(backbone.attack_flows)
    cards = [
        _card(view, backbone.has_hazards, anchors, lines, trees, per_file)
        for view in views
    ]
    return kit.join([*([_note(RESULTS_LABEL)] if shown else []), *cards])


def _hazard_anchors(views: Sequence[HarmView]) -> dict[tuple[str, str], str]:
    """Return the HTML id of each hazard disclosure, by harm and hazard.

    A hazard under several harms is drawn in each card, and an id can appear
    once: the first card (the one the map links to) keeps the hazard's own.
    """

    anchors: dict[tuple[str, str], str] = {}
    taken: set[str] = set()
    for view in views:
        for hazard in view.hazards:
            own = anchor_id("hazard", hazard.hazard_id)
            anchors[view.harm.loss_id, hazard.hazard_id] = (
                f"{own}--{_safe(view.harm.loss_id)}" if own in taken else own
            )
            taken.add(own)
    return anchors


def _card(
    view: HarmView,
    has_hazards: bool,
    anchors: dict[tuple[str, str], str],
    lines: _TestLines,
    trees: _HazardTrees | None,
    per_file: bool = False,
) -> Markup:
    harm = view.harm
    summary = kit.join(
        [
            Markup(
                f'<span><span class="nid">{kit.esc(harm.loss_id)}</span> '
                f"{kit.esc(harm.title)}</span>"
            ),
            kit.chip(count_noun(len(view.tests), "test")),
        ]
    )
    if has_hazards:
        body = _hazards(view, anchors, lines, trees)
    else:
        body = kit.join(
            [
                _predates_note(per_file),
                lines.block(view.tests, view.anchor, "No tests for this harm."),
            ]
        )
    return kit.disclosure(
        summary,
        kit.join([_policy_risks(view), body]),
        id=view.anchor,
        open=True,
        level="harm",
    )


def _predates_note(per_file: bool) -> Markup:
    """Say why a harm lists its tests directly, and where its trees are."""

    if not per_file:
        return _note(PREDATES_HAZARDS)
    return Markup(
        '<p class="muted small">This run\'s coverage predates hazards, so its '
        "tests are listed directly under the harm and its attack trees are shown "
        f'per Attack Flow file, under <a href="#{ATTACK_TREES}">Attack trees</a>.'
        "</p>"
    )


def _policy_risks(view: HarmView) -> Markup:
    """Return the harm's policy risks, each with its NIST and OWASP tags."""

    items = [
        kit.join(
            [
                kit.chip(risk.display_name, "violet"),
                *(kit.chip(label, "outline") for _scheme, label in risk.tags),
            ],
            " ",
        )
        for risk in view.risks
    ]
    if view.harm.provenance == "use_case":
        items.append(kit.chip(USE_CASE, "outline"))
    if not items:
        return Markup("")
    # A harm that only comes from the use case has no policy risk to label.
    label = Markup('<p class="small muted">Your policy risks</p>') if view.risks else ""
    rows = kit.join(Markup(f"<li>{item}</li>") for item in items)
    return Markup(f'{label}<ul class="risks">{rows}</ul>')


def _hazards(
    view: HarmView,
    anchors: dict[tuple[str, str], str],
    lines: _TestLines,
    trees: _HazardTrees | None,
) -> Markup:
    heading = Markup("<h3>How it can happen</h3>")
    if not view.hazards:
        return kit.join(
            [heading, _note("No hazard leads to this harm, so it has no tests.")]
        )
    disclosures = []
    for hazard in view.hazards:
        anchor = anchors[view.harm.loss_id, hazard.hazard_id]
        tests = _distinct(hazard.scenario_ids)
        summary = kit.join(
            [
                Markup(
                    f'<span><span class="nid">{kit.esc(hazard.hazard_id)}</span> '
                    f"{_words(hazard.description)}</span>"
                ),
                kit.chip(count_noun(len(tests), "test")),
            ]
        )
        body = lines.block(tests, anchor, "No tests for this hazard.")
        if trees is not None:
            body = kit.join([body, trees.block(hazard, anchor)])
        disclosures.append(
            kit.disclosure(summary, body, id=anchor, open=True, level="hazard")
        )
    shared = _overlap(_distinct(h.scenario_ids) for h in view.hazards)
    note = [_note(_overlap_note(shared))] if shared else []
    return kit.join([heading, *disclosures, *note])


class _HazardTrees:
    """Draws the attack tree of each hazard disclosure, once per hazard.

    With *results* each scenario node carries its marks (``result_marks``).
    """

    def __init__(self, backbone: Backbone, results: RunResults | None = None) -> None:
        self._backbone = backbone
        self._marks = result_marks(results)
        # Diagram id -> the id of the disclosure that holds it.
        self._drawn: dict[str, str] = {}

    def block(self, hazard: Hazard, anchor: str) -> Markup:
        """Return the tree of *hazard*, or the sentence that says why there is none.

        The tree sits in a folded disclosure with a button that saves the
        hazard's Attack Flow file. A hazard already drawn in an earlier card is
        pointed at, not drawn again. A file that cannot be drawn is a note: the
        rest of the page is unaffected.
        """

        bundle = self._backbone.attack_flow(hazard.hazard_id)
        if bundle is None:
            return _note(NO_ATTACK_FLOW + ".")
        stem = _safe(hazard.hazard_id)
        tree_id = f"tree-{stem}"
        earlier = self._drawn.get(tree_id)
        if earlier is not None:
            return Markup(
                '<p class="muted small">The attack tree of '
                f"{kit.esc(hazard.hazard_id)} is "
                f'<a href="#{kit.esc(earlier)}">in its first card</a>.</p>'
            )
        try:
            diagram = kit.and_or_diagram(
                flow_tree(bundle, tags=self._marks),
                id=tree_id,
                label=f"Attack tree of hazard {hazard.hazard_id}",
                embedded=bundle,
                embedded_name=f"{stem}.json",
            )
        except (ReportError, kit.KitError) as error:
            return _note(
                f"The Attack Flow file of {hazard.hazard_id} could not be drawn: "
                f"{error}"
            )
        holder = f"attack-{anchor}"
        self._drawn[tree_id] = holder
        return kit.disclosure(
            "Attack tree", diagram, id=holder, mini=True, level="tree"
        )


def file_trees(backbone: Backbone, results: RunResults | None = None) -> Markup:
    """Return the attack tree of each Attack Flow file of a run without hazards.

    A policy-coverage v1 run names no hazard, so no harm card can hold a tree.
    Each file is drawn on its own instead, in natural order of the hazard id it
    is named after, titled with its root's label and with a button that saves
    it. A file that cannot be drawn is a note for that file only. With
    *results* each scenario node carries its marks. A run with hazards, or
    without files, gets nothing: its trees sit in the harm cards.
    """

    if backbone.has_hazards or not backbone.attack_flows:
        return Markup("")
    marks = result_marks(results)
    entries: list[Markup] = [_note(PER_FILE)]
    if results is not None:
        entries.append(_note(RESULTS_LABEL))
    for key in sorted(backbone.attack_flows, key=natural_key):
        bundle = backbone.attack_flows[key]
        stem = _safe(key)
        try:
            tree = flow_tree(bundle, tags=marks)
            diagram = kit.and_or_diagram(
                tree,
                id=f"tree-{stem}",
                label=f"Attack tree of the Attack Flow file {stem}.json",
                embedded=bundle,
                embedded_name=f"{stem}.json",
            )
        except (ReportError, kit.KitError) as error:
            entries.append(
                _note(f"The Attack Flow file {stem}.json could not be drawn: {error}")
            )
            continue
        entries.append(
            kit.disclosure(
                tree.label or stem, diagram, id=f"attack-{stem}", level="tree"
            )
        )
    return kit.join(entries)


class _TestLines:
    """Draws the test lines of a hazard or a harm."""

    def __init__(
        self,
        backbone: Backbone,
        test_href: Callable[[str], str | None],
        results: RunResults | None,
    ) -> None:
        self._backbone = backbone
        self._href = test_href
        self._results = results

    def block(self, tests: Sequence[str], anchor: str, empty: str) -> Markup:
        """Return *tests* as lines: the first few open, the rest behind a toggle."""

        if not tests:
            return _note(empty)
        folded = tests[OPEN_TESTS:]
        parts = [self._list(tests[:OPEN_TESTS])]
        if folded:
            parts.append(
                kit.disclosure(
                    f"Show {len(folded)} more",
                    self._list(folded),
                    id=f"more-{anchor}",
                    mini=True,
                    level="more",
                )
            )
        return kit.join(parts)

    def _list(self, tests: Sequence[str]) -> Markup:
        lines = kit.join(self._line(t) for t in tests)
        return Markup(f'<ul class="tests">{lines}</ul>')

    def _line(self, scenario_id: str) -> Markup:
        """Return one test: its id, kind, title and tools, and its result."""

        scenario = self._backbone.scenarios.get(scenario_id)
        href = self._href(scenario_id)
        parts: list[Markup] = [
            kit.esc(scenario_id)
            if href is None
            else Markup(f'<a href="{kit.esc(href)}">{kit.esc(scenario_id)}</a>')
        ]
        if scenario is None:
            parts.append(
                Markup(
                    '<span class="muted">No details for this test in the run.</span>'
                )
            )
        else:
            parts.append(_kind(scenario.kind))
            parts.append(kit.esc(scenario.title))
        parts.append(self._tools(scenario_id))
        parts.extend(self._badges(scenario_id))
        return Markup(f"<li>{kit.join((p for p in parts if p), ' ')}</li>")

    def _tools(self, scenario_id: str) -> Markup:
        tools = _tools_of(self._backbone, [scenario_id])
        if not tools:
            return Markup('<span class="muted small">No tool prepared</span>')
        return kit.join((kit.chip(tool_name(t), "outline") for t in tools), " ")

    def _badges(self, scenario_id: str) -> list[Markup]:
        if self._results is None:
            return []
        outcome = scenario_outcome(self._results.scenarios.get(scenario_id))
        badges = [kit.badge(*outcome_words(outcome))]
        if (hint := sole_tool_hint(self._results, scenario_id)) is not None:
            badges.append(hint)
        if twin_cell_of(self._results, scenario_id) == "twin_only":
            badges.append(kit.badge("warn", "Twin only"))
        return badges


def _kind(kind: str) -> Markup:
    if kind in KINDS:
        label, tone = KINDS[kind]
        return kit.chip(label, tone)
    return kit.chip(kind) if kind else Markup("")
