"""The scenario table: one row per scenario, filterable and searchable.

A row says where the scenario sits (its harms and hazards), what the producer
decided about it (kind, deduplication), how far the pipeline took it
(authoring outcome, tools) and, when the run has results, what the run found.
Rows run in natural id order. A row's anchor is ``row-<SCN>``; the id cell links
to ``#<SCN>``, the anchor the scenario trace owns.

Filters cover the kind, the authoring outcome, the tools and the result
columns. The kit's filter matches a facet value exactly, so a scenario several
tools prepared has one value for the whole set (``garak+midojo``). The result
columns hold one word per scenario: what every tool that ran it found, or that
the tools disagree, sent different input or differ (``outcomes``); in a run
of several tools, a word only one tool gave names that tool. The trace holds
each tool's own result.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass

from asago_orch import report_kit as kit
from asago_orch.report_kit import Column, Filter, Markup, Row
from asago_orch.reporting.layers import AUTHOR, missing_layers
from asago_orch.reporting.model import Backbone, Harm, Hazard, Scenario
from asago_orch.reporting.readers import natural_key
from asago_orch.reporting.results import RunResults, ScenarioResult
from asago_orch.reporting.views.backbone import (
    KINDS,
    sole_tool_hint,
    tool_name,
    twin_cell_of,
)
from asago_orch.reporting.views.funnels import NO_AUTHORING_RECORD
from asago_orch.reporting.views.outcomes import (
    NOT_RUN,
    TOOL_OUTCOMES,
    outcome_words,
    scenario_outcome,
)

TABLE_ID = "scenario-table"
NONE = "none"
DEDUPLICATION = {
    "canonical": "Canonical",
    "duplicate": "Duplicate",
    "analytical_only": "Analysis only",
}
# Twin pairing cell -> (badge status, text); a scenario with no pair has none.
TWIN_CELLS = {
    "both": ("fail", "Both targets"),
    "twin_only": ("warn", "Twin only"),
    "safe_only": ("warn", "Safe target only"),
    "neither": ("pass", "Neither"),
    "not_comparable": ("unknown", "Not comparable"),
}
# The anchor of a row, ahead of the scenario id.
ROW_PREFIX = "row-"
# A scenario id the kit accepts as an HTML id; any other id gets no anchor.
_HTML_ID = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]*")


def _muted(text: str) -> Markup:
    return Markup(f'<span class="muted">{kit.esc(text)}</span>')


def _stack(lines: Sequence[Markup]) -> Markup:
    return Markup(f'<div class="stack">{kit.join(lines)}</div>')


def placements(
    backbone: Backbone,
) -> Callable[[str], tuple[list[Harm], list[Hazard]]]:
    """Return a lookup from a scenario id to its harms and hazards.

    A scenario sits under the hazards whose ``scenario_ids`` list it, and under
    those hazards' harms. A run without hazards puts it under the harms that
    list it.
    """

    def place(scenario_id: str) -> tuple[list[Harm], list[Hazard]]:
        if not backbone.has_hazards:
            harms = [h for h in backbone.harms if scenario_id in h.scenario_ids]
            return sorted(harms, key=lambda h: natural_key(h.loss_id)), []
        hazards = [h for h in backbone.hazards if scenario_id in h.scenario_ids]
        named = {h.hazard_id for h in hazards}
        harms = [h for h in backbone.harms if named.intersection(h.hazard_ids)]
        return (
            sorted(harms, key=lambda h: natural_key(h.loss_id)),
            sorted(hazards, key=lambda h: natural_key(h.hazard_id)),
        )

    return place


def _harm_cell(harms: Sequence[Harm]) -> Markup:
    if not harms:
        return _muted("No harm")
    return _stack(
        [
            Markup(
                f'<span><span class="nid">{kit.esc(h.loss_id)}</span> '
                f"{kit.esc(h.title)}</span>"
            )
            for h in harms
        ]
    )


def _hazard_cell(hazards: Sequence[Hazard]) -> Markup:
    if not hazards:
        return _muted("No hazard")
    # The id is the handle; the hazard in words sits in its tooltip and its card.
    return _stack(
        [
            Markup(
                f'<span class="nid" title="{kit.esc(h.description)}">'
                f"{kit.esc(h.hazard_id)}</span>"
            )
            for h in hazards
        ]
    )


def _kind_cell(kind: str) -> Markup:
    label, tone = KINDS.get(kind, (kind, None))
    return kit.chip(label, tone) if label else _muted("Unknown")


def _deduplication_cell(scenario: Scenario) -> Markup | str:
    status = scenario.deduplication
    if status is None:
        return _muted("None")
    return DEDUPLICATION.get(status, status)


def _tools_of(backbone: Backbone, scenario_id: str) -> tuple[str, ...]:
    """Return the tools that compiled a bundle for the scenario, sorted."""

    return tuple(sorted({b.tool for b in backbone.bundles.get(scenario_id, ())}))


def _tool_cell(backbone: Backbone, scenario_id: str) -> Markup:
    adapted = _tools_of(backbone, scenario_id)
    gaps = sorted(
        {g.tool for g in backbone.gaps.get(scenario_id, ()) if g.tool not in adapted}
    )
    parts = [kit.chip(tool_name(t), "outline") for t in adapted]
    parts += [kit.badge("warn", f"{tool_name(t)}: capability gap") for t in gaps]
    if not parts:
        return _muted("No tool prepared")
    return kit.join(parts, " ")


def _tool_facet(tools: Sequence[str]) -> str:
    return "+".join(tools) or NONE


def _tool_label(facet: str) -> str:
    if facet == NONE:
        return "No tool prepared"
    return " + ".join(tool_name(t) for t in facet.split("+"))


def _outcome(row: ScenarioResult | None) -> tuple[str, str, str]:
    """Return a scenario's facet value, badge status and text."""

    outcome = scenario_outcome(row)
    if outcome in NOT_RUN:
        return "not_run", *outcome_words(None)
    status, text = outcome_words(outcome)
    return outcome or "unknown", status, text or "Unknown"


