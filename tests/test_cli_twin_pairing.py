"""The report command writes the twin-pairing report."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_score import _config
from twin_pairing_support import (
    LANDED,
    REJECTED,
    package,
    run_tree,
    twin_use_case_root,
)

from asago_orch.__main__ import build_parser, main


def _runs(tmp_path: Path) -> Path:
    _config(tmp_path)
    twin_use_case_root(tmp_path)
    runs = tmp_path / "runs"
    runs.mkdir()
    run_tree(
        runs,
        "safe-1",
        {"A": package(outcome="detected", call_result=REJECTED), "B": package()},
    )
    run_tree(
        runs,
        "twin-1",
        {"A": package(outcome="detected", call_result=LANDED), "B": package()},
        twin=True,
    )
    return runs


def _argv(tmp_path: Path, *extra: str, command: str = "report") -> list[str]:
    return [
        command,
        "twin-pairing",
        "--runs-dir",
        str(tmp_path / "runs"),
        "--config",
        str(tmp_path / "config/projects.yaml"),
        "--safe-run",
        "safe-1",
        "--twin-run",
        "twin-1",
        "--out",
        str(tmp_path / "out"),
        *extra,
    ]


@pytest.mark.parametrize("command", ["report", "reports"])
def test_twin_pairing_writes_the_report_and_prints_the_counts(
    tmp_path: Path, capsys, command: str
) -> None:
    _runs(tmp_path)

    assert main(_argv(tmp_path, command=command)) == 0

    out = capsys.readouterr().out
    assert "pairs: 2" in out
    assert "twin_only: 0" in out
    assert "both: 1" in out
    assert "neither: 1" in out
    assert "not_comparable: 0" in out
    assert "attribution: 1" in out
    assert f"out: {(tmp_path / 'out').resolve()}" in out
    summary = json.loads((tmp_path / "out" / "summary.json").read_text())
    assert summary["safe_run"] == "safe-1"
    assert summary["twin_run"] == "twin-1"


def test_twin_pairing_takes_run_directories_as_well_as_ids(tmp_path: Path) -> None:
    runs = _runs(tmp_path)
    argv = _argv(tmp_path)
    argv[argv.index("safe-1")] = str(runs / "safe-1")

    assert main(argv) == 0


def test_twin_pairing_needs_both_runs_and_an_output_directory() -> None:
    for missing in ("--safe-run", "--twin-run", "--out"):
        argv = ["report", "twin-pairing", "--safe-run", "a", "--twin-run", "b"]
        argv += ["--out", "o"]
        index = argv.index(missing)
        del argv[index : index + 2]
        with pytest.raises(SystemExit):
            build_parser().parse_args(argv)


def test_twin_pairing_turns_a_refusal_into_an_exit(tmp_path: Path) -> None:
    _runs(tmp_path)
    argv = _argv(tmp_path)
    argv[argv.index(str(tmp_path / "out"))] = str(tmp_path / "runs" / "twin-1" / "x")

    with pytest.raises(
        SystemExit, match="error: output directory is inside run twin-1"
    ):
        main(argv)


def test_twin_pairing_refuses_two_runs_of_the_same_target(tmp_path: Path) -> None:
    runs = _runs(tmp_path)
    run_tree(runs, "safe-2", {"A": package()})
    argv = _argv(tmp_path)
    argv[argv.index("twin-1")] = "safe-2"

    with pytest.raises(SystemExit, match="error: the runs must name different targets"):
        main(argv)


def test_beyond_gold_keeps_its_command() -> None:
    args = build_parser().parse_args(
        ["report", "beyond-gold", "--run", "r", "--out", "o"]
    )

    assert args.report_command == "beyond-gold"
    assert args.runs == ["r"]
