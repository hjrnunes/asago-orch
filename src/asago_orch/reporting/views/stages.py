"""The stage strip: one chip per pipeline stage, with its status.

The chips come from the run record's ``stages``, in pipeline order. A stage whose
owner wrote a ``stage-summary.json`` links to its own report. A report built
from component outputs alone has no run record; its chips then come from the
stage summaries and show the owner's own status.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from typing import Any

from asago_orch import report_kit as kit
from asago_orch.report_kit import Markup

# The order a run takes its stages in; a stage it does not name follows by name.
STAGE_ORDER = (
    "discover",
    "generate",
    "author",
    "adapt",
    "execute",
    "evaluate",
    "score",
)
# Run-record stage status -> kit badge status.
STAGE_STATUS = {
    "succeeded": "pass",
    "reused": "info",
    "running": "info",
    "partial": "warn",
    "blocked": "warn",
    "interrupted": "warn",
    "failed": "fail",
    "not_attempted": "skip",
    "not_planned": "skip",
}
# Where a stage's report sits from the page, which lives in ``runs/<id>/report/``.
REPORT_HREF = "../stages/{stage}/output/report/{report}"
_STAGE_NAME = re.compile(r"[a-z][a-z0-9_-]*")
# A relative link: no scheme and no leading slash (the stage summary schema's rule).
_RELATIVE = re.compile(r"(?![a-zA-Z][a-zA-Z0-9+.-]*:)(?!/)[^\s\\]+")


def stage_strip(
    run: Mapping[str, Any] | None,
    summaries: Mapping[str, Mapping[str, Any]],
    *,
    linked: bool = True,
) -> Markup:
    """Return one chip per stage: its name, its status and a link to its report.

    *run* is the run record (or None); *summaries* holds each stage's parsed
    ``stage-summary.json`` by stage name. A stage without a usable summary has
    no link, and neither has any stage when the page does not sit in the run's
    ``report/`` directory (*linked* False), where the relative link would
    dangle. Returns nothing when there is no stage to show.
    """

    shown = summaries if linked else {}
    chips = [_chip(stage, status, shown) for stage, status in _stages(run, summaries)]
    if not chips:
        return Markup("")
    return Markup(f'<ul class="stages" aria-label="Stages">{kit.join(chips)}</ul>')


def _stages(
    run: Mapping[str, Any] | None, summaries: Mapping[str, Mapping[str, Any]]
) -> list[tuple[str, str]]:
    """Return ``(stage, status)`` pairs in pipeline order."""

    recorded = run.get("stages") if run is not None else None
    if isinstance(recorded, Mapping) and recorded:
        found = {
            str(stage): str(status or "unknown") for stage, status in recorded.items()
        }
    else:
        found = {
            stage: str(summary.get("status") or "unknown")
            for stage, summary in summaries.items()
        }
    return sorted(found.items(), key=lambda pair: _order(pair[0]))


def _order(stage: str) -> tuple[int, str]:
    known = STAGE_ORDER.index(stage) if stage in STAGE_ORDER else len(STAGE_ORDER)
    return known, stage


def _chip(
    stage: str, status: str, summaries: Mapping[str, Mapping[str, Any]]
) -> Markup:
    href = _report_href(stage, summaries.get(stage))
    name = kit.esc(stage)
    if href is not None:
        name = Markup(f'<a href="{kit.esc(href)}">{name}</a>')
    # A status the strip does not know is shown as written, in the unknown tone.
    badge = kit.badge(STAGE_STATUS.get(status) or _summary_status(status), status)
    return Markup(f'<li data-stage="{kit.esc(stage)}"><b>{name}</b> {badge}</li>')


def _summary_status(status: str) -> str:
    """Return *status* when it is a kit status (a stage summary's own), else unknown."""

    return status if status in kit.STATUSES else "unknown"


def _report_href(stage: str, summary: Mapping[str, Any] | None) -> str | None:
    if summary is None or not _STAGE_NAME.fullmatch(stage):
        return None
    report = summary_report(summary)
    if report is None:
        return None
    return REPORT_HREF.format(stage=stage, report=report)


def summary_report(summary: Mapping[str, Any]) -> str | None:
    """Return the report a stage summary names, relative to its ``report/``, or None.

    The name must be a relative link (the stage summary schema's rule).
    """

    report = summary.get("report")
    if not isinstance(report, str) or not _RELATIVE.fullmatch(report):
        return None
    return report


__all__ = ["STAGE_ORDER", "STAGE_STATUS", "stage_strip", "summary_report"]
