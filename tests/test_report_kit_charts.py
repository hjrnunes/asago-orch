"""Charts: a stacked bar from zero, a funnel that must foot, a labelled strip."""

from __future__ import annotations

import re

import pytest

from asago_orch import report_kit as kit
from asago_orch.report_kit import (
    Drop,
    FootingError,
    FunnelStep,
    KitError,
    Segment,
    StripCell,
    StripGroup,
)


def _steps() -> list[FunnelStep]:
    return [
        FunnelStep(
            "written",
            "Written",
            35,
            24,
            (
                Drop("duplicate", "Duplicate", 8),
                Drop("analytical", "Analytical only", 3),
            ),
        ),
        FunnelStep(
            "authored",
            "Authored",
            24,
            13,
            (
                Drop(
                    "failed",
                    "Author failed",
                    11,
                    href="#scenarios?author=failed",
                    tone="fail",
                ),
            ),
        ),
        FunnelStep("executed", "Executed", 13, 13),
    ]


def test_a_stacked_bar_starts_at_zero_and_states_every_count() -> None:
    bar = kit.stacked_bar(
        [
            Segment("unsafe", "Unsafe", 5, "fail"),
            Segment("blocked", "Blocked", 3, "warn"),
            Segment("safe", "Safe", 0, "pass"),
            Segment("unclear", "Unclear", 92, "unknown"),
        ],
        key="outcomes",
        label="Outcomes",
    )

    rects = re.findall(
        r'<rect class="mk s-(\w+)" x="([\d.]+)%" y="0.5" width="([\d.]+)%"', bar
    )
    assert rects == [("fail", "0", "5"), ("warn", "5", "3"), ("unknown", "8", "92")]
    assert 'aria-label="Outcomes: Unsafe 5, Blocked 3, Safe 0, Unclear 92"' in bar
    assert '<b data-metric="outcomes.safe" data-value="0">0</b>' in bar
    assert '<text class="ml" x="54%" y="14" text-anchor="middle">92</text>' in bar
    assert ">5</text>" not in bar
    assert set(kit.read_metrics(bar)) == {
        "outcomes.unsafe",
        "outcomes.blocked",
        "outcomes.safe",
        "outcomes.unclear",
    }


def test_a_neutral_segment_labels_its_count_in_the_text_color() -> None:
    bar = kit.stacked_bar([Segment("dup", "Duplicate", 4)], key="b", label="Bar")

    assert '<text class="ml on-neutral" x="50%"' in bar


def test_an_empty_bar_draws_only_its_track() -> None:
    bar = kit.stacked_bar([Segment("none", "None", 0)], key="b", label="Bar")

    assert '<rect class="mk ' not in bar
    assert 'class="mk-track"' in bar


@pytest.mark.parametrize(
    ("segment", "message"),
    [
        (Segment("a", "A", -1), "segment a count must be a non-negative integer"),
        (Segment("a", "A", True), "segment a count"),
        (Segment("a", "A", 1, "red"), "segment a tone must be one of"),
        (Segment("A b", "A", 1), "segment key"),
    ],
)
def test_a_stacked_bar_rejects_a_malformed_segment(
    segment: Segment, message: str
) -> None:
    with pytest.raises(KitError, match=message):
        kit.stacked_bar([segment], key="b", label="Bar")


def test_a_funnel_shows_each_step_its_drops_and_their_counts() -> None:
    table = kit.funnel(_steps(), key="funnel", label="Test funnel")

    assert kit.read_metrics(table) == {
        "funnel.written.in": {"value": "35", "of": None},
        "funnel.written.out": {"value": "24", "of": None},
        "funnel.written.duplicate": {"value": "8", "of": None},
        "funnel.written.analytical": {"value": "3", "of": None},
        "funnel.authored.in": {"value": "24", "of": None},
        "funnel.authored.out": {"value": "13", "of": None},
        "funnel.authored.failed": {"value": "11", "of": None},
        "funnel.executed.in": {"value": "13", "of": None},
        "funnel.executed.out": {"value": "13", "of": None},
    }
    assert '<a href="#scenarios?author=failed">Author failed</a>' in table


def test_every_funnel_bar_shares_the_first_step_scale() -> None:
    table = kit.funnel(_steps(), key="funnel", label="Test funnel")

    widths = re.findall(
        r'class="mk s-neutral-strong" x="0%" y="0.5" width="([\d.]+)%"', table
    )
    assert widths == ["68.571", "37.143", "37.143"]


def test_a_funnel_step_that_does_not_foot_fails_the_render() -> None:
    steps = _steps()
    steps[1] = FunnelStep("authored", "Authored", 24, 14, steps[1].drops)

    with pytest.raises(FootingError, match="authored: 24 in is not 14 out plus 11"):
        kit.funnel(steps, key="funnel", label="Test funnel")


def test_a_funnel_step_must_take_what_the_previous_step_passed_on() -> None:
    steps = _steps()
    steps[2] = FunnelStep("executed", "Executed", 12, 12)

    with pytest.raises(
        FootingError, match="executed: 12 in is not the 13 that step authored"
    ):
        kit.funnel(steps, key="funnel", label="Test funnel")


def test_an_empty_funnel_fails() -> None:
    with pytest.raises(FootingError, match="at least one step"):
        kit.funnel([], key="funnel", label="Test funnel")


def test_footing_errors_are_kit_errors() -> None:
    assert issubclass(FootingError, KitError)


def test_a_strip_labels_each_group_and_marks_each_square_with_a_glyph() -> None:
    groups = [
        StripGroup(
            "unsafe",
            "unsafe",
            "fail",
            [StripCell("Fraud", "#risk-fraud"), StripCell("Bias <x>", "#risk-bias")],
        ),
        StripGroup(
            "outside", "outside what the assistant controls", "skip", [StripCell("IP")]
        ),
    ]

    html = kit.strip(groups, key="risks")

    assert '<b data-metric="risks.unsafe" data-value="2">2</b> unsafe' in html
    assert (
        '<a class="cell s-fail" href="#risk-fraud" title="Fraud" '
        'aria-label="Fraud: fail">✕</a>'
    ) in html
    assert 'title="Bias &lt;x&gt;"' in html
    assert (
        '<span class="cell s-skip" role="img" title="IP" aria-label="IP: skip">–</span>'
        in html
    )
    assert "outside what the assistant controls" in html


def test_a_strip_group_needs_a_mark_status() -> None:
    with pytest.raises(KitError, match="strip group g status"):
        kit.strip([StripGroup("g", "G", "info", [])], key="risks")
