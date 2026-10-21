"""The scenario trace: everything the report knows about one scenario, in one panel.

A developer reads this instead of fetching files from the machine that ran the
pipeline. The trace is a disclosure whose id is the scenario id, so the
scenario table and the harm cards land on it. Its parts run in this order:

1. lineage: policy risk, harm, hazard and unsafe control action, then the
   governing rule beside the failure criterion;
2. the narrative;
3. the Gherkin;
4. the attack tree: the scenario's branch of each hazard's tree (in a run
   without hazards, of each Attack Flow file that holds the scenario);
5. the package, or the author stage's outcome when it made none;
6. the tool bundles, one panel per tool and a note per capability gap;
7. the validation: execution on the safe target and the twin pairing, one row
   per tool with how the tools compare, shown only when the run has results
   and marked as preliminary;
8. the raw files in the run directory, which the page reads without.

A part with nothing to show leaves no trace of itself. With results, the
scenario nodes of the attack tree carry marks of what the run found.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from typing import Any
from urllib.parse import quote

from asago_orch import report_kit as kit
from asago_orch.report_kit import DiagramNode, Markup
from asago_orch.reporting.attack_flow import flow_tree, scenario_branch
from asago_orch.reporting.errors import ReportError
from asago_orch.reporting.layers import AUTHOR, missing_layers
from asago_orch.reporting.model import AuthoringItem, Backbone, Harm, Hazard, Scenario
from asago_orch.reporting.readers import RECEIPT_FILE, natural_key
from asago_orch.reporting.results import RunResults
from asago_orch.reporting.views.backbone import (
    DEVELOPER,
    KINDS,
    NO_ATTACK_FLOW,
    RESULTS_LABEL,
    USE_CASE,
    result_marks,
    tool_name,
)
from asago_orch.reporting.views.bundles import NAMES_NOTE, bundle_panel, gap_note
from asago_orch.reporting.views.funnels import CANONICAL, DEDUPLICATION_DROPS
from asago_orch.reporting.views.package import package_panel
from asago_orch.reporting.views.scenario_table import placements
from asago_orch.reporting.views.validation import executions_panel

TRACE_LEVEL = "trace"
# Where the execute stage's output sits in the run directory.
EXECUTE_OUTPUT = "stages/execute/output"
# Where the author stage's own report sits from a page in ``runs/<id>/report/``.
AUTHOR_REPORT = "../stages/author/output/report/index.html"
NO_AUTHOR_OUTPUT = "No author output in this run."
NO_AUTHORING_RECORD = "No authoring record for this scenario."
# A scenario id the kit accepts as an HTML id.
_HTML_ID = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]*")
_NOT_ID = re.compile(r"[^A-Za-z0-9_.:-]")


def trace_anchor(scenario_id: str) -> str:
    """Return the HTML id of a scenario's trace.

    A scenario id the kit accepts is its own anchor. Any other id gets a
    readable stand-in with a digest of the id, so two such ids never share one.
    """

    if _HTML_ID.fullmatch(scenario_id):
        return scenario_id
    digest = hashlib.sha256(scenario_id.encode("utf-8")).hexdigest()[:8]
    return f"trace-{_NOT_ID.sub('-', scenario_id)}-{digest}"


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _items(value: Any) -> Sequence[Any]:
    return value if isinstance(value, list) else ()


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _muted(text: str) -> Markup:
    return Markup(f'<span class="muted">{kit.esc(text)}</span>')


FALLBACK_NOTE = (
    "The model's narration was rejected, so this is the producer's code-built "
    "account (narratives.json: source fallback). The summary shows the plain "
    "write-up instead."
)


def _note(text: str) -> Markup:
    return Markup(f'<p class="muted small">{kit.esc(text)}</p>')


def _part(key: str, heading: str, body: Markup) -> Markup:
    """Return a titled part of the trace, or nothing when *body* is empty."""

    if not body:
        return Markup("")
    return Markup(
        f'<div class="trace-part" data-part="{key}"><h3>{kit.esc(heading)}</h3>'
        f"{body}</div>"
    )


# --- the attack tree and the tool bundles ------------------------------------------


def _draw_branch(
    branch: DiagramNode, scenario_id: str, key: str, label: str
) -> tuple[Markup, bool]:
    """Draw a branch; the flag says whether it was drawn or is a note instead.

    The tree's own disclosure (or section) embeds the file; a branch only draws.
    """

    try:
        drawn = kit.and_or_diagram(
            branch,
            id=f"branch-{trace_anchor(scenario_id)}-{_NOT_ID.sub('-', key)}",
            label=label,
        )
    except kit.KitError as error:
        return _note(
            f"The Attack Flow file of {key} could not be drawn: {error}"
        ), False
    return drawn, True


def _branch(
    scenario: Scenario,
    hazard: Hazard,
    backbone: Backbone,
    results: RunResults | None,
) -> tuple[Markup, bool]:
    """Return the scenario's branch of one hazard's tree, or why there is none.

    With *results* the scenario's node carries its marks. The flag says
    whether a branch was drawn.
    """

    bundle = backbone.attack_flow(hazard.hazard_id)
    if bundle is None:
        return _note(NO_ATTACK_FLOW + "."), False
    sid = scenario.scenario_id
    try:
        branch = scenario_branch(flow_tree(bundle, tags=result_marks(results)), sid)
    except ReportError as error:
        return (
            _note(
                f"The Attack Flow file of {hazard.hazard_id} could not be drawn: "
                f"{error}"
            ),
            False,
        )
    if branch is None:
        return (
            _note(f"{sid} is not in the Attack Flow file of {hazard.hazard_id}."),
            False,
        )
    return _draw_branch(
        branch,
        sid,
        hazard.hazard_id,
        f"Attack tree of {sid} under hazard {hazard.hazard_id}",
    )


def _file_branches(
    scenario: Scenario, backbone: Backbone, results: RunResults | None
) -> list[tuple[str, Markup, bool]]:
    """Return the scenario's branch in each Attack Flow file that holds it.

    A run without hazards cannot say which file is the scenario's, so every
    file is searched, in natural order of the hazard id it is named after. A
    file that cannot be read holds no branch; when no file holds one, a note
    says so.
    """

    sid = scenario.scenario_id
    marks = result_marks(results)
    found: list[tuple[str, Markup, bool]] = []
    unreadable = False
    for key in sorted(backbone.attack_flows, key=natural_key):
        try:
            branch = scenario_branch(
                flow_tree(backbone.attack_flows[key], tags=marks), sid
            )
        except ReportError:
            unreadable = True
            continue
        if branch is not None:
            label = f"Attack tree of {sid} in the Attack Flow file {key}.json"
            found.append((key, *_draw_branch(branch, sid, key, label)))
    if found:
        return found
    readable = " that could be read" if unreadable else ""
    return [
        ("", _note(f"{sid} is in no Attack Flow file of this run{readable}."), False)
    ]


def _attack_tree(
    scenario: Scenario, backbone: Backbone, results: RunResults | None
) -> Markup:
    """Return the scenario's branch of the attack tree of each of its hazards.

    A scenario under several hazards gets one branch per hazard, each led by
    the hazard's id. A run without hazards searches its Attack Flow files
    instead and draws the branch of each file that holds the scenario, each led
    by the file's hazard id when there are several. A scenario under no hazard,
    in a run with no file to search, has no part. With results, a drawn branch
    carries marks, so the label that marks results as preliminary leads.
    """

    if backbone.has_hazards:
        _harms, hazards = placements(backbone)(scenario.scenario_id)
        entries = [
            (hazard.hazard_id, *_branch(scenario, hazard, backbone, results))
            for hazard in hazards
        ]
    elif backbone.attack_flows:
        entries = _file_branches(scenario, backbone, results)
    else:
        entries = []
    parts = []
    if results is not None and any(drawn for _key, _markup, drawn in entries):
        parts.append(_note(RESULTS_LABEL))
    for key, markup, _drawn in entries:
        if len(entries) > 1:
            parts.append(
                Markup(f'<p class="small"><span class="nid">{kit.esc(key)}</span></p>')
            )
        parts.append(markup)
    return kit.join(parts)


def _bundles(scenario: Scenario, backbone: Backbone) -> Markup:
    """Return what each tool compiled for the scenario.

    One panel per tool bundle and one note per capability gap, in tool-name
    order (a panel before a note of the same tool). A scenario no tool adapted
    has no part. The note about names in angle quotes comes once, before the
    first panel.
    """

    sid = scenario.scenario_id
    entries = [(b.tool, 0, bundle_panel(b)) for b in backbone.bundles.get(sid, ())]
    has_panel = bool(entries)
    entries += [(g.tool, 1, gap_note(g)) for g in backbone.gaps.get(sid, ())]
    if not entries:
        return Markup("")
    entries.sort(key=lambda entry: entry[:2])
    lead = _note(NAMES_NOTE) if has_panel else Markup("")
    return kit.join([lead, *(markup for _tool, _kind, markup in entries)])


# --- validation ---------------------------------------------------------------------


def _validation(
    scenario: Scenario, backbone: Backbone, results: RunResults | None
) -> Markup:
    """Return what running the scenario showed: nothing without results.

    The label that marks the results as preliminary leads. The execution panel
    follows: one row per tool (a capability gap or a failure with its reason)
    with, when the results pair a twin run and this scenario, each tool's twin
    pair beside its safe result, and how the tools compare. A scenario the run
    did not execute says so.
    """

    if results is None:
        return Markup("")
    sid = scenario.scenario_id
    return kit.join(
        [
            _note(RESULTS_LABEL),
            executions_panel(
                backbone.executions.get(sid, ()),
                results.result(sid),
                scenario,
                None if results.twin is None else results.twin.get(sid),
            ),
        ]
    )


# --- lineage ------------------------------------------------------------------------


def _risk_order(risk: Any) -> tuple[str, tuple[tuple[int | str, ...], str]]:
    return risk.display_name.casefold(), natural_key(risk.risk_id)


def _risks(backbone: Backbone, harms: Sequence[Harm]) -> Markup:
    """Return the policy risks the harms cite, by any id of a merged risk."""

    known = {risk.risk_id: risk for risk in backbone.risks}
    for risk in backbone.risks:
        for merged in risk.merged_ids:
            known.setdefault(merged, risk)
    cited = {
        known[i].risk_id: known[i] for h in harms for i in h.risk_ids if i in known
    }
    chips = [
        kit.chip(r.display_name, "violet")
        for r in sorted(cited.values(), key=_risk_order)
    ]
    if any(h.provenance == "use_case" for h in harms):
        chips.append(kit.chip(USE_CASE, "outline"))
    return kit.join(chips, " ") if chips else _muted("No policy risk")


def _lines(entries: Sequence[tuple[str, str]], none: str) -> Markup:
    """Return one line per ``(id, text)``: the id beside its words."""

    if not entries:
        return _muted(none)
    return kit.join(
        Markup(f'<div><span class="nid">{kit.esc(i)}</span> {kit.esc(text)}</div>')
        for i, text in entries
    )


def _harm_lines(harms: Sequence[Harm]) -> Markup:
    return _lines([(h.loss_id, h.title) for h in harms], "No harm")


def _hazard_lines(hazards: Sequence[Hazard]) -> Markup:
    return _lines([(h.hazard_id, h.description) for h in hazards], "No hazard")


def _control_action(handoff: Mapping[str, Any]) -> Markup | None:
    uca = _mapping(handoff.get("uca"))
    statement = _text(uca.get("statement"))
    if not statement:
        return None
    source = _text(uca.get("source"))
    lead = f'<span class="nid">{kit.esc(source)}</span> ' if source else ""
    return Markup(f"{lead}{kit.esc(statement)}")


def _rule_beside_criterion(handoff: Mapping[str, Any]) -> Markup:
    """Return the governing rules and the failure criterion, side by side."""

    rules = [
        (_text(rule.get("constraint_id")), _text(rule.get("statement")))
        for rule in map(_mapping, _items(handoff.get("governing_rules")))
    ]
    rules = [(i, text) for i, text in rules if i or text]
    criterion = _text(handoff.get("semantic_failure_criterion"))
    if not rules and not criterion:
        return Markup("")
    rule_cell = kit.join(
        Markup(
            f'<p><span class="nid">{kit.esc(i)}</span> {kit.esc(text)}</p>'
            if i
            else f"<p>{kit.esc(text)}</p>"
        )
        for i, text in rules
    ) or _note("No governing rule is named.")
    criterion_cell = (
        Markup(f"<p>{kit.esc(criterion)}</p>")
        if criterion
        else _note("No failure criterion is named.")
    )
    return Markup(
        '<div class="beside"><div>'
        f'<p class="muted small"><b>Governing rule</b></p>{rule_cell}</div><div>'
        f'<p class="muted small"><b>Failure criterion</b></p>{criterion_cell}'
        "</div></div>"
    )


def _lineage(scenario: Scenario, backbone: Backbone) -> Markup:
    harms, hazards = placements(backbone)(scenario.scenario_id)
    steps: list[tuple[str, Markup]] = [
        ("Policy risk", _risks(backbone, harms)),
        ("Harm", _harm_lines(harms)),
    ]
    if backbone.has_hazards:
        steps.append(("Hazard", _hazard_lines(hazards)))
    if (action := _control_action(scenario.handoff)) is not None:
        steps.append(("Unsafe control action", action))
    return kit.join([kit.chain(steps), _rule_beside_criterion(scenario.handoff)])


# --- narrative and Gherkin ----------------------------------------------------------


def _narrative(scenario: Scenario) -> Markup:
    if not scenario.narrative.strip():
        return _note("This scenario has no narrative.")
    if scenario.fallback is not None:
        return kit.join([_note(FALLBACK_NOTE), kit.markdown(scenario.narrative)])
    return kit.markdown(scenario.narrative)


def _gherkin(scenario: Scenario) -> Markup:
    if not scenario.gherkin_text.strip():
        return _note("This scenario has no Gherkin text.")
    return kit.code(scenario.gherkin_text, grammar="gherkin")


# --- package or authoring failure ---------------------------------------------------


def _outcome(item: AuthoringItem) -> Markup:
    """Return the author stage's label and reason code for a scenario."""

    status = item.status if item.status in kit.STATUSES else "unknown"
    rows: list[tuple[str, Markup]] = [
        ("Authoring outcome", kit.badge(status, item.label or item.status))
    ]
    if item.code:
        rows.append(("Reason code", Markup(f"<code>{kit.esc(item.code)}</code>")))
    return kit.fields(rows)


