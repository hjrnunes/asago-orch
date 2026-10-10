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
