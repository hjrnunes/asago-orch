"""Render ``summary.html``: the report for the people who own the policy.

The summary shows the analysis and the artifacts only, in plain words (no
pipeline terms). It never shows execution, so results cannot reach its first
screen.
"""

from __future__ import annotations

from collections.abc import Sequence

from asago_orch import report_kit as kit
from asago_orch.report_kit import Markup
from asago_orch.reporting.layers import ADAPT, AUTHOR, missing_layers
from asago_orch.reporting.model import Backbone
from asago_orch.reporting.results import RunResults

TITLE = "Run summary"
# What the summary lacks when a layer it shows is missing, in the summary's words.
NOTES = {
    AUTHOR: "No ready-to-run tests were found for this run, so only the planned "
    "tests are shown.",
    ADAPT: "No tool-specific tests were found, so the report does not show which "
    "tools can run each test.",
}


def render_summary(
    backbone: Backbone,
    results: RunResults | None,
    *,
    identity: Sequence[tuple[str, str]],
) -> str:
    """Return ``summary.html`` for *backbone*.

    *results* is accepted so a later section can show preliminary results; the
    overview below it counts the analysis and the artifacts only.
    """

    return kit.page(
        TITLE,
        "end user",
        identity,
        [_overview(backbone, results)],
    )


def _overview(backbone: Backbone, results: RunResults | None) -> Markup:
    tiles = kit.metrics(
        [
            kit.metric(
                "overview.risks",
                "Policy risks analysed",
                backbone.risk_count,
                unit="risks",
            ),
            kit.metric(
                "overview.tests",
                "Tests written",
                len(backbone.scenarios),
                unit="tests",
            ),
        ]
    )
    return kit.section(
        "overview",
        "Overview",
        "What does this report cover?",
        kit.join([tiles, _notes(backbone, results)]),
    )


def _notes(backbone: Backbone, results: RunResults | None) -> Markup:
    items = "".join(
        f'<li data-layer="{layer}">{kit.esc(NOTES[layer])}</li>'
        for layer in missing_layers(backbone, results)
        if layer in NOTES
    )
    return Markup(f'<ul class="layers">{items}</ul>' if items else "")
