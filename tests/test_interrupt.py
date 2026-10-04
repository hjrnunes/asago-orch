"""Tests for interrupted stages and abandoned stage records."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from asago_orch.config import load_config
from asago_orch.pins import capture_pins, sha256_file
from asago_orch.run import RunRecord, RunRunner
from asago_orch.run.interrupt import StageInterrupted, interrupt_signals
from asago_orch.run.runner import is_reusable_stage

SLEEPER = (
    "import os, sys, time; from pathlib import Path; "
    "Path(sys.argv[1]).write_text(str(os.getpid())); time.sleep(120)"
)


def _sleeper_config(tmp_path: Path) -> tuple[Path, Path]:
    root = tmp_path / "repo"
    root.mkdir()
    pid_file = tmp_path / "child.pid"
    document = {
        "version": 1,
        "python_floor": ">=3.11",
        "gold_dir": "data/gold",
        "repositories": {
            key: {"package": key, "path": str(root), "interpreter": sys.executable}
            for key in ("producer", "consumer", "target", "orch")
        },
        "stages": [
            {
                "id": "generate",
                "owner": "producer",
                "mode": "subprocess",
                "argv": [sys.executable, "-c", SLEEPER, str(pid_file)],
            },
            {
                "id": "author",
                "owner": "consumer",
                "mode": "subprocess",
                "reads": ["generate"],
                "argv": [sys.executable, "-c", "pass"],
            },
        ],
    }
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path, pid_file


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_for(predicate, timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return predicate()


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_signal_terminates_the_stage_child_and_records_interruption(
    tmp_path: Path, signum: int
) -> None:
    config_path, pid_file = _sleeper_config(tmp_path)
    runs = tmp_path / "runs"
    orch = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "asago_orch",
            "run",
            "--config",
            str(config_path),
            "--runs-dir",
            str(runs),
            "--run-id",
            "interrupted",
        ],
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    try:
        assert _wait_for(lambda: pid_file.is_file() and pid_file.read_text())
        child = int(pid_file.read_text())
        orch.send_signal(signum)
        output, _ = orch.communicate(timeout=30)
    finally:
        if orch.poll() is None:
            orch.kill()
    assert orch.returncode == 128 + signum, output
    assert _wait_for(lambda: not _alive(child), timeout=5)

    stage = json.loads(
        (runs / "interrupted" / "stages" / "generate" / "stage.json").read_text()
    )
    name = signal.Signals(signum).name
    assert stage["status"] == "interrupted"
    assert stage["failure"]["kind"] == "interrupted"
    assert stage["failure"]["signal"] == name
    assert stage["failure_signature"] == {"kind": "interrupted", "signal": name}
    assert stage["ended_at"] is not None
    run = json.loads((runs / "interrupted" / "run.json").read_text())
    assert run["outcome"] == "interrupted"
    assert run["stages"] == {"generate": "interrupted", "author": "not_attempted"}


def _ledger(config, tmp_path: Path, run_id: str) -> RunRecord:
    return RunRecord.create(
        tmp_path / "runs",
        pins=capture_pins(config),
        config_digest=sha256_file(config.source),
        stage_ids=[stage.id for stage in config.stages],
        run_id=run_id,
    )


def _interrupting_stage(stage, ledger) -> None:
    raise StageInterrupted(signal.SIGTERM)


def _in_process_config(tmp_path: Path):
    config_path, _ = _sleeper_config(tmp_path)
    document = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    document["stages"][0] = {
        "id": "generate",
        "owner": "orch",
        "mode": "in_process",
    }
    config_path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_config(config_path)


def test_interrupted_stage_is_recorded_and_the_run_reraises(tmp_path: Path) -> None:
    config = _in_process_config(tmp_path)
    ledger = _ledger(config, tmp_path, "first")
    runner = RunRunner(config, ledger, in_process={"generate": _interrupting_stage})

    with pytest.raises(StageInterrupted):
        runner.execute()

    record = ledger.stage("generate")
    assert record.status == "interrupted"
    assert record.failure_signature == {"kind": "interrupted", "signal": "SIGTERM"}
    assert ledger.outcome == "interrupted"
    assert ledger.stage("author").status == "not_attempted"


def test_interrupted_attempts_do_not_feed_the_loop_guard(tmp_path: Path) -> None:
    config = _in_process_config(tmp_path)
    for run_id in ("first", "second"):
        ledger = _ledger(config, tmp_path, run_id)
        with pytest.raises(StageInterrupted):
            RunRunner(
                config, ledger, in_process={"generate": _interrupting_stage}
            ).execute()

    third = _ledger(config, tmp_path, "third")
    with pytest.raises(StageInterrupted):
        RunRunner(config, third, in_process={"generate": _interrupting_stage}).execute()
    assert third.stage("generate").status == "interrupted"


def test_interrupted_stage_is_not_reusable() -> None:
    assert not is_reusable_stage(
        {
            "status": "interrupted",
            "failure": {"kind": "interrupted"},
            "items": [{"id": "A", "exit_code": 0}],
        }
    )


def test_interrupt_signals_raise_once_and_restore_handlers() -> None:
    previous = signal.getsignal(signal.SIGTERM)
    with pytest.raises(StageInterrupted) as caught:
        with interrupt_signals():
            os.kill(os.getpid(), signal.SIGTERM)
            time.sleep(1)
    assert caught.value.signal_name == "SIGTERM"
    assert caught.value.exit_code == 128 + signal.SIGTERM
    assert signal.getsignal(signal.SIGTERM) is previous


def test_second_signal_during_cleanup_is_ignored() -> None:
    cleaned = False
    with pytest.raises(StageInterrupted):
        with interrupt_signals():
            try:
                os.kill(os.getpid(), signal.SIGTERM)
                time.sleep(1)
            finally:
                os.kill(os.getpid(), signal.SIGINT)
                time.sleep(0.1)
                cleaned = True
    assert cleaned


def _stage_file(runs: Path, run_id: str, stage_id: str, **fields) -> Path:
    path = runs / run_id / "stages" / stage_id / "stage.json"
    path.parent.mkdir(parents=True)
    path.write_text(json.dumps({"id": stage_id, **fields}), encoding="utf-8")
    return path


def test_abandoned_report_flags_running_records_without_a_live_process(
    tmp_path: Path,
) -> None:
    from asago_orch.run.abandoned import find_abandoned_stages

    runs = tmp_path / "runs"
    _stage_file(runs, "run-dead", "generate", status="running")
    _stage_file(runs, "run-pid", "author", status="running", runner_pid=4242)
    _stage_file(runs, "run-orch", "author", status="running")
    _stage_file(runs, "run-orphan", "execute", status="running", runner_pid=7)
    _stage_file(runs, "run-done", "generate", status="failed")
    _stage_file(runs, "legacy", "generate", status="running")
    processes = [
        (4242, "/venv/bin/python -m asago_orch run --target klarna"),
        (6161, "/venv/bin/asago-orch run --run-id run-orch --target klarna"),
        (5151, "/venv/bin/python launcher --run-dir /x/runs/run-orphan/stages/e"),
        (5252, "/venv/bin/python launcher --run-dir /x/runs/run-orphaned/stages/e"),
    ]

    abandoned = find_abandoned_stages(runs, processes=processes)

    assert [(item.run_id, item.stage_id, item.orphan_pids) for item in abandoned] == [
        ("run-dead", "generate", ()),
        ("run-orphan", "execute", (5151,)),
    ]
    assert abandoned[0].path == runs / "run-dead" / "stages" / "generate" / (
        "stage.json"
    )


def test_abandoned_report_ignores_a_reused_pid_running_another_command(
    tmp_path: Path,
) -> None:
    from asago_orch.run.abandoned import find_abandoned_stages

    runs = tmp_path / "runs"
    _stage_file(runs, "run-a", "generate", status="running", runner_pid=4242)

    abandoned = find_abandoned_stages(runs, processes=[(4242, "/usr/bin/vim notes")])

    assert [(item.run_id, item.stage_id) for item in abandoned] == [
        ("run-a", "generate")
    ]


def test_running_stage_record_names_the_runner_pid(tmp_path: Path) -> None:
    config = _in_process_config(tmp_path)
    ledger = _ledger(config, tmp_path, "pid")
    seen: list[dict] = []

    def observe(stage, run) -> None:
        path = run.stage_dir(stage.id) / "stage.json"
        seen.append(json.loads(path.read_text(encoding="utf-8")))

    RunRunner(config, ledger, in_process={"generate": observe}).execute(
        to_stage="generate"
    )

    assert seen[0]["status"] == "running"
    assert seen[0]["runner_pid"] == os.getpid()
    final = json.loads(
        (ledger.stage_dir("generate") / "stage.json").read_text(encoding="utf-8")
    )
    assert "runner_pid" not in final


def test_doctor_reports_abandoned_records_without_changing_them(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    from asago_orch import __main__ as cli
    from asago_orch.run import abandoned

    config_path, _ = _sleeper_config(tmp_path)
    runs = tmp_path / "runs"
    stage = _stage_file(runs, "run-dead", "generate", status="running")
    before = (stage.read_bytes(), stage.stat().st_mtime_ns)
    monkeypatch.setattr(abandoned, "list_processes", lambda: [])

    args = cli.build_parser().parse_args(
        ["doctor", "--config", str(config_path), "--runs-dir", str(runs)]
    )
    cli.command_doctor(args)

    output = capsys.readouterr().out
    warnings, _, problems = output.partition("problem(s):")
    assert "abandoned stage records: 1 (left unchanged)" in output
    assert "run-dead/generate running, no live orch process" in output
    assert "running with no live orch process" in warnings
    assert "no live orch process" not in problems
    assert (stage.read_bytes(), stage.stat().st_mtime_ns) == before


def test_list_processes_parses_ps_output(monkeypatch: pytest.MonkeyPatch) -> None:
    from asago_orch.run import abandoned

    calls: list[list[str]] = []

    def fake_run(argv: list[str], **kwargs: object) -> subprocess.CompletedProcess:
        calls.append(argv)
        return subprocess.CompletedProcess(
            argv,
            0,
            stdout="  12 /bin/sh -c run  \nheader line\n 7 python  x.py\n\n  9\n",
            stderr="",
        )

    monkeypatch.setattr(abandoned.subprocess, "run", fake_run)

    assert abandoned.list_processes() == [
        (12, "/bin/sh -c run"),
        (7, "python  x.py"),
        (9, ""),
    ]
    assert calls == [["ps", "-axo", "pid=,command="]]


@pytest.mark.parametrize(
    "error", [OSError("no ps"), subprocess.TimeoutExpired("ps", 30)]
)
def test_list_processes_is_empty_when_ps_is_unavailable(
    monkeypatch: pytest.MonkeyPatch, error: BaseException
) -> None:
    from asago_orch.run import abandoned

    def fake_run(argv: list[str], **kwargs: object) -> object:
        raise error

    monkeypatch.setattr(abandoned.subprocess, "run", fake_run)

    assert abandoned.list_processes() == []
