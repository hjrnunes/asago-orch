"""Asago report kit v1: helpers that render static, offline HTML reports.

Orch is the authority for this directory (``src/asago_orch/report_kit/``); the
producer and the consumer mirror it byte for byte, so this module imports only
the standard library (Python 3.11 or later). Every helper returns ``Markup``:
plain text it receives is escaped, and ``Markup`` it receives is trusted.
Rendering reads no clock, environment, or random source, so the same inputs
give the same bytes.
"""

from __future__ import annotations

import html
import re
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from functools import cache
from html.parser import HTMLParser
from pathlib import Path
from typing import Any

KIT_VERSION = "report-kit-v1"
AUDIENCES = ("end user", "developer")
THEME_STORAGE_KEY = "asago-report-theme"
_HERE = Path(__file__).resolve().parent
_ID = re.compile(r"[A-Za-z][A-Za-z0-9_.:-]*")
_LITERAL_COLOR = re.compile(
    r"#[0-9a-fA-F]{3,8}\b|(?<![\w-])(?:rgba?|hsla?|hwb|lab|lch|oklab|oklch|color)\(|"
    r"(?<![\w-])(?:white|black|red|green|blue|gray|grey|orange|yellow|purple|silver)"
    r"(?![\w-])"
)
_REMOTE = re.compile(r"^\s*(?:[a-zA-Z][a-zA-Z0-9+.-]*:)?//|^\s*https?:", re.I)
_REMOTE_CSS = re.compile(r"@import|url\(\s*['\"]?\s*(?:https?:)?//", re.I)
# Applies the stored theme before the first paint, so the page never flashes
# the other theme; without storage the page follows the system setting.
THEME_BOOT = (
    f"try{{var t=localStorage.getItem('{THEME_STORAGE_KEY}');"
    "if(t==='light'||t==='dark')document.documentElement.setAttribute('data-theme',t);"
    "}catch(e){}"
)
THEME_CONTROL = (
    '<div id="theme" class="theme" role="group" aria-label="Color theme" hidden>'
    "<span>Theme</span>"
    '<button type="button" data-theme-set="auto" title="Follow the system setting">'
    "Auto</button>"
    '<button type="button" data-theme-set="light">Light</button>'
    '<button type="button" data-theme-set="dark">Dark</button></div>'
)


class KitError(ValueError):
    """A helper received input it cannot render faithfully."""


class Markup(str):
    """Trusted HTML: helpers escape plain ``str`` and pass ``Markup`` through."""

    __slots__ = ()


def esc(value: Any) -> Markup:
    """Return *value* as HTML: ``Markup`` unchanged, anything else escaped."""

    if isinstance(value, Markup):
        return value
    return Markup(html.escape("" if value is None else str(value), quote=True))


def join(parts: Iterable[Any], separator: str = "") -> Markup:
    """Escape and concatenate *parts*."""

    return Markup(esc(separator).join(esc(part) for part in parts))


def _attr(name: str, value: Any) -> str:
    return "" if value is None else f' {name}="{esc(value)}"'


def _check_id(value: str, what: str) -> str:
    if not isinstance(value, str) or not _ID.fullmatch(value):
        raise KitError(f"{what} must be an HTML id (a letter, then [A-Za-z0-9_.:-])")
    return value


def _check_choice(value: Any, choices: Sequence[str], what: str) -> str:
    if value not in choices:
        raise KitError(f"{what} must be one of {', '.join(choices)}, not {value!r}")
    return str(value)


@cache
def stylesheet() -> str:
    """Return ``kit.css``, which every page inlines."""

    return (_HERE / "kit.css").read_text(encoding="utf-8")


@cache
def script() -> str:
    """Return ``kit.js``, which every page inlines."""

    return (_HERE / "kit.js").read_text(encoding="utf-8")


