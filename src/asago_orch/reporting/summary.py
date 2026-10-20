"""Render ``summary.html``: the report for the people who own the policy.

The summary leads with the analysis and the artifacts, in plain words (no
pipeline terms): how many of the reader's policy risks reached tests, through
which harms and hazards, and how each became a test a tool can run. It never
leads with execution, so results cannot reach its first screen.

It reads from the top down:

- L0 a sentence and four numbers (``summary_headline``);
- L1 the map from policy risks to tests and tools, then the coverage strip and
  the "Find a policy risk" index;
- L2 a card per harm with its hazards and tests, then the policy risks that
  reached no test, with the reason.
"""

from __future__ import annotations

from collections.abc import Sequence

from asago_orch import report_kit as kit
from asago_orch.report_kit import Markup
from asago_orch.reporting.layers import ADAPT, AUTHOR, missing_layers
from asago_orch.reporting.model import Backbone
from asago_orch.reporting.results import RunResults
from asago_orch.reporting.styles import PAGE_CSS
from asago_orch.reporting.views import backbone_map, harm_cards
from asago_orch.reporting.views.backbone import count_noun, harm_views
from asago_orch.reporting.views.coverage import (
    REACHED,
    coverage_strip,
    not_covered,
    risk_index,
)

TITLE = "Run summary"
CONFIDENTIAL = "Confidential: contains test attacks and system responses"
# What the summary lacks when a layer it shows is missing, in the summary's words.
NOTES = {
    AUTHOR: "No ready-to-run tests were found for this run, so only the planned "
    "tests are shown.",
    ADAPT: "No tool-specific tests were found, so the report does not show which "
    "tools can run each test.",
}
# Scenario kind -> its place in the runnable split.
ATTACK = "adversarial"
EVERYDAY = "functional"


def render_summary(
    backbone: Backbone,
    results: RunResults | None,
    *,
    identity: Sequence[tuple[str, str]],
) -> str:
    """Return ``summary.html`` for *backbone*.

    *results* is accepted so a later section can show preliminary results; the
    sections below count the analysis and the artifacts only.
    """

    return kit.page(
        TITLE,
        "end user",
        identity,
        [
            _overview(backbone, results),
            _map(backbone),
            _coverage(backbone),
            _harms(backbone),
            _not_covered(backbone),
        ],
        banner=CONFIDENTIAL,
        footer=CONFIDENTIAL,
        extra_css=PAGE_CSS,
    )


# --- L0 -----------------------------------------------------------------------------


def summary_headline(backbone: Backbone) -> Markup:
    """Return the headline sentence and four number tiles.

    The numbers count the analysis and the artifacts: the policy risks that
    reached tests, the harms they lead to that have tests, the tests written
    (the published scenarios) and the runnable tests, which are the written
    tests that have an artifact package, split into attack tests and everyday
    checks. There is no ``results`` argument, so execution cannot reach L0.

    A harm that comes from the use case cites no policy risk, so no policy
    risk reached tests through it; a line after the tiles counts those apart.
    """

    reached = sum(risk.coverage == REACHED for risk in backbone.risks)
    views = harm_views(backbone)
    with_tests = [v for v in views if any(sid in backbone.scenarios for sid in v.tests)]
    policy_harms = [v for v in views if v.risks]
    through = [v for v in with_tests if v.risks]
    from_use_case = len(with_tests) - len(through)

    written = len(backbone.scenarios)
    runnable = [
        s for s in backbone.scenarios.values() if s.scenario_id in backbone.packages
    ]
    attack = sum(s.kind == ATTACK for s in runnable)
    everyday = sum(s.kind == EVERYDAY for s in runnable)
    split = _split(attack, everyday, len(runnable) - attack - everyday)

    first = (
        f"{reached} of your {count_noun(backbone.risk_count, 'policy risk')} "
        "reached tests"
    )
    if through:
        first += f", through {count_noun(len(through), 'harm')}"
    if not written:
        second = "No tests were written"
    else:
        second = f"{count_noun(written, 'test')} written; {len(runnable)} runnable"
        if runnable:
            second += f" ({split})"
    tiles = kit.metrics(
        [
            kit.metric(
                "overview.risks-reached",
                "Policy risks that reached tests",
                reached,
                of=backbone.risk_count,
                unit="risks",
            ),
            kit.metric(
                "overview.harms-reached",
                "Harms with tests, from your policy risks",
                len(through),
                of=len(policy_harms),
                unit="harms",
            ),
            kit.metric(
                "overview.tests-written", "Tests written", written, unit="tests"
            ),
            kit.metric(
                "overview.tests-runnable",
                f"Runnable tests ({split})" if runnable else "Runnable tests",
                len(runnable),
                unit="tests",
            ),
        ]
    )
    return kit.join(
        [
            Markup(f'<p class="lead">{kit.esc(f"{first}. {second}.")}</p>'),
            tiles,
            _use_case_note(from_use_case),
        ]
    )


def _split(attack: int, everyday: int, other: int) -> str:
    """Return "2 attack tests, 3 everyday checks", plus any test of another kind."""

    parts = [count_noun(attack, "attack test"), count_noun(everyday, "everyday check")]
    if other:
        parts.append(f"{other} of another kind")
    return ", ".join(parts)


def _use_case_note(harms: int) -> Markup:
    if not harms:
        return Markup("")
    start = (
        "1 more harm with tests comes"
        if harms == 1
        else f"{harms} more harms with tests come"
    )
    return Markup(
        '<p class="muted small">'
        f"{kit.esc(start)} from your use case, not from a policy risk.</p>"
    )


def _notes(backbone: Backbone, results: RunResults | None) -> Markup:
    items = "".join(
        f'<li data-layer="{layer}">{kit.esc(NOTES[layer])}</li>'
        for layer in missing_layers(backbone, results)
        if layer in NOTES
    )
    return Markup(f'<ul class="layers">{items}</ul>' if items else "")


def _overview(backbone: Backbone, results: RunResults | None) -> Markup:
    return kit.section(
        "overview",
        "Overview",
        "How many of your policy risks reached tests, and how many tests can run?",
        kit.join([summary_headline(backbone), _notes(backbone, results)]),
    )


# --- L1 -----------------------------------------------------------------------------


def _map(backbone: Backbone) -> Markup:
    return kit.section(
        "map",
        "Map",
        "How do your policy risks lead to harms, tests and tools?",
        backbone_map(backbone, audience="end user"),
    )


def _coverage(backbone: Backbone) -> Markup:
    return kit.section(
        "coverage",
        "Your policy risks",
        "Which of your policy risks reached tests, and what became of the others?",
        kit.join([coverage_strip(backbone), risk_index(backbone)]),
    )


# --- L2 -----------------------------------------------------------------------------


def _harms(backbone: Backbone) -> Markup:
    return kit.section(
        "harms",
        "Harms and tests",
        "What can go wrong, how can it happen, and which tests cover it?",
        harm_cards(
            backbone,
            audience="end user",
            test_href=lambda scenario_id: f"#test-{scenario_id}",
        ),
    )


def _not_covered(backbone: Backbone) -> Markup:
    return kit.section(
        "not-covered",
        "Not covered",
        "Which of your policy risks did not reach a test, and why?",
        not_covered(backbone),
    )
