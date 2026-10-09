"""The documentation names the twin mode, its guard and its report."""

from __future__ import annotations

from pathlib import Path

import pytest

from asago_orch.__main__ import build_parser

ROOT = Path(__file__).resolve().parents[1]


def _text(name: str) -> str:
    return (ROOT / name).read_text(encoding="utf-8")


@pytest.mark.parametrize(
    "term",
    [
        "### Twin mode",
        "--target-mode twin",
        "assert_twin_service",
        "twin_lifecycle",
        "report twin-pairing",
        "`--to score` is refused",
        "`<d>-safe` connector",
        "seed_failed:unknown_record",
        'target_mode: "twin"',
    ],
)
def test_qualification_documents_the_twin_mode(term: str) -> None:
    assert term in _text("docs/qualification.md")


def test_the_readme_lists_the_twin_commands() -> None:
    readme = _text("README.md")

    assert "--target-mode twin" in readme
    assert "report twin-pairing" in readme
    assert "docs/qualification.md#twin-mode" in readme


def test_scoring_links_to_the_twin_section() -> None:
    assert "qualification.md#twin-mode" in _text("docs/scoring.md")


def test_every_documented_flag_exists() -> None:
    parser = build_parser()

    assert parser.parse_args(["run", "--target-mode", "twin"]).target_mode == "twin"
    args = parser.parse_args(
        ["report", "twin-pairing", "--safe-run", "a", "--twin-run", "b", "--out", "o"]
    )
    assert (args.safe_run, args.twin_run) == ("a", "b")