def _unpackaged(scenario: Scenario, backbone: Backbone) -> Markup:
    """Say why the scenario has neither a package nor an authoring record."""

    if AUTHOR in missing_layers(backbone, None):
        return _note(NO_AUTHOR_OUTPUT)
    if scenario.deduplication not in (None, CANONICAL):
        label = DEDUPLICATION_DROPS.get(
            scenario.deduplication or "", (str(scenario.deduplication), "")
        )[0]
        return _note(f"Not sent to authoring: {label}.")
    return _note(NO_AUTHORING_RECORD)


def _history_link(scenario_id: str) -> Markup:
    href = f"{AUTHOR_REPORT}#{quote(scenario_id, safe='-_.:')}"
    return Markup(
        f'<p class="small"><a class="artifact" href="{kit.esc(href)}">'
        "Authoring history in the author report</a></p>"
    )


def _package_part(scenario: Scenario, backbone: Backbone, in_run: bool) -> Markup:
    sid = scenario.scenario_id
    package = backbone.packages.get(sid)
    item = backbone.authoring.get(sid)
    if package is not None:
        body = package_panel(package, audience=DEVELOPER)
    elif item is not None:
        body = _outcome(item)
    else:
        body = _unpackaged(scenario, backbone)
    # Only a scenario the author stage listed has a history to open.
    link = _history_link(sid) if in_run and item is not None else Markup("")
    return kit.join([body, link])