class _ResourceScan(HTMLParser):
    """Collect every attribute that would make a browser fetch something."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.problems: list[str] = []
        self._in_style = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = {name: value or "" for name, value in attrs}
        self._in_style = tag == "style"
        if tag == "script" and "src" in values:
            self.problems.append(f"<script src={values['src']!r}>")
        if tag == "link" and "href" in values:
            self.problems.append(f"<link href={values['href']!r}>")
        if _REMOTE.match(values.get("src", "")):
            self.problems.append(f"<{tag} src={values['src']!r}>")
        if _REMOTE_CSS.search(values.get("style", "")):
            self.problems.append(f"<{tag} style> loads a resource")

    def handle_endtag(self, tag: str) -> None:
        self._in_style = False

    def handle_data(self, data: str) -> None:
        if self._in_style and _REMOTE_CSS.search(data):
            self.problems.append("<style> imports or loads a resource")


def check_offline(document: str) -> None:
    """Raise ``KitError`` when *document* loads a script, style, or remote source."""

    scan = _ResourceScan()
    scan.feed(document)
    scan.close()
    if scan.problems:
        raise KitError("report is not offline-complete: " + "; ".join(scan.problems))


def check_css(css: str) -> None:
    """Raise ``KitError`` when report CSS holds a literal color or a remote load."""

    found = _LITERAL_COLOR.findall(css)
    if found:
        raise KitError(f"report CSS must use kit color tokens, not {found[0]!r}")
    if _REMOTE_CSS.search(css):
        raise KitError("report CSS must not import or load remote resources")


def _identity(identity: Sequence[tuple[str, Any]]) -> str:
    items = "".join(
        f"<span>{esc(label)} <b>{esc(v)}</b></span>" for label, v in identity
    )
    return f'<p class="meta">{items}</p>' if items else ""


def page(
    title: str,
    audience: str,
    identity: Sequence[tuple[str, Any]],
    sections: Sequence[Any],
    *,
    banner: Any = None,
    footer: Any = None,
    extra_css: str = "",
) -> Markup:
    """Render a complete document with the kit's CSS and script inlined.

    *identity* is the header's label and value pairs; *banner* is an
    always-visible marking under them, such as a confidentiality notice.
    *extra_css* holds the report's own layout rules, which may use kit tokens
    only. The page loads nothing from outside the file.
    """

    who = _check_choice(audience, AUDIENCES, "audience")
    check_css(extra_css)
    marking = (
        "" if banner is None else f'<p class="banner" role="note">{esc(banner)}</p>'
    )
    closing = "" if footer is None else f"<p>{esc(footer)}</p>"
    document = (
        '<!DOCTYPE html>\n<html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="color-scheme" content="light dark">'
        f'<meta name="generator" content="{KIT_VERSION}">'
        f"<title>{esc(title)}</title><script>{THEME_BOOT}</script>"
        f"<style>{stylesheet()}{extra_css}</style></head>"
        f'<body data-audience="{esc(who)}"><header class="top"><div class="in">'
        f'<div class="hd"><h1>{esc(title)}</h1>{_identity(identity)}{marking}</div>'
        f"{THEME_CONTROL}</div></header><main>{join(sections)}</main>"
        f'<footer class="foot">{closing}<p>Rendered with {KIT_VERSION} for {who}s.'
        "</p></footer>"
        f"<script>{script()}</script></body></html>\n"
    )
    check_offline(document)
    return Markup(document)


def section(id: str, title: str, question: str, body: Any) -> Markup:
    """Render a report section with the question it answers as its subtitle."""

    _check_id(id, "section id")
    return Markup(
        f'<section id="{id}"><h2>{esc(title)}</h2><p class="q">{esc(question)}</p>'
        f"{esc(body)}</section>"
    )


STATUSES = ("pass", "warn", "fail", "unknown", "skip", "info")
CHIP_TONES = ("violet", "blue", "green", "amber", "indigo", "outline")
_KEY = re.compile(r"[a-z0-9]+(?:[._-][a-z0-9]+)*")


def _check_key(key: Any, what: str) -> str:
    if not isinstance(key, str) or not _KEY.fullmatch(key):
        raise KitError(f"{what} must be lowercase words joined by '.', '_' or '-'")
    return key


def _count_text(value: Any, what: str) -> str:
    """Format a count with thousands separators; text passes as written."""

    if isinstance(value, int) and not isinstance(value, bool):
        return f"{value:,}"
    if isinstance(value, str):
        return value
    raise KitError(f"{what} must be an integer count or text, not {value!r}")


def metric(
    key: str,
    label: str,
    value: int | str,
    *,
    unit: str,
    of: int | None = None,
    status: str | None = None,
    source: str | None = None,
) -> Markup:
    """Render a number tile keyed ``data-metric="<key>"`` for tests to read.

    *unit* is required, so every number states what it counts. *source* names
    the field the value comes from; engineering reports show it.
    """

    _check_key(key, "metric key")
    if not isinstance(unit, str) or not unit.strip():
        raise KitError(f"metric {key} needs a unit")
    shown = _count_text(value, f"metric {key} value")
    of_html = (
        "" if of is None else f'<span class="of"> of {_count_text(of, "of")}</span>'
    )
    css = "metric" if status is None else f"metric m-{_check_status(status)}"
    origin = "" if source is None else f'<div class="src">{esc(source)}</div>'
    return Markup(
        f'<div class="{css}" data-metric="{key}"{_attr("data-value", value)}'
        f"{_attr('data-of', of)}{_attr('title', source)}>"
        f'<div class="v">{esc(shown)}{of_html}<span class="u"> {esc(unit)}</span></div>'
        f'<div class="l">{esc(label)}</div>{origin}</div>'
    )


def metrics(tiles: Sequence[Any]) -> Markup:
    """Lay out metric tiles in one row (at most four fit on one screen)."""

    return Markup(f'<div class="metrics">{join(tiles)}</div>')


def _check_status(status: Any) -> str:
    return _check_choice(status, STATUSES, "status")


def badge(status: str, text: str) -> Markup:
    """Render a status pill; its text carries the meaning, so it has no glyph."""

    _check_status(status)
    if not text:
        raise KitError("badge needs text")
    return Markup(f'<span class="badge s-{status}">{esc(text)}</span>')


def chip(text: Any, tone: str | None = None) -> Markup:
    """Render a small label; *tone* is one of ``CHIP_TONES`` or None for neutral."""

    css = (
        "chip"
        if tone is None
        else f"chip t-{_check_choice(tone, CHIP_TONES, 'chip tone')}"
    )
    return Markup(f'<span class="{css}">{esc(text)}</span>')


class _MetricScan(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.found: dict[str, dict[str, str | None]] = {}

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        key = values.get("data-metric")
        if key is None:
            return
        if key in self.found:
            raise KitError(f"data-metric {key!r} appears twice")
        self.found[key] = {
            "value": values.get("data-value"),
            "of": values.get("data-of"),
        }


def read_metrics(document: str) -> dict[str, dict[str, str | None]]:
    """Return each ``data-metric`` key in *document* with its value and total.

    Stage reports test that ``stage-summary.json`` headline values equal these.
    """

    scan = _MetricScan()
    scan.feed(document)
    scan.close()
    return scan.found


# Marks without room for text; each draws a 1 px edge that clears 3:1.
MARK_TONES = (
    "fail",
    "warn",
    "pass",
    "unknown",
    "skip",
    "neutral-strong",
    "neutral",
    "neutral-soft",
)
GLYPHS = {"fail": "✕", "warn": "!", "pass": "✓", "unknown": "?", "skip": "–"}
_DARK_LABEL_TONES = frozenset({"skip", "neutral", "neutral-soft"})
_BAR_HEIGHT = 28
# Below this share of the bar a segment has no room for its count; the legend
# still states it.
_MIN_LABEL_PERCENT = 7.0


class FootingError(KitError):
    """A funnel step's input is not its output plus its drops."""


