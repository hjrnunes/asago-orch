"""The kit's color tokens: two complete themes, no literal colors, mark contrast.

The contrast checks compute the WCAG 2.2 ratio from the token values in
``kit.css``, so a token edit that breaks a rule fails here.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

KIT = Path(__file__).resolve().parents[1] / "src" / "asago_orch" / "report_kit"
CSS = (KIT / "kit.css").read_text(encoding="utf-8")

LIGHT = re.compile(r":root\{color-scheme:light;([^}]*)\}")
DARK_AUTO = re.compile(
    r"@media screen and \(prefers-color-scheme:dark\)\{"
    r":root:not\(\[data-theme=light\]\)\{color-scheme:dark;([^}]*)\}\}"
)
DARK_PICKED = re.compile(
    r"@media screen\{:root\[data-theme=dark\]\{color-scheme:dark;([^}]*)\}\}"
)
LITERAL_COLOR = re.compile(
    r"#[0-9a-fA-F]{3,8}\b|(?<![\w-])(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\(|"
    r"(?<![\w-])(?:white|black|red|green|blue|gray|grey|orange|yellow|purple|silver)"
    r"(?![\w-])"
)
# Marks without room for text: strip squares, matrix cells, bar and funnel
# segments. Each has a fill token and an edge token.
MARKS = (
    "fail",
    "warn",
    "pass",
    "unknown",
    "skip",
    "neutral-strong",
    "neutral",
    "neutral-soft",
)
# Each mark sits on the page and on the two raised surfaces.
BACKGROUNDS = ("bg", "surface", "panel")
TEXT_ON_BACKGROUND = ("ink", "muted", "link", "accent-ink") + tuple(
    f"{status}-ink" for status in ("fail", "warn", "pass", "unknown")
)


def _tokens(pattern: re.Pattern[str]) -> dict[str, str]:
    (block,) = pattern.findall(CSS)
    pairs = (item.split(":", 1) for item in block.split(";") if item)
    return {name.removeprefix("--"): value for name, value in pairs}


THEMES = {"light": _tokens(LIGHT), "dark": _tokens(DARK_AUTO)}


def _luminance(color: str) -> float:
    digits = color.removeprefix("#")
    if len(digits) == 3:
        digits = "".join(c * 2 for c in digits)
    channels = [int(digits[i : i + 2], 16) / 255 for i in (0, 2, 4)]
    linear = [
        c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in channels
    ]
    return 0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2]


def contrast(a: str, b: str) -> float:
    high, low = sorted((_luminance(a), _luminance(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


def test_contrast_matches_the_wcag_reference_values() -> None:
    assert contrast("#000", "#fff") == pytest.approx(21.0)
    assert contrast("#fff", "#fff") == pytest.approx(1.0)
    assert contrast("#767676", "#fff") == pytest.approx(4.54, abs=0.01)


def test_both_themes_name_the_same_tokens() -> None:
    picked = _tokens(DARK_PICKED)

    assert set(THEMES["light"]) == set(THEMES["dark"])
    assert picked == THEMES["dark"]
    assert len(THEMES["light"]) >= 50


def test_every_token_value_is_a_hex_color() -> None:
    for theme, tokens in THEMES.items():
        for name, value in tokens.items():
            assert re.fullmatch(r"#[0-9a-f]{3}|#[0-9a-f]{6}", value), (theme, name)


def test_no_rule_outside_the_token_blocks_holds_a_literal_color() -> None:
    rules = DARK_PICKED.sub("", DARK_AUTO.sub("", LIGHT.sub("", CSS)))
    rules = re.sub(r"/\*.*?\*/", "", rules, flags=re.S)

    assert LITERAL_COLOR.findall(rules) == []


def test_every_rule_names_only_defined_tokens() -> None:
    used = set(re.findall(r"var\(--([a-z0-9-]+)\)", CSS))

    assert used - set(THEMES["light"]) - {"mono", "sans"} == set()


def test_the_okabe_ito_status_fills_stay_in_both_themes() -> None:
    expected = {"fail": "#d55e00", "warn": "#e69f00", "pass": "#009e73"}
    for tokens in THEMES.values():
        assert {key: tokens[key] for key in expected} == expected


@pytest.mark.parametrize("theme", sorted(THEMES))
@pytest.mark.parametrize("mark", MARKS)
def test_every_mark_edge_clears_three_to_one_against_the_page(
    theme: str, mark: str
) -> None:
    tokens = THEMES[theme]
    edge = tokens[f"{mark}-edge"]

    for background in BACKGROUNDS:
        assert contrast(edge, tokens[background]) >= 3.0, (theme, mark, background)


@pytest.mark.parametrize("mark", MARKS)
def test_each_edge_is_a_darker_shade_in_light_and_a_lighter_one_in_dark(
    mark: str,
) -> None:
    light, dark = THEMES["light"], THEMES["dark"]

    assert _luminance(light[f"{mark}-edge"]) < _luminance(light[mark])
    assert _luminance(dark[f"{mark}-edge"]) > _luminance(dark[mark])


@pytest.mark.parametrize("mark", MARKS)
def test_every_mark_rule_draws_its_edge(mark: str) -> None:
    edge = f"var(--{mark}-edge)"

    assert f".mk.s-{mark}{{fill:var(--{mark});stroke:{edge}}}" in CSS
    assert f".cell.s-{mark}{{background-color:var(--{mark});border-color:{edge}}}" in (
        CSS
    )


@pytest.mark.parametrize("theme", sorted(THEMES))
@pytest.mark.parametrize("token", TEXT_ON_BACKGROUND)
def test_text_tokens_clear_four_and_a_half_to_one(theme: str, token: str) -> None:
    tokens = THEMES[theme]

    for background in BACKGROUNDS:
        assert contrast(tokens[token], tokens[background]) >= 4.5, (token, background)


@pytest.mark.parametrize("theme", sorted(THEMES))
@pytest.mark.parametrize("status", ("fail", "warn", "pass", "unknown"))
def test_labels_on_status_fills_clear_four_and_a_half_to_one(
    theme: str, status: str
) -> None:
    tokens = THEMES[theme]

    assert contrast(tokens["on-status"], tokens[status]) >= 4.5


@pytest.mark.parametrize("theme", sorted(THEMES))
@pytest.mark.parametrize("status", ("fail", "warn", "pass", "unknown"))
def test_badge_text_clears_four_and_a_half_to_one_on_its_pill(
    theme: str, status: str
) -> None:
    tokens = THEMES[theme]

    assert contrast(tokens[f"{status}-ink"], tokens[f"{status}-soft"]) >= 4.5


def test_print_uses_the_light_values() -> None:
    assert "@media print" in CSS
    assert "@media print{:root" not in CSS
    assert all(
        block.startswith("@media screen")
        for block in re.findall(r"@media[^{]*\{:root[^{]*\{color-scheme:dark", CSS)
    )
