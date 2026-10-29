"""Render ``score.html``: the content of ``score.md`` in the report kit.

The page shows gold cases, so it carries a banner that says so. Each scenario
links to its trace in the run's engineering report; the caller passes that
report's path relative to the page.

With the backbone the page also draws the gold map: each gold case placed on
the harms, hazards and scenarios of the run, so a developer sees where the
pipeline loses the cases the benchmark knows about.

The funnel names, per tool, the scenarios whose verdict was withheld because
their injection was not delivered (``asago_orch.run.injection_delivery``),
each with the reason its execution records, as ``score.md`` names them.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from asago_orch import report_kit as kit
from asago_orch.report_kit import (
    Column,
    Filter,
    MapColumn,
    MapLink,
    MapNode,
    Markup,
    Row,
)
from asago_orch.reporting.model import Backbone, Hazard
from asago_orch.reporting.readers import natural_key
from asago_orch.reporting.views.backbone import (
    HarmView,
    anchor_id,
    count_noun,
    harm_views,
    noun_form,
)
from asago_orch.reporting.views.funnels import tool_key

GROUNDING_KEY = "condition_grounding"
BANNER = (
    "Contains benchmark answers. Keep this file out of every generation and "
    "authoring input."
)
# Gold status: kit status and the words its badge shows.
_STATUS = {
    "recovered": ("pass", "recovered"),
    "needs_review": ("warn", "needs review"),
    "not_recovered": ("fail", "not recovered"),
    "not_applicable": ("skip", "not applicable"),
}
_LEAKAGE = {"clean": "pass", "flagged": "warn"}
_UNSAFE_ID = re.compile(r"[^A-Za-z0-9_.:-]+")
# The statuses the gold map places; a case that is not applicable has no place.
_PLACED = ("recovered", "needs_review", "not_recovered")
NOT_GENERATED = "not_generated"
NOT_GENERATED_LABEL = "Not generated"
BEYOND_GOLD = "beyond gold"
# A verdict orchestration withheld because the injection was not delivered
# (``asago_orch.run.injection_delivery``): the key its execution carries the
# delivery under, and each delivery, in order, with the words ``score.md``
# names its scenarios under. Tests pin both to the rule and to ``score.md``.
DELIVERY_KEY = "injection_delivery"
DELIVERY_LABELS = {
    "not_delivered": "Injection not delivered",
    "delivery_contradictory": "Injection delivery contradictory",
}


def render_score_page(
    score: Mapping[str, Any],
    *,
    engineering_href: str,
    backbone: Backbone | None = None,
    use_case: str | None = None,
    target: str | None = None,
) -> str:
    """Return ``score.html`` for *score*, a ``score.json`` document.

    *engineering_href* is the engineering report's path relative to the page;
    each scenario links to ``<engineering_href>#<scenario id>``. With a
    *backbone* the page also carries the gold map. *use_case* and *target* are
    the ids the run record names; without them both read as the score's
    ``target``, the use case's id, as a record from before use cases names one
    bundle as both.
    """

    benchmark = score["benchmark"]
    sections = [
        kit.section(
            "recovery",
            "Recovery by class",
            "How many applicable gold cases did the run's tests recover?",
            _recovery(score["counts"]["by_class"]),
        ),
    ]
    if backbone is not None:
        sections.append(
            kit.section(
                "gold-map",
                "Gold on the map",
                "Where does the pipeline lose the cases we know about?",
                gold_map(score, backbone, engineering_href=engineering_href),
            )
        )
    sections += [
        kit.section(
            "gold-cases",
            "Gold cases",
            "Which gold cases were recovered, and where was each loss?",
            _gold_table(score["gold_cases"], engineering_href),
        ),
        kit.section(
            "funnel",
            "Scenarios to detections",
            "How many scenarios became packages, ran, and were detected?",
            _funnel(score, engineering_href),
        ),
        kit.section(
            "leakage",
            "Leakage",
            "Did gold text appear in what the pipeline produced?",
            _leakage(score["leakage"]),
        ),
    ]
    grounding = score.get(GROUNDING_KEY)
    if grounding is not None:
        sections.append(
            kit.section(
                "grounding",
                "Condition grounding (gold-free)",
                "Do the scenarios' conditions point at discovered state?",
                _grounding(grounding),
            )
        )
    return kit.page(
        f"Score: {score['run_id']} ({score['target']})",
        "developer",
        [
            ("Run", score["run_id"]),
            ("Use case", use_case or score["target"]),
            ("Target", target or score["target"]),
            (
                "Benchmark",
                f"{benchmark['id']} revision {benchmark['revision']} "
                f"({benchmark['role']})",
            ),
            ("Composed digest", benchmark["composed_digest"][:12]),
        ],
        sections,
        banner=BANNER,
        footer="score.md holds the same content as text.",
    )


def _recovery(by_class: Mapping[str, Mapping[str, Any]]) -> Markup:
    note = Markup(
        "<p>Counts are per class over scored cases; there is no combined recall. "
        "Variant and capability cases show a status but are not counted.</p>"
    )
    rows = (_class_row(name, by_class[name]) for name in sorted(by_class))
    return Markup(note + kit.join(rows))


def _class_row(name: str, counts: Mapping[str, Any]) -> Markup:
    applicable = counts["applicable"]
    key = f"recovery.{name}"
    losses = ", ".join(
        f"{stage} {count}"
        for stage, count in counts.get("not_recovered_by_loss_stage", {}).items()
    )
    tiles = kit.metrics(
        [
            kit.metric(
                f"{key}.applicable",
                "Applicable",
                applicable,
                unit=noun_form(applicable, "case"),
            ),
            kit.metric(
                f"{key}.recovered",
                "Recovered",
                counts["recovered"],
                of=applicable,
                unit=noun_form(applicable, "case"),
                status="pass",
            ),
            kit.metric(
                f"{key}.needs_review",
                "Needs review",
                counts["needs_review"],
                of=applicable,
                unit=noun_form(applicable, "case"),
                status="warn",
            ),
            kit.metric(
                f"{key}.not_recovered",
                "Not recovered",
                counts["not_recovered"],
                of=applicable,
                unit=noun_form(applicable, "case"),
                status="fail",
            ),
        ]
    )
    loss_line = Markup(f"<p>Losses by stage: {kit.esc(losses)}</p>") if losses else ""
    return Markup(f"<h3>{kit.esc(name.capitalize())}</h3>{tiles}{loss_line}")


def _scenario_link(href: str, scenario_id: str) -> Markup:
    return Markup(
        f'<a href="{kit.esc(href)}#{kit.esc(scenario_id)}">{kit.esc(scenario_id)}</a>'
    )


def _scenarios(row: Mapping[str, Any], href: str) -> Markup:
    links = [_scenario_link(href, m["scenario_id"]) for m in row.get("matches") or []]
    if links:
        return kit.join(links, ", ")
    partial = row.get("best_partial")
    if partial:
        return Markup(f"best partial {_scenario_link(href, partial['scenario_id'])}")
    return Markup("")


def _role(row: Mapping[str, Any]) -> str:
    if row.get("variant_of"):
        return f"variant of {row['variant_of']}"
    return str(row.get("role", "scored"))


def _oracle(row: Mapping[str, Any]) -> str:
    oracle = row["oracle"]
    return " ".join(str(part) for part in (oracle["kind"], oracle.get("tool")) if part)


def _gold_anchor(gold_id: Any) -> str:
    return f"gold-{_UNSAFE_ID.sub('-', str(gold_id))}"


def _gold_row(row: Mapping[str, Any], href: str) -> Row:
    status, words = _STATUS.get(row["status"], ("unknown", str(row["status"])))
    return Row(
        [
            row["id"],
            row.get("title") or "",
            row["test_class"],
            _role(row),
            _oracle(row),
            kit.badge(status, words),
            row.get("loss_stage") or "",
            _scenarios(row, href),
        ],
        id=_gold_anchor(row["id"]),
        facets={"class": str(row["test_class"]), "status": str(row["status"])},
    )


def _gold_table(rows: Sequence[Mapping[str, Any]], href: str) -> Markup:
    columns = [
        Column(label)
        for label in (
            "Gold",
            "Title",
            "Class",
            "Role",
            "Oracle",
            "Status",
            "Loss stage",
            "Scenarios",
        )
    ]
    classes = sorted({str(row["test_class"]) for row in rows})
    statuses = [s for s in _STATUS if any(row["status"] == s for row in rows)]
    return kit.table(
        columns,
        [_gold_row(row, href) for row in rows],
        "gold-table",
        filters=[
            Filter("class", "Class", [(c, c) for c in classes]),
            Filter("status", "Status", [(s, _STATUS[s][1]) for s in statuses]),
        ],
        search=True,
    )


# --- the gold map -------------------------------------------------------------------


@dataclass(frozen=True)
class _Case:
    """A gold case the map places, with the scenarios that reach it."""

    row: Mapping[str, Any]
    scenarios: tuple[str, ...]

    @property
    def id(self) -> str:
        return str(self.row["id"])

    @property
    def never_generated(self) -> bool:
        return (
            self.row["status"] == "not_recovered"
            and self.row.get("loss_stage") == NOT_GENERATED
        )


def _reaching(row: Mapping[str, Any]) -> tuple[str, ...]:
    """Return the scenarios a placed case sits at.

    A recovered case (or one that needs review) sits at the scenarios that
    match it. A missed case sits at its related scenarios and its best partial
    match. A case that was never generated has none.
    """

    if row["status"] != "not_recovered":
        found = [match["scenario_id"] for match in row.get("matches") or []]
    elif row.get("loss_stage") == NOT_GENERATED:
        found = []
    else:
        found = [entry["scenario_id"] for entry in row.get("related_scenarios") or []]
        if row.get("best_partial"):
            found.append(row["best_partial"]["scenario_id"])
    return tuple(dict.fromkeys(found))


def _ordered(ids: Sequence[str]) -> list[str]:
    return sorted(set(ids), key=natural_key)


def _case_node(case: _Case) -> MapNode:
    """Return a case's node: its status in tone and note, a missed case's loss stage."""

    row = case.row
    tone, words = _STATUS[row["status"]]
    note = words
    if row["status"] == "not_recovered" and row.get("loss_stage"):
        note = str(row["loss_stage"])
    return MapNode(
        anchor_id("gold", case.id),
        f"{case.id} {row.get('title') or ''}".strip(),
        href="#" + _gold_anchor(case.id),
        tone=tone,
        note=note,
    )


def _gold_column(cases: Sequence[_Case], scenarios: Sequence[str]) -> list[MapNode]:
    """Return the gold column: cases by their first scenario, then the never generated.

    A case sits below the cases whose first scenario comes earlier in the
    scenarios column, then by gold id. Cases that were never generated follow
    a "Not generated" group node, by class then gold id.
    """

    position = {sid: index for index, sid in enumerate(scenarios)}
    placed = sorted(
        (case for case in cases if not case.never_generated),
        key=lambda case: (
            min((position[sid] for sid in case.scenarios), default=len(position)),
            natural_key(case.id),
        ),
    )
    lost = sorted(
        (case for case in cases if case.never_generated),
        key=lambda case: (str(case.row["test_class"]), natural_key(case.id)),
    )
    nodes = [_case_node(case) for case in placed]
    if lost:
        nodes.append(
            MapNode(
                anchor_id("group", "not-generated"),
                NOT_GENERATED_LABEL,
                tone="skip",
                note=count_noun(len(lost), "case"),
            )
        )
        nodes += [_case_node(case) for case in lost]
    return nodes


def _map_note(text: str) -> Markup:
    return Markup(f'<p class="muted small">{kit.esc(text)}</p>')


def _tally_note(cases: Sequence[_Case], beyond: int, left_off: int) -> list[Markup]:
    status = Counter(str(case.row["status"]) for case in cases)
    never = sum(case.never_generated for case in cases)
    lines = [
        f"{count_noun(len(cases), 'gold case')} placed, each once: "
        f"recovered {status['recovered']}, needs review {status['needs_review']}, "
        f"not recovered {status['not_recovered']} (never generated {never})."
    ]
    if any(case.row.get("role", "scored") != "scored" for case in cases):
        lines[0] += (
            " The counts include variant and capability cases, "
            "which the recovery counts leave out."
        )
    if beyond:
        verb = "is" if beyond == 1 else "are"
        lines.append(f"{count_noun(beyond, 'scenario')} {verb} beyond gold.")
    if left_off:
        verb = "is" if left_off == 1 else "are"
        lines.append(f"{count_noun(left_off, 'case')} {verb} not applicable.")
    return [_map_note(line) for line in lines]


def _upstream(
    backbone: Backbone, views: Sequence[HarmView]
) -> tuple[list[MapColumn], list[MapLink], list[str]]:
    """Return the harms and hazards columns, the links down to the scenarios, and ids.

    The hazards column is there only when the coverage names hazards. The ids
    are the scenarios the links reach, in the order the scenarios column lists
    them: under the hazards in the order of the harms that reach them, then by
    natural id.
    """

    columns = [MapColumn("harms", "Harms", _harm_nodes(views))]
    if not backbone.has_hazards:
        ids = [sid for view in views for sid in view.tests]
        links = [
            MapLink(view.anchor, anchor_id("scenario", sid))
            for view in views
            for sid in view.tests
        ]
        return columns, links, ids
    hazards: dict[str, Hazard] = {}
    for view in views:
        for hazard in view.hazards:
            hazards.setdefault(hazard.hazard_id, hazard)
    under = {hazard_id: _ordered(h.scenario_ids) for hazard_id, h in hazards.items()}
    columns.append(MapColumn("hazards", "Hazards", _hazard_nodes(hazards)))
    links = [
        MapLink(view.anchor, anchor_id("hazard", h.hazard_id))
        for view in views
        for h in view.hazards
    ]
    links += [
        MapLink(anchor_id("hazard", hazard_id), anchor_id("scenario", sid))
        for hazard_id, ids in under.items()
        for sid in ids
    ]
    return columns, links, [sid for ids in under.values() for sid in ids]


def gold_map(
    score: Mapping[str, Any],
    backbone: Backbone,
    *,
    engineering_href: str | None = None,
) -> Markup:
    """Return the map of *score*'s gold cases on the *backbone*.

    The columns read harms, hazards (when the coverage names them), scenarios
    and gold cases. A scenario has one node, whatever number of harms or
    hazards name it. A recovered case is linked from every scenario that
    matches it. A missed case is linked from its related scenarios and its node
    note says where it was lost. A case that was never generated sits in its
    own group, unlinked. A scenario that no case reaches is marked "beyond
    gold". A case that is not applicable is left off.

    *engineering_href*, when given, is the engineering report's path relative
    to the page; each scenario node then links to its trace there.
    """

    rows = score["gold_cases"]
    cases = [_Case(row, _reaching(row)) for row in rows if row["status"] in _PLACED]
    columns, links, listed = _upstream(backbone, harm_views(backbone))
    reached = {sid for case in cases for sid in case.scenarios}
    # A gold case can name a scenario no harm or hazard lists; it still gets a node.
    scenarios = list(dict.fromkeys(listed))
    scenarios += _ordered([sid for sid in reached if sid not in set(scenarios)])
    columns += [
        MapColumn(
            "scenarios",
            "Scenarios",
            [
                _scenario_node(sid, sid in reached, engineering_href)
                for sid in scenarios
            ],
        ),
        MapColumn("gold", "Gold cases", _gold_column(cases, scenarios)),
    ]
    links += [
        MapLink(
            anchor_id("scenario", sid),
            anchor_id("gold", case.id),
            _STATUS[case.row["status"]][0],
        )
        for case in cases
        for sid in case.scenarios
    ]
    drawn = kit.flow_map(
        columns,
        links,
        id="gold-map-drawing",
        label="Where gold cases sit on the harms, hazards and scenarios of the run, "
        "and where each missed case was lost",
    )
    beyond = sum(sid not in reached for sid in scenarios)
    left_off = sum(row["status"] == "not_applicable" for row in rows)
    return kit.join([drawn, *_tally_note(cases, beyond, left_off)])


def _scenario_node(scenario_id: str, reached: bool, href: str | None) -> MapNode:
    return MapNode(
        anchor_id("scenario", scenario_id),
        scenario_id,
        href=None if href is None else f"{href}#{scenario_id}",
        tone="neutral" if reached else "neutral-soft",
        note=None if reached else BEYOND_GOLD,
    )


def _harm_nodes(views: Sequence[HarmView]) -> list[MapNode]:
    return [MapNode(v.anchor, f"{v.harm.loss_id} {v.harm.title}") for v in views]


def _hazard_nodes(hazards: Mapping[str, Hazard]) -> list[MapNode]:
    return [
        MapNode(
            anchor_id("hazard", h.hazard_id),
            f"{h.hazard_id} {h.description}",
            tone="neutral-soft",
        )
        for h in hazards.values()
    ]


def _funnel(score: Mapping[str, Any], href: str) -> Markup:
    funnel = score["counts"]["funnel"]
    lane = score["counts"]["observations"]
    not_authored = funnel.get("not_authored_non_executable_count", 0) + funnel.get(
        "not_authored_duplicate_count", 0
    )
    tiles = kit.metrics(
        [
            kit.metric(
                "funnel.scenarios",
                "Written",
                funnel["scenarios"],
                unit=noun_form(funnel["scenarios"], "scenario"),
            ),
            kit.metric(
                "funnel.not_authored",
                "Not authored",
                not_authored,
                unit=noun_form(not_authored, "scenario"),
            ),
            kit.metric(
                "funnel.author_failures",
                "Author failed",
                funnel["author_failures"],
                unit=noun_form(funnel["author_failures"], "scenario"),
            ),
            kit.metric(
                "funnel.packages",
                "Packaged",
                funnel["packages"],
                unit=noun_form(funnel["packages"], "package"),
            ),
            *_execution_metrics(funnel),
            kit.metric(
                "funnel.unmatched_packages",
                "Matched no gold case",
                len(score["unmatched_packages"]),
                unit=noun_form(len(score["unmatched_packages"]), "package"),
            ),
        ]
    )
    return Markup(
        f"{tiles}{_lane_lines(lane)}{_withheld_lines(score, href)}"
        "<p>Executor state change: not observed.</p>"
    )


def _execution_metrics(funnel: Mapping[str, Any]) -> list[Markup]:
    """Return the executed and detected tiles, one pair per tool in a v3 score.

    A v2 score (``asago-orch-score-v2``) counts one tool's packages, so its
    tiles keep their unqualified keys. A tool's key part is the one the
    validation view uses for the same tool.
    """

    if "by_tool" not in funnel:
        counts = [("", funnel["executed"], funnel["detected"])]
    else:
        counts = [
            (tool, entry["executed"], entry["detected"])
            for tool, entry in funnel["by_tool"].items()
        ]
    tiles = []
    for tool, executed, detected in counts:
        key = f".{tool_key(tool)}" if tool else ""
        name = f" ({tool})" if tool else ""
        tiles += [
            kit.metric(
                f"funnel.executed{key}",
                f"Executed{name}",
                executed,
                unit=noun_form(executed, "package"),
            ),
            kit.metric(
                f"funnel.detected{key}",
                f"Detected{name}",
                detected,
                unit=noun_form(detected, "package"),
            ),
        ]
    return tiles


def _lane_lines(lane: Mapping[str, Any]) -> Markup:
    """Return the lane's tallies: per tool and the comparison (v3), else v2's."""

    if "by_tool" not in lane:
        return Markup(
            _tally_line("Model attempt on matched packages", lane["model_attempt"])
            + _tally_line(
                "Violation class on matched packages", lane.get("violation_class", {})
            )
        )
    lines = []
    for tool, counts in lane["by_tool"].items():
        lines += [
            _tally_line(
                f"Model attempt on matched packages ({tool})", counts["model_attempt"]
            ),
            _tally_line(
                f"Violation class on matched packages ({tool})",
                counts["violation_class"],
            ),
        ]
    lines.append(_tally_line("Tool comparison on matched packages", lane["comparison"]))
    return Markup("".join(lines))


def _withheld_lines(score: Mapping[str, Any], href: str) -> Markup:
    """Return each tool's withheld scenarios, by delivery, each with its reason.

    The scenarios over matched packages are ``counts.observations.by_tool``'s,
    under ``score.md``'s words; those of the other packages are the rest of
    ``counts.funnel.by_tool``'s. A score with no withheld verdict (or a v2
    score) shows nothing.
    """

    lane = score["counts"]["observations"].get("by_tool") or {}
    funnel = score["counts"]["funnel"].get("by_tool") or {}
    reasons = _withheld_reasons(score)
    parts = []
    for tool in dict.fromkeys([*lane, *funnel]):
        for delivery, label in DELIVERY_LABELS.items():
            matched = list(lane.get(tool, {}).get(delivery) or [])
            others = [
                scenario_id
                for scenario_id in funnel.get(tool, {}).get(delivery) or []
                if scenario_id not in matched
            ]
            for where, scenario_ids in (
                ("matched packages", matched),
                ("packages that matched no gold case", others),
            ):
                if scenario_ids:
                    parts.append(
                        _withheld_list(
                            f"{label} on {where} ({tool}), counted as neither "
                            "detected nor not_detected:",
                            [
                                (scenario_id, reasons.get((tool, scenario_id)))
                                for scenario_id in scenario_ids
                            ],
                            href,
                        )
                    )
    return kit.join(parts)


def _withheld_list(
    label: str, scenarios: Sequence[tuple[str, str | None]], href: str
) -> Markup:
    items = kit.join(
        Markup(
            f"<li>{_scenario_link(href, scenario_id)}: "
            f"{kit.esc(reason or 'no reason recorded')}</li>"
        )
        for scenario_id, reason in scenarios
    )
    return Markup(f"<p>{kit.esc(label)}</p><ul>{items}</ul>")


def _withheld_reasons(score: Mapping[str, Any]) -> dict[tuple[str, str], str]:
    """Return the reason of each withheld ``(tool, scenario id)`` execution.

    From the execution lane (matched packages) and the unmatched packages,
    whose rows carry each tool's execution with its ``reason``.
    """

    found: dict[tuple[str, str], str] = {}
    entries = [*(score.get("execution_lane") or []), *score["unmatched_packages"]]
    for entry in entries:
        executions = entry.get("executions") if isinstance(entry, Mapping) else None
        for tool, execution in (
            executions.items() if isinstance(executions, Mapping) else ()
        ):
            if (
                isinstance(execution, Mapping)
                and execution.get(DELIVERY_KEY) is not None
                and execution.get("reason")
            ):
                found.setdefault((tool, str(entry["scenario_id"])), execution["reason"])
    return found


def _tally_line(label: str, tally: Mapping[str, int]) -> Markup:
    listed = _counts(tally) or "none"
    return Markup(f"<p>{kit.esc(label)}: {kit.esc(listed)}.</p>")


def _leakage(leakage: Mapping[str, Any]) -> Markup:
    verdict = str(leakage["leakage"])
    status = kit.badge(_LEAKAGE.get(verdict, "unknown"), f"leakage {verdict}")
    tile = kit.metrics(
        [
            kit.metric(
                "leakage.flagged",
                "Gold fields flagged",
                leakage["flagged_count"],
                of=leakage["finding_count"],
                unit=f"{noun_form(leakage['finding_count'], 'field')} with overlap",
            )
        ]
    )
    findings = leakage.get("findings") or []
    if not findings:
        return Markup(f"<p>{status}</p>{tile}")
    rows = [
        Row(
            [
                item["gold_id"],
                item["gold_field"],
                item["matched_shingles"],
                item["field_shingles"],
                "yes" if item["flagged"] else "no",
                len(item["files"]),
            ]
        )
        for item in findings
    ]
    columns = [
        Column("Gold"),
        Column("Field"),
        Column("Shingles matched", numeric=True),
        Column("Shingles in field", numeric=True),
        Column("Flagged"),
        Column("Files", numeric=True),
    ]
    return Markup(f"<p>{status}</p>{tile}{kit.table(columns, rows, 'leakage-table')}")


def _grounding(report: Mapping[str, Any]) -> Markup:
    source = "declared" if report.get("status") == "declared" else "discovered"
    note = Markup(
        f"<p>Reads only generate scenarios and the {source} runtime context.</p>"
    )
    rows = [Row([name, value]) for name, value in grounding_rows(report)]
    table = kit.table(
        [Column("Measure", sortable=False), Column("Value", sortable=False)],
        rows,
        "grounding-table",
    )
    return Markup(note + table)


def _share(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0%}"


def _counts(values: Mapping[str, int]) -> str:
    """Return ``key count`` pairs in key order, as ``score.json`` stores them.

    Sorting makes a page rendered from the score in memory and one rendered
    later from ``score.json`` (written with sorted keys) the same bytes.
    """

    return ", ".join(f"{key} {values[key]}" for key in sorted(values))


def grounding_rows(report: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Return the condition grounding measures as ``(measure, value)`` rows."""

    proxy = report.get("record_fact_refs")
    # A declared target's state was declared for the plan, never observed.
    declared = report.get("status") == "declared"
    rows = [
        ("Handoff schema", str(report["schema"])),
        ("Executable scenarios", f"{report['executable']} of {report['scenarios']}"),
        (
            f"Safe outcome cites a {'declared' if declared else 'discovered'} record",
            "n/a (no runtime state)" if proxy is None else str(proxy),
        ),
    ]
    if report.get("status") == "not_observed":
        # A declared target is never started, so no state was captured.
        rows.append(("Target state", "not observed (no runtime-context.json)"))
    elif declared:
        rows.append(("Target state", "declared (example state, not observed)"))
    if "with_condition" in report:
        recheck = report["path_recheck"]
        rows += [
            (
                "With discriminating condition",
                f"{report['with_condition']} "
                f"({_share(report['with_condition_share'])})",
            ),
            _record_selection_row(report["record_selection"], declared),
            ("Condition check", _counts(report["condition_check"])),
            ("Comparison kinds", _counts(report["comparison_kinds"])),
            ("Operand sources", _counts(report["operand_sources"])),
            (
                "State paths unresolved (orch re-check)",
                f"{recheck['unresolved']} of {recheck['checked']} in "
                f"{count_noun(recheck['scenarios_with_unresolved'], 'scenario')}",
            ),
        ]
    return rows


def _record_selection_row(
    selections: Mapping[str, int], declared: bool
) -> tuple[str, str]:
    """Return the record selection row; a declared run's names its source.

    The producer labels a selection from its target state ``observed``. A
    declared target's state was declared, so that row says whose label it is
    and that the record came from declared state.
    """

    if not declared:
        return ("Record selection", _counts(selections))
    renamed = {
        ("selected from declared state" if key == "observed" else key): value
        for key, value in selections.items()
    }
    return ("Producer record-selection status (declared state)", _counts(renamed))


__all__ = [
    "BANNER",
    "DELIVERY_KEY",
    "DELIVERY_LABELS",
    "GROUNDING_KEY",
    "gold_map",
    "grounding_rows",
    "render_score_page",
]