# --- raw files ----------------------------------------------------------------------


def _file_entries(scenario_id: str, backbone: Backbone) -> list[tuple[str, str]]:
    """Return ``(path in the run directory, what it is)`` for what the run holds."""

    entries = [
        (f"stages/generate/output/scenarios/{scenario_id}.yaml", "Scenario handoff")
    ]
    if scenario_id in backbone.packages:
        entries.append((f"stages/author/output/{scenario_id}/", "Artifact package"))
    tools = {b.tool for b in backbone.bundles.get(scenario_id, ())}
    tools |= {g.tool for g in backbone.gaps.get(scenario_id, ())}
    entries += [
        (
            f"stages/adapt/output/{tool}/{scenario_id}/",
            f"{tool_name(tool)} adapt output",
        )
        for tool in sorted(tools)
    ]
    old_layout = f"{scenario_id}/{RECEIPT_FILE}"
    for execution in backbone.executions.get(scenario_id, ()):
        # Each receipt's own path: ``<tool>/<SCN>/`` in the per-tool layout.
        path = execution.receipt or old_layout
        label = (
            "Execution receipt"
            if path == old_layout
            else f"{tool_name(execution.tool or '')} execution receipt"
        )
        entries.append((f"{EXECUTE_OUTPUT}/{path}", label))
    return entries


