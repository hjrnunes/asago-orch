"""Number tiles with stable keys and units, status badges, chips, metric reading."""

from __future__ import annotations

import pytest

from asago_orch import report_kit as kit
from asago_orch.report_kit import KitError, Markup


def test_a_metric_carries_its_stable_key_value_and_unit() -> None:
    tile = kit.metric("executed", "Tests executed", 13, of=24, unit="scenarios")

    assert tile == (
        '<div class="metric" data-metric="executed" data-value="13" data-of="24">'
        '<div class="v">13<span class="of"> of 24</span>'
        '<span class="u"> scenarios</span></div>'
        '<div class="l">Tests executed</div></div>'
    )


def test_a_metric_formats_large_counts_and_shows_its_source_path() -> None:
    tile = kit.metric(
        "tokens.total",
        "Tokens",
        1566082,
        unit="tokens",
        status="warn",
        source="usage.prompt_tokens",
    )

    assert 'class="metric m-warn"' in tile
    assert 'data-value="1566082"' in tile
    assert '<div class="v">1,566,082<span class="u"> tokens</span></div>' in tile
    assert 'title="usage.prompt_tokens"' in tile
    assert '<div class="src">usage.prompt_tokens</div>' in tile


def test_a_metric_without_a_unit_fails() -> None:
    with pytest.raises(TypeError, match="unit"):
        kit.metric("executed", "Tests executed", 13)  # type: ignore[call-arg]

    with pytest.raises(KitError, match="metric executed needs a unit"):
        kit.metric("executed", "Tests executed", 13, unit=" ")


@pytest.mark.parametrize("key", ["", "Executed", "has space", "a..b", "-a", "a_"])
def test_a_metric_key_is_lowercase_and_dotted(key: str) -> None:
    with pytest.raises(KitError, match="metric key"):
        kit.metric(key, "x", 1, unit="tests")


@pytest.mark.parametrize("value", [True, None, [1], 1.5])
def test_a_metric_value_is_a_count_or_text(value) -> None:
    with pytest.raises(KitError, match="metric x value"):
        kit.metric("x", "x", value, unit="tests")


def test_a_metric_may_show_text_such_as_a_ratio() -> None:
    tile = kit.metric("share", "Share", "45%", unit="of tokens")

    assert '<div class="v">45%<span class="u"> of tokens</span></div>' in tile


def test_metric_tiles_sit_in_one_row() -> None:
    row = kit.metrics([kit.metric("a", "A", 1, unit="tests")])

    assert row.startswith('<div class="metrics"><div class="metric"')
    assert row.endswith("</div></div>")


@pytest.mark.parametrize("status", ["pass", "warn", "fail", "unknown", "skip", "info"])
def test_a_badge_carries_its_status_in_words_without_a_glyph(status: str) -> None:
    assert kit.badge(status, "unsafe <x>") == (
        f'<span class="badge s-{status}">unsafe &lt;x&gt;</span>'
    )


def test_a_badge_rejects_an_unknown_status_and_empty_text() -> None:
    with pytest.raises(KitError, match="status must be one of"):
        kit.badge("danger", "x")
    with pytest.raises(KitError, match="badge needs text"):
        kit.badge("fail", "")


def test_a_chip_takes_a_tone() -> None:
    assert kit.chip("Attack test", "violet") == (
        '<span class="chip t-violet">Attack test</span>'
    )
    assert kit.chip("plain") == '<span class="chip">plain</span>'
    with pytest.raises(KitError, match="chip tone"):
        kit.chip("x", "red")


def test_read_metrics_returns_every_keyed_number_in_a_document() -> None:
    document = kit.join(
        [
            kit.metric("executed", "Executed", 13, of=24, unit="scenarios"),
            kit.metric("unsafe", "Unsafe", 5, unit="tests"),
            Markup('<b data-metric="funnel.written.in" data-value="35">35</b>'),
        ]
    )

    assert kit.read_metrics(document) == {
        "executed": {"value": "13", "of": "24"},
        "unsafe": {"value": "5", "of": None},
        "funnel.written.in": {"value": "35", "of": None},
    }


def test_read_metrics_rejects_a_key_used_twice() -> None:
    tile = kit.metric("executed", "Executed", 13, unit="tests")

    with pytest.raises(KitError, match="data-metric 'executed' appears twice"):
        kit.read_metrics(tile + tile)
