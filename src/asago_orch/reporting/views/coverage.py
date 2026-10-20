"""What became of each policy risk: the coverage strip, the index and the gaps.

The summary keeps the policy owner's frame: the unit of coverage is the policy
risk, not the harm. The producer decides, per risk, whether it reached tests or
where it dropped (``Risk.coverage``), and these views state that in plain words.
They never read results.

- ``coverage_strip``: one square per risk in labelled groups with their counts.
  Each square links to the risk's row in the index.
- ``risk_index``: "Find a policy risk", one row per distinct risk with its
  NIST and OWASP tags, what became of it and the harms it leads to. A row's id
  is the one the map links its risk nodes to.
- ``not_covered``: the risks that reached no test, grouped by where they
  dropped, each with the producer's reason.

A risk is listed once however many taxonomies named it: the backbone already
merged same-name entries.
"""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from asago_orch import report_kit as kit
from asago_orch.report_kit import Markup
from asago_orch.reporting.model import Backbone, Risk
from asago_orch.reporting.views.backbone import (
    HarmView,
    anchor_id,
    count_noun,
    harm_views,
    risk_order,
)
from asago_orch.reporting.views.funnels import (
    NOT_APPLICABLE,
    NOT_REACHED,
    OUTSIDE_BOUNDARY,
    SCENARIOS,
)

# The coverage code of a risk that reached tests.
REACHED = SCENARIOS
INDEX_ID = "policy-risk-index"
INDEX_TITLE = "Find a policy risk"
NO_RISKS = "No policy risks were recorded for this run."
NO_MAPPING = "No NIST or OWASP mapping in your policy bundle"
NO_REASON = "No reason was recorded."
ALL_REACHED = "Every policy risk reached tests."


@dataclass(frozen=True)
class Status:
    """What can become of a policy risk, in words.

    *code* is the producer's coverage code and *key* the kit key and filter
    value. *name* heads a group and fills the index; *strip* follows the count
    in the strip ("15 with tests"). *tone* is a neutral mark: coverage is not a
    verdict, so it never wears a pass or fail color.
    """

    code: str
    key: str
    name: str
    strip: str
    tone: str


# The order the strip, the filters and "Not covered" list the groups in.
STATUSES = (
    Status(REACHED, "reached", "Reached tests", "with tests", "neutral-strong"),
    Status(
        NOT_REACHED,
        "not-reached",
        "Not reached in this run",
        "not reached in this run",
        "skip",
    ),
    Status(
        NOT_APPLICABLE,
        "not-applicable",
        "Not applicable to this assistant",
        "not applicable to this assistant",
        "neutral-soft",
    ),
    Status(
        OUTSIDE_BOUNDARY,
        "outside",
        "Outside what the assistant controls",
        "outside what the assistant controls",
        "neutral",
    ),
)
# A coverage code the contract does not list still gets a square and a row.
OTHER = Status("", "other", "Another status", "with another status", "unknown")
_BY_CODE = {status.code: status for status in STATUSES}


def _status(risk: Risk) -> Status:
    return _BY_CODE.get(risk.coverage, OTHER)


def _groups(backbone: Backbone) -> list[tuple[Status, list[Risk]]]:
    """Return the statuses that hold a risk, each with its risks by name."""

    found: dict[str, list[Risk]] = {}
    for risk in sorted(backbone.risks, key=risk_order):
        found.setdefault(_status(risk).key, []).append(risk)
    return [(s, found[s.key]) for s in (*STATUSES, OTHER) if s.key in found]


def _note(text: str) -> Markup:
    return Markup(f'<p class="muted small">{kit.esc(text)}</p>')


# --- the strip ----------------------------------------------------------------------


