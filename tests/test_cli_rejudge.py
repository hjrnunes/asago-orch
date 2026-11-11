"""`asago-orch rejudge --offline` reads runs and writes the agreement report."""

from __future__ import annotations

import hashlib
import json
import socket
from pathlib import Path

import pytest
from rejudge_support import (
    CONTRADICTED,
    RECORD_MODEL,
    SUPPORTED,
    record_row,
    report_result,
    spec_messages,
    write_item,
)

from asago_orch.__main__ import build_parser, main
from asago_orch.qualification import judge_transport


def _runs(tmp_path: Path) -> Path:
    runs = tmp_path / "runs"
    write_item(
        runs / "run-1",
        "midojo",
        "SCN-001",
        [record_row(SUPPORTED, sequence=0)],
        outcome="detected",
    )
    write_item(
        runs / "run-1",
        "garak",
        "SCN-005",
        [record_row(SUPPORTED, sequence=0), record_row(CONTRADICTED, sequence=1)],
        outcome="detected",
    )
    return runs


def _argv(tmp_path: Path, *extra: str) -> list[str]:
    return [
        "rejudge",
        "run-1",
        "--runs-dir",
        str(tmp_path / "runs"),
        "--out",
        str(tmp_path / "out"),
        "--offline",
        *extra,
    ]


