"""The run index: ``index.html`` and ``index.md`` at the root of a run."""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any
from urllib.parse import unquote

import asago_report_kit as kit
import pytest

import asago_orch.reporting.run_index as run_index
from asago_orch.reporting import write_run_index
from asago_orch.run.run_index import stage_counts, write_index
from asago_orch.run.status import item_tally

STAGES = ("discover", "generate", "author", "adapt", "execute", "evaluate", "score")
COMMIT = "81d31ac023945f5a71928e63ce9c96f4cfbbe17f"


def _json(path: Path, document: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")


def _text(path: Path, text: str = "x") -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def _pins() -> dict[str, Any]:
    return {
        "captured_at": "2026-10-21T17:12:57+00:00",
        "contract_locks": {
            "report-kit:authority": "db0f" * 16,
            "target-manifest:authority": None,
        },
        "repositories": {
            "producer": {
                "branch": "main",
                "commit": "d2c0" * 10,
                "dirty": False,
                "package": "asago-scenario-generator",
                "path": "/machine/only/producer",
            },
        },
        "tools": {
            "garak": {
                "checkout": "/machine/only/garak",
                "checkout_commit": "968c" * 10,
                "repository": "https://example.invalid/garak.git",
                "revision": "968c" * 10,
            },
        },
    }


def _stage(run: Path, stage: str, status: str, items: list[dict[str, Any]]) -> None:
    _json(
        run / "stages" / stage / "stage.json",
        {"id": stage, "status": status, "items": items},
    )


def _summary(output: Path, stage: str, status: str = "warn") -> None:
    _json(
        output / "report" / "stage-summary.json",
        {
            "schema_version": "stage-summary-v1",
            "stage": stage,
            "owner": "producer" if stage == "generate" else "consumer",
            "status": status,
            "report": "index.html",
            "headline": [
                {
                    "key": "scenarios.written",
                    "label": "Scenarios written",
                    "value": 43,
                    "unit": "scenarios",
                },
                {
                    "key": "scenarios.sent",
                    "label": "Sent to authoring",
                    "value": 28,
                    "of": 43,
                    "unit": "scenarios",
                },
            ],
        },
    )
    _text(output / "report" / "index.html", "<!DOCTYPE html>")


def full_run(root: Path) -> Path:
    """Write a run that ran every stage and holds every report."""

    run = root / "full"
    _json(
        run / "run.json",
        {
            "schema_version": 1,
            "run_id": "full",
            "created_at": "2026-10-21T17:12:57+00:00",
            "outcome": "succeeded",
            "reused_from": "earlier-run",
            "use_case": {"id": "klarna"},
            "target": {"id": "klarna-target", "revision": {"commit": COMMIT}},
            "tools": ["garak", "midojo"],
            "pins": _pins(),
            "stages": {stage: "succeeded" for stage in STAGES} | {"discover": "reused"},
        },
    )
    for stage in STAGES:
        _stage(run, stage, "succeeded", [])
    _stage(
        run,
        "author",
        "succeeded",
        [{"exit_code": 0}, {"exit_code": 0}, {"exit_code": 1}, {"status": "skipped"}],
    )
    _stage(
        run,
        "execute",
        "succeeded",
        [
            {"executed": True, "tool": "garak"},
            {"executed": False, "kind": "capability_gap", "tool": "midojo"},
        ],
    )
    _summary(run / "stages" / "generate" / "output", "generate")
    _summary(run / "stages" / "author" / "output", "author", status="pass")
    for name in ("score.html", "score.md", "score.json"):
        _text(run / "stages" / "score" / "output" / name)
    for name in ("summary.html", "engineering.html", "results.json"):
        _text(run / "report" / name)
    return run


def partial_run(root: Path) -> Path:
    """Write a run that stopped at author: no report, no score, no evaluate."""

    run = root / "partial"
    _json(
        run / "run.json",
        {
            "schema_version": 1,
            "run_id": "partial",
            "created_at": "2026-10-22T09:00:00+00:00",
            "outcome": "failed",
            "use_case": {"id": "airbnb"},
            "target": {"id": "airbnb", "revision": None},
            "pins": _pins(),
            "stages": {
                "discover": "succeeded",
                "generate": "succeeded",
                "author": "failed",
                "adapt": "not_attempted",
                "execute": "not_attempted",
                "score": "not_planned",
            },
        },
    )
    _stage(run, "discover", "succeeded", [])
    _stage(run, "generate", "succeeded", [])
    _stage(run, "author", "failed", [{"exit_code": 2}])
    (run / "stages" / "generate" / "output").mkdir(parents=True)
    return run


def old_run(root: Path) -> Path:
    """Write a sparse run record whose target has no git checkout and no pins."""

    run = root / "old"
    _json(
        run / "run.json",
        {
            "schema_version": 1,
            "run_id": "old",
            "created_at": "2025-01-01T00:00:00+00:00",
            "outcome": "succeeded",
            "reused_from": None,
            "target": {"id": "klarna", "revision": None},
            "use_case": {"id": "klarna"},
            "stages": {"discover": "succeeded", "generate": "succeeded"},
        },
    )
    _stage(run, "generate", "succeeded", [])
    return run


def _hrefs(document: str) -> list[str]:
    return re.findall(r'href="([^"#]+)"', document)


def _md_links(document: str) -> list[str]:
    return re.findall(r"\]\(([^)]+)\)", document)


def _write(run: Path, out: Path | None = None) -> tuple[str, str]:
    """Write the index the way ``asago-orch run`` does; return both files' text."""

    target = run if out is None else out
    pages = run / "report" if out is None else out
    result = write_index(run, target, pages_dir=pages)
    assert result.warnings == ()
    assert result.written == (target / "index.html", target / "index.md")
    return (
        (target / "index.html").read_text(encoding="utf-8"),
        (target / "index.md").read_text(encoding="utf-8"),
    )


def _row(document: str, stage: str) -> str:
    match = re.search(rf'<tr data-f-stage="{stage}">(.*?)</tr>', document)
    assert match, stage
    return match.group(1)


def _md_row(document: str, stage: str) -> str:
    (line,) = [row for row in document.splitlines() if row.startswith(f"| {stage} |")]
    return line


# --- a run with every report ---------------------------------------------------------


def test_every_link_of_a_full_run_resolves_from_the_run_directory(
    tmp_path: Path,
) -> None:
    run = full_run(tmp_path)

    html, markdown = _write(run)

    kit.check_offline(html)
    expected = {
        "report/summary.html",
        "report/engineering.html",
        "report/results.json",
        "stages/score/output/score.html",
        "stages/score/output/score.md",
        "stages/score/output/score.json",
        "stages/generate/output/report/index.html",
        "stages/generate/output/report/stage-summary.json",
        "stages/author/output/report/index.html",
        "stages/author/output/report/stage-summary.json",
    }
    for links in (_hrefs(html), _md_links(markdown)):
        assert set(links) == expected
        for href in links:
            assert not href.startswith("/")
            assert (run / unquote(href)).is_file(), href
    assert "data-missing" not in html
    assert ": missing" not in markdown


def test_the_index_names_the_run_its_target_revision_and_pins(tmp_path: Path) -> None:
    html, markdown = _write(full_run(tmp_path))

    for document in (html, markdown):
        for text in (
            "full",
            "klarna",
            "klarna-target",
            f"{COMMIT} (dirty: not recorded)",
            "2026-10-21T17:12:57+00:00",
            "succeeded",
            "earlier-run",
            "garak, midojo",
            "asago-scenario-generator",
            "d2c0" * 10,
            "968c" * 10,
            "https://example.invalid/garak.git",
            "report-kit:authority",
            "db0f" * 16,
        ):
            assert text in document, text
        # The machine's checkout paths stay out.
        assert "/machine/only" not in document
    assert "- **Reused from:** earlier-run" in markdown
    assert "- **Target revision:** " + COMMIT in markdown


def test_each_stage_shows_its_status_counts_and_stage_summary(tmp_path: Path) -> None:
    html, markdown = _write(full_run(tmp_path))

    author = _row(html, "author")
    assert "4 items: 2 succeeded, 1 failed, 1 skipped" in author
    assert kit.badge("pass", "pass") in author
    assert "Sent to authoring: 28 of 43 scenarios" in author
    execute = _md_row(markdown, "execute")
    assert "2 items: 1 succeeded, 0 failed, 1 capability gaps" in execute
    assert "| discover | reused | no items recorded | none | none |" in markdown
    generate = _md_row(markdown, "generate")
    assert "warn; Scenarios written: 43 scenarios" in generate
    assert [
        re.search(r'data-f-stage="([a-z]+)"', row).group(1)
        for row in re.findall(r"<tr data-f-stage=[^>]*>", html)
    ] == list(STAGES)


def test_the_index_is_deterministic(tmp_path: Path) -> None:
    run = full_run(tmp_path)

    first = _write(run)
    second = _write(run)

    assert first == second


# --- a run with stages not run and reports missing ------------------------------------


def test_a_missing_report_is_named_as_missing_and_never_linked(tmp_path: Path) -> None:
    run = partial_run(tmp_path)

    html, markdown = _write(run)

    assert _hrefs(html) == []
    assert _md_links(markdown) == []
    for path in (
        "report/summary.html",
        "report/engineering.html",
        "report/results.json",
        "stages/score/output/score.html",
        "stages/generate/output/report/index.html",
        "stages/author/output/report/stage-summary.json",
    ):
        assert f'data-missing="{path}"' in html, path
        assert f": missing ({path.replace('_', chr(92) + '_')})" in markdown, path
    assert "- Summary: missing (report/summary.html)" in markdown


def test_a_stage_that_did_not_run_reads_not_run(tmp_path: Path) -> None:
    html, markdown = _write(partial_run(tmp_path))

    assert kit.badge("skip", "not run (not_attempted)") in _row(html, "adapt")
    assert kit.badge("skip", "not run (not_planned)") in _row(html, "score")
    # The record names no evaluate stage at all.
    assert kit.badge("skip", "not run") in _row(html, "evaluate")
    assert kit.badge("fail", "failed") in _row(html, "author")
    assert "1 item: 0 succeeded, 1 failed" in _row(html, "author")
    assert "no stage record" in _row(html, "adapt")
    assert _md_row(markdown, "evaluate").startswith(
        "| evaluate | not run | no stage record |"
    )
    assert "- **Target revision:** no git checkout" in markdown
    assert "- **Outcome:** failed" in markdown
    assert "Reused from" not in markdown


def test_a_report_that_appears_later_is_linked_when_the_index_is_rewritten(
    tmp_path: Path,
) -> None:
    run = partial_run(tmp_path)
    _text(run / "report" / "summary.html")

    html, _ = _write(run)

    assert _hrefs(html) == ["report/summary.html"]


# --- a sparse record ---------------------------------------------------------------


def test_a_sparse_record_names_its_use_case(tmp_path: Path) -> None:
    html, markdown = _write(old_run(tmp_path))

    use_case = "klarna"
    assert use_case in html
    assert f"- **Use case:** {use_case}" in markdown
    assert "- **Target revision:** no git checkout" in markdown
    assert "- **Pins captured at:** not recorded" in markdown
    assert "Reused from" not in markdown
    assert "No repository pins are recorded." in markdown
    assert "No tool pins are recorded." in html
    assert "No contract locks are recorded." in html
    assert "| generate | succeeded | no items recorded |" in markdown
    assert kit.badge("skip", "not run") in _row(html, "author")


def test_both_files_name_a_declared_target_and_its_unobserved_state(
    tmp_path: Path,
) -> None:
    run = old_run(tmp_path)
    record = json.loads((run / "run.json").read_text(encoding="utf-8"))
    record["use_case"] = {"id": "declared-case"}
    record["target"] = {
        "id": "declared-target",
        "kind": "declared",
        "runtime_context": "declared",
        "revision": None,
    }
    record["tools"] = ["garak"]
    _json(run / "run.json", record)

    html, markdown = _write(run)

    header = re.search(r'<p class="meta">(.*?)</p>', html).group(1)
    assert "Target state <b>declared, not observed</b>" in header
    assert "Target <b>declared-target (declared)</b>" in header
    # The Markdown file says everything the page's header does, once.
    assert "- **Target:** declared-target (declared)" in markdown
    assert "- **Target state:** declared, not observed" in markdown
    assert "<dt>Target state</dt><dd>declared, not observed</dd>" in html
    for label, value in re.findall(r"<span>([^<]+) <b>([^<]+)</b></span>", header):
        assert value in markdown, label
    facts = [line for line in markdown.splitlines() if line.startswith("- **")]
    labels = [line.split(":**")[0] for line in facts]
    assert len(labels) == len(set(labels)), labels
    assert labels.index("- **Target state") == labels.index("- **Target revision") + 1


def test_a_live_target_has_no_target_state(tmp_path: Path) -> None:
    html, markdown = _write(full_run(tmp_path))

    assert "Target state" not in html
    assert "Target state" not in markdown


def test_a_run_without_a_record_still_gets_an_index(tmp_path: Path) -> None:
    run = tmp_path / "bare"
    _text(run / "stages" / "score" / "output" / "score.md")

    html, markdown = _write(run)

    assert "No run record (run.json)" in markdown
    assert kit.badge("unknown", "not recorded") in _row(html, "generate")
    assert _md_links(markdown) == ["stages/score/output/score.md"]


def test_an_unreadable_run_record_is_a_warning(tmp_path: Path) -> None:
    run = tmp_path / "broken"
    _text(run / "run.json", "{not json")

    result = write_index(run, run, pages_dir=run / "report")

    assert [w.split(":")[0] for w in result.warnings] == ["run.json not read"]
    assert (run / "index.html").is_file()


# --- writing elsewhere ----------------------------------------------------------------


def test_links_are_relative_to_where_the_index_lands(tmp_path: Path) -> None:
    run = full_run(tmp_path / "runs")
    out = tmp_path / "elsewhere" / "out"
    for name in ("summary.html", "engineering.html", "results.json"):
        _text(out / name)

    html, markdown = _write(run, out)

    links = _hrefs(html)
    assert set(links) == set(_md_links(markdown))
    assert "summary.html" in links
    assert "../../runs/full/stages/score/output/score.html" in links
    for href in links:
        assert (out / unquote(href)).is_file(), href
    # The shown path is the file's place in the run.
    assert "stages/score/output/score.html</span>" in html


def test_a_link_to_a_path_with_spaces_is_quoted(tmp_path: Path) -> None:
    run = full_run(tmp_path / "a run")
    out = tmp_path / "out dir"
    out.mkdir()

    html, markdown = _write(run, out)

    assert "../a%20run/full/stages/score/output/score.html" in _md_links(markdown)
    for href in _hrefs(html):
        assert (out / unquote(href)).exists(), href


def test_a_file_that_fails_to_render_is_a_warning_and_the_other_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(index: object) -> str:
        raise RuntimeError("no page")

    monkeypatch.setattr(run_index, "render_index_html", broken)
    run = full_run(tmp_path)

    result = write_run_index(run, run, pages_dir=run / "report")

    assert result.warnings == ("index.html not written: RuntimeError: no page",)
    assert result.written == (run / "index.md",)


def test_markdown_escapes_what_it_would_read(tmp_path: Path) -> None:
    run = old_run(tmp_path)
    record = json.loads((run / "run.json").read_text(encoding="utf-8"))
    record["outcome"] = "a|b *c*"
    _json(run / "run.json", record)

    _, markdown = _write(run)

    assert r"- **Outcome:** a\|b \*c\*" in markdown


# --- orch's counts --------------------------------------------------------------------


def test_stage_counts_tally_each_recorded_stage(tmp_path: Path) -> None:
    run = full_run(tmp_path)
    _text(run / "stages" / "adapt" / "stage.json", "{broken")

    counts = stage_counts(run)

    assert "adapt" not in counts
    assert counts["author"] == {
        "items": 4,
        "executed": 2,
        "capability_gap": 0,
        "failed": 1,
        "skipped": 1,
    }
    assert counts["execute"]["capability_gap"] == 1
    assert counts["discover"]["items"] == 0
    assert stage_counts(tmp_path / "nowhere") == {}


def test_item_tally_adds_up_to_the_items() -> None:
    items = [
        {"executed": True},
        {"executed": False},
        {"kind": "capability_gap"},
        {"status": "skipped"},
        {"exit_code": 0},
    ]

    tally = item_tally(items)

    assert tally == {
        "items": 5,
        "executed": 2,
        "capability_gap": 1,
        "failed": 1,
        "skipped": 1,
    }
    assert item_tally([]) == {
        "items": 0,
        "executed": 0,
        "capability_gap": 0,
        "failed": 0,
        "skipped": 0,
    }