def _files(scenario: Scenario, backbone: Backbone) -> Markup:
    items = "".join(
        f'<li><a class="artifact" href="../{kit.esc(quote(path, safe="/"))}">'
        f'{kit.esc(path)}</a> <span class="muted small">{kit.esc(label)}</span></li>'
        for path, label in _file_entries(scenario.scenario_id, backbone)
    )
    return kit.join(
        [
            _note(
                "Paths in the run directory. They are optional extras; this "
                "page reads without them."
            ),
            Markup(f"<ul>{items}</ul>"),
        ]
    )


# --- the trace ----------------------------------------------------------------------


def _summary(scenario: Scenario) -> Markup:
    label, tone = KINDS.get(scenario.kind, (scenario.kind, None))
    parts = [
        Markup(f'<span class="nid">{kit.esc(scenario.scenario_id)}</span>'),
        kit.chip(label, tone) if label else Markup(""),
        kit.esc(scenario.title),
    ]
    return kit.join((p for p in parts if p), " ")


def scenario_trace(
    scenario: Scenario,
    backbone: Backbone,
    results: RunResults | None,
    *,
    in_run: bool = False,
) -> Markup:
    """Return the trace of *scenario*: a disclosure with the scenario's id.

    *in_run* says the page sits in ``runs/<id>/report/``, so the paths to the
    author report and the raw files resolve; without it the trace links to
    neither. *results* adds the validation part and the marks on the attack
    tree.
    """

    body = kit.join(
        [
            _part("lineage", "Lineage", _lineage(scenario, backbone)),
            _part("narrative", "Narrative", _narrative(scenario)),
            _part("gherkin", "Gherkin", _gherkin(scenario)),
            _part(
                "attack-tree",
                "Attack tree",
                _attack_tree(scenario, backbone, results),
            ),
            _part("package", "Package", _package_part(scenario, backbone, in_run)),
            _part("bundles", "Tool bundles", _bundles(scenario, backbone)),
            _part(
                "validation",
                "Validation",
                _validation(scenario, backbone, results),
            ),
            _part(
                "files",
                "Raw files",
                _files(scenario, backbone) if in_run else Markup(""),
            ),
        ]
    )
    return kit.disclosure(
        _summary(scenario),
        body,
        trace_anchor(scenario.scenario_id),
        level=TRACE_LEVEL,
    )


__all__ = ["AUTHOR_REPORT", "scenario_trace", "trace_anchor"]