def _check_count(value: Any, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 0:
        raise KitError(f"{what} must be a non-negative integer, not {value!r}")
    return value


def _percent(part: int, whole: int) -> str:
    return f"{100 * part / whole:.3f}".rstrip("0").rstrip(".") + "%"


def _keyed(tag: str, key: str, count: int, css: str | None = None) -> str:
    """Render a count under its ``data-metric`` key."""

    return (
        f'<{tag}{_attr("class", css)} data-metric="{key}" data-value="{count}">'
        f"{count:,}</{tag}>"
    )


@dataclass(frozen=True)
class Segment:
    """One part of a stacked bar: a keyed, labelled count drawn in a mark tone."""

    key: str
    label: str
    count: int
    tone: str = "neutral"


def _rect(tone: str, start: int, count: int, whole: int, title: str) -> str:
    return (
        f'<rect class="mk s-{tone}" x="{_percent(start, whole)}" y="0.5" '
        f'width="{_percent(count, whole)}" height="{_BAR_HEIGHT - 1}">'
        f"<title>{esc(title)}</title></rect>"
    )


def _inside_label(segment: Segment, start: int, whole: int) -> str:
    if 100 * segment.count / whole < _MIN_LABEL_PERCENT:
        return ""
    css = "ml on-neutral" if segment.tone in _DARK_LABEL_TONES else "ml"
    middle = _percent(2 * start + segment.count, 2 * whole)
    return (
        f'<text class="{css}" x="{middle}" y="{_BAR_HEIGHT // 2}" '
        f'text-anchor="middle">{segment.count:,}</text>'
    )


def _bar_svg(segments: Sequence[Segment], whole: int, label: str) -> str:
    """Draw *segments* left to right from zero on a scale of *whole*."""

    marks, start = [], 0
    for segment in segments:
        if segment.count:
            title = f"{segment.label}: {segment.count:,}"
            marks.append(_rect(segment.tone, start, segment.count, whole, title))
            marks.append(_inside_label(segment, start, whole))
        start += segment.count
    return (
        f'<svg class="chart" width="100%" height="{_BAR_HEIGHT}" role="img" '
        f'aria-label="{esc(label)}"><rect class="mk-track" x="0" y="0" width="100%" '
        f'height="{_BAR_HEIGHT}" rx="4"/>{"".join(marks)}</svg>'
    )


def _check_segments(segments: Sequence[Segment], what: str) -> None:
    for segment in segments:
        _check_key(segment.key, f"{what} key")
        _check_choice(segment.tone, MARK_TONES, f"{what} {segment.key} tone")
        _check_count(segment.count, f"{what} {segment.key} count")


def _legend(prefix: str, segments: Sequence[Segment]) -> str:
    items = "".join(
        f'<li><i class="sw cell s-{s.tone}"></i>{esc(s.label)} '
        f"{_keyed('b', f'{prefix}.{s.key}', s.count)}</li>"
        for s in segments
    )
    return f'<ul class="legend">{items}</ul>'


def stacked_bar(segments: Sequence[Segment], *, key: str, label: str) -> Markup:
    """Render a horizontal bar that starts at zero, with a labelled legend.

    Each segment's count appears in the legend under ``<key>.<segment key>``,
    and inside its segment when the segment is wide enough.
    """

    _check_key(key, "bar key")
    _check_segments(segments, "segment")
    whole = sum(segment.count for segment in segments)
    summary = ", ".join(f"{s.label} {s.count:,}" for s in segments)
    svg = _bar_svg(segments, max(whole, 1), f"{label}: {summary}")
    return Markup(f'<div class="stacked">{svg}{_legend(key, segments)}</div>')


@dataclass(frozen=True)
class Drop:
    """Items a funnel step removed, with the reason as the label."""

    key: str
    label: str
    count: int
    href: str | None = None
    tone: str = "neutral"


@dataclass(frozen=True)
class FunnelStep:
    """One funnel step: what came in, what went on, and each drop with its reason."""

    key: str
    label: str
    input: int
    output: int
    drops: Sequence[Drop] = ()
    tone: str = "neutral-strong"


def check_funnel(steps: Sequence[FunnelStep]) -> None:
    """Raise ``FootingError`` unless every step foots and each feeds the next.

    A step foots when its input equals its output plus its drops.
    """

    if not steps:
        raise FootingError("a funnel needs at least one step")
    for index, step in enumerate(steps):
        _check_step(step)
        dropped = sum(drop.count for drop in step.drops)
        if step.input != step.output + dropped:
            raise FootingError(
                f"funnel step {step.key}: {step.input} in is not "
                f"{step.output} out plus {dropped} dropped"
            )
        if index and step.input != steps[index - 1].output:
            raise FootingError(
                f"funnel step {step.key}: {step.input} in is not the "
                f"{steps[index - 1].output} that step {steps[index - 1].key} passed on"
            )


def _check_step(step: FunnelStep) -> None:
    _check_key(step.key, "funnel step key")
    _check_count(step.input, f"funnel step {step.key} input")
    _check_count(step.output, f"funnel step {step.key} output")
    _check_choice(step.tone, MARK_TONES, f"funnel step {step.key} tone")
    _check_segments(step.drops, f"funnel step {step.key} drop")


def _drop_item(prefix: str, drop: Drop) -> str:
    text = (
        esc(drop.label)
        if drop.href is None
        else f'<a href="{esc(drop.href)}">{esc(drop.label)}</a>'
    )
    return (
        f'<li><i class="sw cell s-{drop.tone}"></i>{text} '
        f"{_keyed('b', f'{prefix}.{drop.key}', drop.count)}</li>"
    )


def _funnel_row(key: str, step: FunnelStep, scale: int) -> str:
    prefix = f"{key}.{step.key}"
    kept = Segment("out", f"{step.label}: passed on", step.output, step.tone)
    parts = [kept, *(Segment(d.key, d.label, d.count, d.tone) for d in step.drops)]
    drops = "".join(_drop_item(prefix, drop) for drop in step.drops)
    return (
        f"<tr><td>{esc(step.label)}</td>"
        f"{_keyed('td', f'{prefix}.in', step.input, 'n')}"
        f"{_keyed('td', f'{prefix}.out', step.output, 'n')}"
        f'<td><ul class="drops">{drops}</ul></td>'
        f'<td class="bar">{_bar_svg(parts, scale, step.label)}</td></tr>'
    )


def funnel(steps: Sequence[FunnelStep], *, key: str, label: str) -> Markup:
    """Render a funnel as a table with one bar per step on one shared scale.

    Raises ``FootingError`` when a step does not foot, so a wiring error fails
    the render instead of shipping a wrong number.
    """

    _check_key(key, "funnel key")
    check_funnel(steps)
    scale = max(steps[0].input, 1)
    rows = "".join(_funnel_row(key, step, scale) for step in steps)
    return Markup(
        f'<table class="funnel" aria-label="{esc(label)}"><thead><tr><th>Step</th>'
        '<th class="n">In</th><th class="n">Passed on</th><th>Dropped, by reason</th>'
        f"<th>Share of the first step</th></tr></thead><tbody>{rows}</tbody></table>"
    )


@dataclass(frozen=True)
class StripCell:
    """One item in a coverage strip, linked to its row elsewhere in the report."""

    label: str
    href: str | None = None


@dataclass(frozen=True)
class StripGroup:
    """Strip squares that share a status, under their own label and count."""

    key: str
    label: str
    status: str
    cells: Sequence[StripCell]


def _strip_cell(status: str, cell: StripCell) -> str:
    tag = "span" if cell.href is None else "a"
    return (
        f'<{tag} class="cell s-{status}"{_attr("href", cell.href)} '
        f'title="{esc(cell.label)}" aria-label="{esc(cell.label)}: {status}">'
        f"{GLYPHS.get(status, '')}</{tag}>"
    )


def _strip_group(prefix: str, group: StripGroup) -> str:
    _check_key(group.key, "strip group key")
    _check_choice(group.status, MARK_TONES, f"strip group {group.key} status")
    count = len(group.cells)
    cells = "".join(_strip_cell(group.status, cell) for cell in group.cells)
    counted = _keyed("b", f"{prefix}.{group.key}", count)
    return (
        f'<div class="sgroup"><div class="sl">{counted} {esc(group.label)}</div>'
        f'<div class="strip">{cells}</div></div>'
    )


def strip(groups: Sequence[StripGroup], *, key: str) -> Markup:
    """Render one square per item, in labelled groups with their counts.

    A square carries its status glyph, so status is never shown by color alone.
    """

    _check_key(key, "strip key")
    return Markup(
        f'<div class="sgroups">{"".join(_strip_group(key, g) for g in groups)}</div>'
    )