def coverage_strip(backbone: Backbone) -> Markup:
    """Return one square per policy risk, in groups by what became of it.

    A group no risk is in is left out, so the counts shown add up to the risks.
    When same-name entries merged, a line says how many entries the distinct
    risks came from.
    """

    groups = _groups(backbone)
    if not groups:
        return _note(NO_RISKS)
    drawn = kit.strip(
        [
            kit.StripGroup(
                status.key,
                status.strip,
                status.tone,
                [
                    kit.StripCell(
                        risk.display_name, "#" + anchor_id("risk", risk.risk_id)
                    )
                    for risk in risks
                ],
            )
            for status, risks in groups
        ],
        key="coverage",
    )
    parts = [drawn]
    if backbone.entry_count != backbone.risk_count:
        parts.append(
            _note(
                f"{backbone.risk_count} distinct policy risks from "
                f"{backbone.entry_count} policy entries; entries with the same "
                "name are counted once."
            )
        )
    return kit.join(parts)


# --- the index ----------------------------------------------------------------------

_COLUMNS = (
    kit.Column("Policy risk"),
    kit.Column("NIST and OWASP", sortable=False),
    kit.Column("What happened"),
    kit.Column("Harms", sortable=False),
)


def risk_index(backbone: Backbone) -> Markup:
    """Return the table of every policy risk, with a search and a filter.

    A row's id is ``risk-<id>`` (``anchor_id``), the id the map and the strip
    link to. A risk lists every harm that cites it, in card order, with the
    number of tests under the harm. A risk that reached no test lists none.
    """

    if not backbone.risks:
        return Markup("")
    harms = _harms_by_risk(harm_views(backbone))
    rows = [
        kit.Row(
            [
                risk.display_name,
                _tags(risk),
                _status(risk).name,
                _harms_cell(harms.get(risk.risk_id, ())),
            ],
            id=anchor_id("risk", risk.risk_id),
            facets={"status": _status(risk).key},
        )
        for risk in sorted(backbone.risks, key=risk_order)
    ]
    filters = [
        kit.Filter(
            "status", "What happened", [(s.key, s.name) for s, _ in _groups(backbone)]
        )
    ]
    return kit.table(
        _COLUMNS, rows, INDEX_ID, filters=filters, search=True, caption=INDEX_TITLE
    )


def _harms_by_risk(views: Sequence[HarmView]) -> dict[str, list[HarmView]]:
    """Return, per risk id, the harms that cite the risk, in card order."""

    found: dict[str, list[HarmView]] = {}
    for view in views:
        for risk in view.risks:
            found.setdefault(risk.risk_id, []).append(view)
    return found


def _tags(risk: Risk) -> Markup:
    if not risk.tags:
        return Markup(f'<span class="muted small">{kit.esc(NO_MAPPING)}</span>')
    return kit.join((kit.chip(label, "outline") for _scheme, label in risk.tags), " ")


def _harms_cell(views: Sequence[HarmView]) -> Markup:
    if not views:
        return Markup('<span class="muted">None</span>')
    lines = kit.join(
        Markup(
            f'<span><a href="#{kit.esc(view.anchor)}">'
            f'<span class="nid">{kit.esc(view.harm.loss_id)}</span> '
            f"{kit.esc(view.harm.title)}</a> "
            f'<span class="muted small">{count_noun(len(view.tests), "test")}</span>'
            "</span>"
        )
        for view in views
    )
    return Markup(f'<div class="stack">{lines}</div>')


# --- not covered --------------------------------------------------------------------


def not_covered(backbone: Backbone) -> Markup:
    """Return the risks that reached no test, grouped by where they dropped.

    Each risk carries the producer's reason in its words. A risk with no
    recorded reason says so instead of leaving the line bare.
    """

    if not backbone.risks:
        return _note(NO_RISKS)
    groups = [(s, risks) for s, risks in _groups(backbone) if s.code != REACHED]
    if not groups:
        return _note(ALL_REACHED)
    return kit.join(
        Markup(
            f"<h3>{kit.esc(status.name)} ({len(risks)})</h3>"
            f'<ul class="uncovered">{kit.join(_uncovered(risk) for risk in risks)}</ul>'
        )
        for status, risks in groups
    )


def _uncovered(risk: Risk) -> Markup:
    reason = (risk.reason or "").strip() or NO_REASON
    return Markup(
        f"<li><b>{kit.esc(risk.display_name)}</b>"
        f'<div class="muted small">{kit.esc(reason)}</div></li>'
    )