def _twin_words(cell: str) -> tuple[str, str]:
    return TWIN_CELLS.get(cell) or TOOL_OUTCOMES.get(cell) or ("unknown", cell)


@dataclass(frozen=True)
class _Context:
    """What every row reads: the run, its results and where scenarios sit."""

    backbone: Backbone
    results: RunResults | None
    place: Callable[[str], tuple[list[Harm], list[Hazard]]]
    has_author: bool


def _status(status: str) -> str:
    """Return *status* as a badge status; one the kit lacks is unknown."""

    return status if status in kit.STATUSES else "unknown"


def _row(context: _Context, scenario: Scenario) -> Row:
    backbone, results = context.backbone, context.results
    sid = scenario.scenario_id
    anchored = _HTML_ID.fullmatch(sid) is not None
    harms, hazards = context.place(sid)
    cells: list[Markup | str] = [
        Markup(f'<a href="#{kit.esc(sid)}">{kit.esc(sid)}</a>') if anchored else sid,
        _kind_cell(scenario.kind),
        _harm_cell(harms),
    ]
    if backbone.has_hazards:
        cells.append(_hazard_cell(hazards))
    cells.append(_deduplication_cell(scenario))
    facets = {"kind": scenario.kind or NONE}
    if context.has_author:
        item = backbone.authoring.get(sid)
        label = item.label if item is not None else NO_AUTHORING_RECORD
        facets["authoring"] = label
        cells.append(kit.badge(_status(item.status if item else "skip"), label))
    else:
        cells.append(_muted("No author output"))
    cells.append(_tool_cell(backbone, sid))
    facets["tool"] = _tool_facet(_tools_of(backbone, sid))
    if results is not None:
        facet, status, text = _outcome(results.scenarios.get(sid))
        facets["execution"] = facet
        cells.append(_execution_cell(results, sid, kit.badge(status, text)))
        if results.twin is not None:
            cell = twin_cell_of(results, sid)
            facets["twin"] = cell if cell is not None else NONE
            cells.append(_twin_cell(cell))
    return Row(cells, id=f"{ROW_PREFIX}{sid}" if anchored else None, facets=facets)


def _execution_cell(results: RunResults, scenario_id: str, badge: Markup) -> Markup:
    hint = sole_tool_hint(results, scenario_id)
    return badge if hint is None else kit.join([badge, hint], " ")


def _twin_cell(cell: str | None) -> Markup:
    if cell is None:
        return _muted("Not paired")
    return kit.badge(*_twin_words(cell))


def _columns(backbone: Backbone, results: RunResults | None) -> list[Column]:
    columns = [Column("Id"), Column("Kind"), Column("Harm")]
    if backbone.has_hazards:
        columns.append(Column("Hazard"))
    columns += [Column("Deduplication"), Column("Authoring"), Column("Tools")]
    if results is not None:
        columns.append(Column("Execution"))
        if results.twin is not None:
            columns.append(Column("Twin"))
    return columns


def _filter(
    key: str, label: str, values: Mapping[str, str], order: Iterable[str]
) -> list[Filter]:
    """Return a filter over the *order*ed facet values that *values* names."""

    pairs = [(value, values[value]) for value in order if value in values]
    return [Filter(key, label, pairs)] if pairs else []


def _filters(
    rows: Sequence[Row], backbone: Backbone, results: RunResults | None
) -> list[Filter]:
    def seen(key: str) -> set[str]:
        return {r.facets[key] for r in rows if key in r.facets}

    kinds = seen("kind")
    kind_order = [k for k in KINDS if k in kinds] + sorted(kinds - set(KINDS))
    kind_labels = {k: KINDS[k][0] if k in KINDS else k for k in kinds}
    labels = {v: v for v in seen("authoring")}
    tools = {v: _tool_label(v) for v in seen("tool")}
    filters = [
        *_filter("kind", "Kind", kind_labels, kind_order),
        *_filter("authoring", "Authoring", labels, sorted(labels)),
        *_filter("tool", "Tools", tools, sorted(tools, key=lambda v: (v == NONE, v))),
    ]
    if results is not None:
        runs = {v: _outcome_label(v) for v in seen("execution")}
        filters += _filter("execution", "Execution", runs, sorted(runs))
        if results.twin is not None:
            twins = {v: _twin_label(v) for v in seen("twin")}
            filters += _filter("twin", "Twin", twins, sorted(twins))
    return filters


def _outcome_label(facet: str) -> str:
    if facet == "not_run":
        return outcome_words(None)[1]
    return outcome_words(facet)[1] or facet


def _twin_label(facet: str) -> str:
    return "Not paired" if facet == NONE else _twin_words(facet)[1]


def scenario_table(backbone: Backbone, results: RunResults | None) -> Markup:
    """Return the scenario table.

    It has the columns id, kind, harm, hazard (when the run has hazards),
    deduplication, authoring and tools; with *results* it adds execution and,
    when the results pair a twin run, the twin cell.
    """

    context = _Context(
        backbone,
        results,
        placements(backbone),
        AUTHOR not in missing_layers(backbone, None),
    )
    rows = [_row(context, s) for s in backbone.scenarios.values()]
    return kit.table(
        _columns(backbone, results),
        rows,
        TABLE_ID,
        filters=_filters(rows, backbone, results),
        search=True,
        caption="Scenarios, one row each, in id order",
    )


__all__ = ["ROW_PREFIX", "TABLE_ID", "scenario_table"]
