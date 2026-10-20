"""The kit's script: only the behaviors of design section 8.4, offline, small."""

from __future__ import annotations

import re
from pathlib import Path

KIT = Path(__file__).resolve().parents[1] / "src" / "asago_orch" / "report_kit"
JS = (KIT / "kit.js").read_text(encoding="utf-8")


def test_the_script_stays_inside_its_size_budget() -> None:
    assert len(JS.encode("utf-8")) <= 8 * 1024


def test_the_script_contacts_nothing_and_writes_no_content() -> None:
    for forbidden in (
        "fetch(",
        "XMLHttpRequest",
        "WebSocket",
        "sendBeacon",
        "http:",
        "https:",
        "innerHTML",
        "insertAdjacentHTML",
        "document.write",
        "eval(",
    ):
        assert forbidden not in JS, forbidden


def test_the_script_keeps_the_theme_choice_under_the_shared_key() -> None:
    assert JS.count("'asago-report-theme'") == 1
    assert "data-theme-set" in JS or "themeSet" in JS


def test_the_script_implements_each_listed_behavior() -> None:
    markers = {
        "anchor chain": "hashchange",
        "expand and collapse": "data-expand",
        "print expands": "beforeprint",
        "copy an identifier": "clipboard",
        "sort a table": "data-sortable",
        "filter chips and search": "data-f",
        "filters in the hash": "replaceState",
        "controls need the script": "classList.add('js')",
        "load the interactive diagram on a click": "data-dg-load",
        "save an embedded file": "data-save",
        "light a map path on hover or focus": "mouseover",
        "pin a map path on a click, unpin on Escape": "'Escape'",
    }
    missing = [name for name, marker in markers.items() if marker not in JS]

    assert missing == []


def test_the_script_is_a_single_strict_closure() -> None:
    assert JS.startswith("(function(){'use strict';")
    assert JS.rstrip().endswith("})();")
    assert re.search(r"\bvar\s+\w+\s*=\s*window\.", JS) is None
