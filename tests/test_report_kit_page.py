"""The kit's document shell: escaping, inlined assets, offline guard, themes."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from asago_orch import report_kit as kit
from asago_orch.report_kit import KitError, Markup

KIT_INIT = Path(kit.__file__)


def _page(**overrides) -> str:
    arguments = {
        "title": "Score <run-1>",
        "audience": "developer",
        "identity": [("Run", "run-1"), ("Target", "klarna & co")],
        "sections": [kit.section("s1", "First", "What happened?", "body & more")],
    }
    arguments.update(overrides)
    return kit.page(**arguments)


def test_the_module_imports_only_the_standard_library() -> None:
    tree = ast.parse(KIT_INIT.read_text(encoding="utf-8"))
    imported = {
        alias.name.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        node.module.split(".")[0]
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module and node.level == 0
    }

    assert imported <= {
        "__future__",
        "collections",
        "dataclasses",
        "difflib",
        "functools",
        "html",
        "json",
        "os",
        "pathlib",
        "re",
        "typing",
    }


def test_text_is_escaped_and_markup_passes_through() -> None:
    assert kit.esc('<b a="1">&') == "&lt;b a=&quot;1&quot;&gt;&amp;"
    assert kit.esc(Markup("<b>x</b>")) == "<b>x</b>"
    assert kit.esc(None) == ""
    assert kit.join(["<a>", Markup("<i>b</i>")], " | ") == "&lt;a&gt; | <i>b</i>"
    assert isinstance(kit.join([]), Markup)


def test_a_page_inlines_the_kit_and_applies_the_theme_before_the_first_paint() -> None:
    document = _page()

    head = document.split("</head>")[0]
    assert head.index("<script>try{var t=localStorage") < head.index("<style>")
    assert '<meta name="color-scheme" content="light dark">' in head
    assert kit.stylesheet() in head
    assert document.rstrip().endswith(f"<script>{kit.script()}</script></body></html>")
    assert len(kit.THEME_BOOT) <= 160
    assert 'id="theme"' in document and "hidden>" in document


def test_a_page_escapes_its_header_and_names_its_audience() -> None:
    document = _page()

    assert "<title>Score &lt;run-1&gt;</title>" in document
    assert "<span>Target <b>klarna &amp; co</b></span>" in document
    assert '<body data-audience="developer">' in document
    assert "Rendered with report-kit-v1 for developers." in document


def test_a_page_shows_its_banner_in_the_header() -> None:
    document = _page(banner="Contains benchmark answers")

    header = document.split("</header>")[0]
    assert '<p class="banner" role="note">Contains benchmark answers</p>' in header


def test_rendering_twice_gives_the_same_bytes() -> None:
    assert _page() == _page()


@pytest.mark.parametrize("audience", ["engineer", "", None])
def test_a_page_rejects_an_unknown_audience(audience) -> None:
    with pytest.raises(KitError, match="audience must be one of"):
        _page(audience=audience)


@pytest.mark.parametrize(
    "fragment",
    [
        '<script src="kit.js"></script>',
        '<link rel="stylesheet" href="kit.css">',
        '<img src="https://example.invalid/x.png">',
        '<iframe src="//example.invalid/x"></iframe>',
        '<img src="http://example.invalid/x.png">',
        '<div style="background:url(https://example.invalid/x.png)"></div>',
        "<style>@import 'x.css';</style>",
    ],
)
def test_the_offline_guard_rejects_every_external_load(fragment: str) -> None:
    with pytest.raises(KitError, match="not offline-complete"):
        kit.check_offline(f"<html><body>{fragment}</body></html>")

    with pytest.raises(KitError, match="not offline-complete"):
        _page(sections=[Markup(fragment)])


def test_the_offline_guard_accepts_links_and_text_that_load_nothing() -> None:
    kit.check_offline(
        '<a href="https://example.invalid/">a link</a>'
        '<img src="data:image/png;base64,AA==">'
        "<p>@import url(https://example.invalid/) is only text</p>"
    )


@pytest.mark.parametrize(
    ("css", "message"),
    [
        (".x{color:#fff}", "must use kit color tokens, not '#fff'"),
        (".x{border-color:rgba(0,0,0,.1)}", r"not 'rgba\('"),
        (".x{background:white}", "not 'white'"),
        ("@import 'x.css';", "must not import"),
    ],
)
def test_report_css_may_use_tokens_only(css: str, message: str) -> None:
    with pytest.raises(KitError, match=message):
        _page(extra_css=css)


def test_report_css_with_tokens_is_inlined_after_the_kit() -> None:
    document = _page(extra_css=".grid{color:var(--ink);white-space:nowrap}")

    assert (
        f"{kit.stylesheet()}.grid{{color:var(--ink);white-space:nowrap}}</style>"
        in (document)
    )


def test_a_section_states_its_question_under_its_title() -> None:
    assert kit.section("risk-index", "Risks", "Which risks?", Markup("<p>x</p>")) == (
        '<section id="risk-index"><h2>Risks</h2><p class="q">Which risks?</p>'
        "<p>x</p></section>"
    )


@pytest.mark.parametrize("bad", ["", "1st", "has space", 'q"uote'])
def test_a_section_needs_an_html_id(bad: str) -> None:
    with pytest.raises(KitError, match="section id must be an HTML id"):
        kit.section(bad, "t", "q", "b")