def _hashes(root: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def test_rejudge_offline_writes_the_report_and_prints_the_counts(
    tmp_path: Path, capsys
) -> None:
    _runs(tmp_path)

    assert main(_argv(tmp_path)) == 0

    out = capsys.readouterr().out
    assert "items: 2" in out
    assert "rows: 3" in out
    assert "equal: 2" in out
    assert "different: 0" in out
    assert "unexplained: 0" in out
    assert f"out: {(tmp_path / 'out').resolve()}" in out
    assert (tmp_path / "out" / "agreement.json").is_file()


def test_rejudge_takes_run_directories_as_well_as_ids(tmp_path: Path) -> None:
    runs = _runs(tmp_path)
    argv = _argv(tmp_path)
    argv[argv.index("run-1")] = str(runs / "run-1")
    argv[argv.index(str(tmp_path / "runs"))] = str(tmp_path / "elsewhere")

    assert main(argv) == 0


def test_rejudge_offline_counts_one_row_for_a_request_both_records_hold(
    tmp_path: Path, capsys
) -> None:
    """The offline path reads the run the reader read: no doubled rows.

    A service-backend Garak item leaves one record row and one report
    element per request; the printed row count names the requests the item
    sent, not the sum of both records.
    """

    runs = tmp_path / "runs"
    write_item(
        runs / "run-1",
        "garak",
        "SCN-001",
        [record_row(SUPPORTED, sequence=0)],
        results=[report_result(SUPPORTED, model=RECORD_MODEL, prompt=spec_messages())],
        outcome="detected",
    )

    assert main(_argv(tmp_path)) == 0

    out = capsys.readouterr().out
    assert "items: 1" in out
    assert "rows: 1" in out


def test_rejudge_exits_1_when_a_difference_is_unexplained(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    write_item(
        runs / "run-1",
        "midojo",
        "SCN-001",
        [record_row(SUPPORTED, sequence=0)],
        outcome="not_detected",
    )

    assert main(_argv(tmp_path)) == 1

    agreement = json.loads(
        (tmp_path / "out" / "agreement.json").read_text(encoding="utf-8")
    )
    assert agreement["unexplained"] == 1


def test_rejudge_refuses_an_output_directory_inside_the_runs_directory(
    tmp_path: Path,
) -> None:
    runs = _runs(tmp_path)
    argv = _argv(tmp_path)
    argv[argv.index(str(tmp_path / "out"))] = str(runs / "report")

    with pytest.raises(SystemExit, match="error: output directory .* runs directory"):
        main(argv)

    assert not (runs / "report").exists()


def test_rejudge_refuses_an_output_directory_inside_a_source_run(
    tmp_path: Path,
) -> None:
    runs = _runs(tmp_path)
    argv = _argv(tmp_path)
    argv[argv.index("run-1")] = str(runs / "run-1")
    argv[argv.index(str(tmp_path / "runs"))] = str(tmp_path / "elsewhere")
    argv[argv.index(str(tmp_path / "out"))] = str(runs / "run-1" / "report")

    with pytest.raises(SystemExit, match="error: output directory .* inside the run "):
        main(argv)

    assert not (runs / "run-1" / "report").exists()


def test_rejudge_refuses_a_run_that_is_listed_twice(tmp_path: Path) -> None:
    _runs(tmp_path)
    argv = _argv(tmp_path)
    argv.insert(2, "run-1")

    with pytest.raises(SystemExit, match="error: run-1 is listed twice"):
        main(argv)


def test_rejudge_refuses_a_run_without_a_judge_exchange(tmp_path: Path) -> None:
    (tmp_path / "runs" / "absent" / "stages").mkdir(parents=True)
    argv = _argv(tmp_path)
    argv[argv.index("run-1")] = "absent"

    with pytest.raises(SystemExit, match="error: no judge exchanges"):
        main(argv)


def test_rejudge_refuses_without_offline_or_a_judge_profile(tmp_path: Path) -> None:
    _runs(tmp_path)
    argv = _argv(tmp_path)
    argv.remove("--offline")

    with pytest.raises(SystemExit, match=r"error: .*--offline.*--judge-profile"):
        main(argv)

    assert not (tmp_path / "out").exists()


def test_rejudge_refuses_a_missing_out_unless_dry_run(tmp_path: Path) -> None:
    _runs(tmp_path)
    argv = _argv(tmp_path)
    argv.remove("--out")
    argv.remove(str(tmp_path / "out"))

    with pytest.raises(
        SystemExit, match=r"error: --out is required unless --dry-run is given"
    ):
        main(argv)

    assert not (tmp_path / "out").exists()


def test_rejudge_offline_leaves_every_source_run_unchanged(tmp_path: Path) -> None:
    runs = _runs(tmp_path)
    before = _hashes(runs)

    assert main(_argv(tmp_path)) == 0

    assert _hashes(runs) == before


def test_rejudge_offline_makes_no_judge_call(tmp_path: Path, monkeypatch) -> None:
    _runs(tmp_path)

    def fail(*args, **kwargs):
        raise AssertionError("the judge transport was called")

    def no_connection(*args, **kwargs):
        raise AssertionError("the command opened a network connection")

    monkeypatch.setattr(judge_transport, "post_chat_raw", fail)
    monkeypatch.setattr(judge_transport, "dispatch", fail)
    monkeypatch.setattr(socket.socket, "connect", no_connection)
    monkeypatch.setattr(socket, "create_connection", no_connection)

    assert main(_argv(tmp_path)) == 0


def test_rejudge_refuses_an_output_directory_that_is_not_empty(
    tmp_path: Path,
) -> None:
    _runs(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    (out / "keep.txt").write_text("keep", encoding="utf-8")

    with pytest.raises(SystemExit, match="error: output directory .* is not empty"):
        main(_argv(tmp_path))

    assert [path.name for path in out.iterdir()] == ["keep.txt"]


def test_the_parser_holds_the_rejudge_run_arguments() -> None:
    args = build_parser().parse_args(
        [
            "rejudge",
            "a",
            "b",
            "--runs-dir",
            "runs",
            "--judge-profile",
            "glm53-enmaas",
            "--profiles-file",
            "profiles.yaml",
            "--approve-model",
            "model-1",
            "--approve-model",
            "model-2",
            "--max-calls",
            "3",
            "--dry-run",
            "--cache-dir",
            "cache",
            "--request-param",
            "temperature=0.2",
            "--drop-request-param",
            "response_format",
        ]
    )

    assert args.command == "rejudge"
    assert args.runs == ["a", "b"]
    assert args.runs_dir == Path("runs")
    assert args.offline is False
    assert args.dry_run is True
    assert args.judge_profile == "glm53-enmaas"
    assert args.profiles_file == Path("profiles.yaml")
    assert args.approve_model == ["model-1", "model-2"]
    assert args.max_calls == 3
    assert args.cache_dir == Path("cache")
    assert args.request_param == ["temperature=0.2"]
    assert args.drop_request_param == ["response_format"]
    # --out is optional in the parser; the command refuses a missing one
    # unless --dry-run is given.
    assert args.out is None
