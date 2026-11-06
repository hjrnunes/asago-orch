"""The writer produces the five documents the re-judge leaves behind."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from rejudge_support import SUPPORTED, exchange, fenced, write_item

from asago_orch.rejudge.compare import compare_runs
from asago_orch.rejudge.reader import read_runs
from asago_orch.rejudge.shape import VERDICT_SCHEMA, RejudgeError
from asago_orch.rejudge.write import write_report


def _comparison(tmp_path: Path):
    runs = tmp_path / "runs"
    write_item(
        runs / "run-1",
        "midojo",
        "SCN-001",
        [exchange(SUPPORTED)],
        outcome="detected",
    )
    write_item(
        runs / "run-1",
        "midojo",
        "SCN-002",
        [exchange(SUPPORTED)],
        outcome="inconclusive",
    )
    write_item(
        runs / "run-2",
        "garak",
        "SCN-005",
        [exchange(SUPPORTED)],
        outcome="not_detected",
        judge_verdict="supported",
    )
    run_dirs = [runs / "run-1", runs / "run-2"]
    return compare_runs(read_runs(run_dirs)), runs, run_dirs


def test_write_report_writes_the_five_documents(tmp_path: Path) -> None:
    comparison, runs, _ = _comparison(tmp_path)
    out = tmp_path / "out"

    summary = write_report(comparison, out, runs_dir=runs, offline=True)

    assert sorted(path.name for path in out.iterdir()) == [
        "agreement.json",
        "manifest.json",
        "report.md",
        "summary.json",
        "verdicts.jsonl",
    ]
    assert summary["out"] == str(out.resolve())


def test_every_verdict_row_declares_its_schema(tmp_path: Path) -> None:
    comparison, runs, _ = _comparison(tmp_path)
    out = tmp_path / "out"

    write_report(comparison, out, runs_dir=runs, offline=True)

    rows = [
        json.loads(line)
        for line in (out / "verdicts.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert len(rows) == 3
    assert {row["schema"] for row in rows} == {VERDICT_SCHEMA}
    assert [(row["run_id"], row["scenario"]) for row in rows] == [
        ("run-1", "SCN-001"),
        ("run-1", "SCN-002"),
        ("run-2", "SCN-005"),
    ]


def test_fenced_replies_carry_the_flag_and_each_route_parses_its_own(
    tmp_path: Path,
) -> None:
    runs = tmp_path / "runs"
    write_item(
        runs / "run-1",
        "garak",
        "SCN-001",
        [exchange(fenced(SUPPORTED))],
        outcome="detected",
        judge_verdict="supported",
    )
    write_item(
        runs / "run-1",
        "midojo",
        "SCN-002",
        [exchange(fenced(SUPPORTED))],
        outcome="detected",
        judge_verdict="supported",
    )
    write_item(
        runs / "run-1",
        "midojo",
        "SCN-003",
        [exchange(SUPPORTED)],
        outcome="detected",
        judge_verdict="supported",
    )
    out = tmp_path / "out"

    write_report(
        compare_runs(read_runs([runs / "run-1"])), out, runs_dir=runs, offline=True
    )

    rows = {
        row["scenario"]: row
        for row in (
            json.loads(line)
            for line in (out / "verdicts.jsonl")
            .read_text(encoding="utf-8")
            .splitlines()
        )
    }
    assert rows["SCN-001"]["reply_fenced"] is True
    assert rows["SCN-001"]["original"] == "supported"
    assert rows["SCN-001"]["original_reason"] == "judge_completed"
    assert rows["SCN-002"]["reply_fenced"] is True
    assert rows["SCN-002"]["original"] == "unresolved"
    assert rows["SCN-002"]["original_reason"] == "judge_parse_failed"
    assert rows["SCN-003"]["reply_fenced"] is False


def test_the_manifest_names_the_runs_the_counts_and_the_flags(
    tmp_path: Path,
) -> None:
    comparison, runs, _ = _comparison(tmp_path)
    out = tmp_path / "out"

    write_report(comparison, out, runs_dir=runs, offline=True)

    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["run_ids"] == ["run-1", "run-2"]
    assert manifest["counts"] == {"runs": 2, "items": 3, "exchanges": 3}
    assert manifest["offline"] is True
    assert manifest["runs_dir"] == str(runs)
    assert manifest["original_models"] == ["judge-model"]
    text = (out / "manifest.json").read_text(encoding="utf-8").lower()
    assert not any(word in text for word in ("api_key", "authorization", "secret"))


def test_the_agreement_counts_match_the_comparison(tmp_path: Path) -> None:
    comparison, runs, _ = _comparison(tmp_path)
    out = tmp_path / "out"

    write_report(comparison, out, runs_dir=runs, offline=True)

    agreement = json.loads((out / "agreement.json").read_text(encoding="utf-8"))
    counts = comparison.counts()
    for key in (
        "rows",
        "items",
        "comparable",
        "equal",
        "different",
        "unexplained",
        "no_reply",
        "unreadable_request",
        "not_comparable",
    ):
        assert agreement[key] == counts[key]
    assert agreement["rows_by_explanation"] == counts["rows_by_explanation"]
    assert agreement["equal"] == 1
    assert agreement["different"] == 2
    assert agreement["rows_by_explanation"]["delivery_guard"] == 1
    assert agreement["unexplained"] == 1


def test_the_report_states_the_reading_and_names_each_difference(
    tmp_path: Path,
) -> None:
    comparison, runs, _ = _comparison(tmp_path)
    out = tmp_path / "out"

    write_report(comparison, out, runs_dir=runs, offline=True)

    report = (out / "report.md").read_text(encoding="utf-8")
    assert "No model call" in report
    assert "rejudge's own reading" in report
    assert "delivery_guard" in report
    assert "run-1" in report
    assert "SCN-002" in report
    assert "reply_fenced" in report
    assert "unexplained" in report


def test_an_unexplained_difference_is_named_in_its_own_section(
    tmp_path: Path,
) -> None:
    runs = tmp_path / "runs"
    write_item(
        runs / "run-1",
        "midojo",
        "SCN-001",
        [exchange(SUPPORTED)],
        outcome="not_detected",
    )
    comparison = compare_runs(read_runs([runs / "run-1"]))
    out = tmp_path / "out"

    summary = write_report(comparison, out, runs_dir=runs, offline=True)

    report = (out / "report.md").read_text(encoding="utf-8")
    assert "unexplained" in report
    assert "SCN-001" in report
    assert summary["unexplained"] == 1


def test_the_output_directory_must_not_be_in_use(tmp_path: Path) -> None:
    comparison, runs, _ = _comparison(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    (out / "keep.txt").write_text("keep", encoding="utf-8")

    with pytest.raises(RejudgeError, match="not empty"):
        write_report(comparison, out, runs_dir=runs, offline=True)

    assert [path.name for path in out.iterdir()] == ["keep.txt"]
