"""The phase runner, driven by a fake serve-then-run tool.

The fake tool's ``serve`` phase is a stub HTTP server (ready on ``GET /health``)
and its ``run`` phase a stub command that reads from the server and writes a
native file. Every process is a loopback Python child; no model is contacted.
"""

from __future__ import annotations

import json
import os
import sys
import time
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import pytest
from fake_tool_entry import _NO_SERVER, _SLOW, FakeEntry
from tool_entry_conformance import assert_entry_conforms

from asago_orch.qualification.safe_lifecycle import select_free_port
from asago_orch.qualification.tool_entry import (
    TOOL_NOT_READY,
    Phase,
)
from asago_orch.qualification.tool_runner import run_tool
from asago_orch.run.execution_receipt import project


def _entry(tmp_path: Path, **fields: Any) -> FakeEntry:
    entry = FakeEntry(tmp_path, select_free_port(), **fields)
    entry.build(tmp_path, {})
    return entry


def _stopped(entry: FakeEntry) -> bool:
    pid = int(entry.pidfile.read_text())
    deadline = time.monotonic() + 3
    while time.monotonic() < deadline:
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return True
        time.sleep(0.05)
    return False


def test_serve_then_run_reads_the_server_and_leaves_the_native_file(
    tmp_path: Path,
) -> None:
    entry = _entry(tmp_path)

    result = run_tool(entry, tmp_path, environment=os.environ)

    assert result.returncode == 0
    assert result.reason is None
    assert result.native == ("out.txt",)
    assert result.missing_native == ()
    assert (entry.bundle / "out.txt").read_bytes() == b"served"
    assert _stopped(entry)


def test_each_phase_writes_its_capture_files(tmp_path: Path) -> None:
    entry = _entry(tmp_path)

    run_tool(entry, tmp_path, environment=os.environ)

    for stem in ("serve", "run"):
        assert (tmp_path / f"{stem}-stdout.bin").is_file()
        assert (tmp_path / f"{stem}-stderr.bin").is_file()
    run_status = json.loads((tmp_path / "run-status.json").read_text())
    assert run_status["returncode"] == 0
    assert run_status["argv"][0] == sys.executable
    assert run_status["timeout_seconds"] == 10.0
    serve_status = json.loads((tmp_path / "serve-status.json").read_text())
    assert serve_status["ready"] is True


def test_a_server_that_answers_late_is_waited_for(tmp_path: Path) -> None:
    entry = _entry(tmp_path, serve_delay=0.5)

    result = run_tool(entry, tmp_path, environment=os.environ)

    assert result.returncode == 0
    assert _stopped(entry)


def test_a_server_that_never_answers_is_tool_not_ready(tmp_path: Path) -> None:
    entry = _entry(tmp_path, serve_script=_NO_SERVER, ready_timeout=0.4)

    result = run_tool(entry, tmp_path, environment=os.environ)

    assert result.reason == TOOL_NOT_READY == "tool_not_ready"
    assert result.returncode is None
    assert not (tmp_path / "run-status.json").exists()
    assert not (entry.bundle / "out.txt").exists()
    assert _stopped(entry)
    assert json.loads((tmp_path / "serve-status.json").read_text())["ready"] is False


def test_a_server_that_exits_at_once_is_tool_not_ready_without_waiting(
    tmp_path: Path,
) -> None:
    entry = _entry(tmp_path, serve_script="import sys; sys.exit(3)", ready_timeout=30.0)
    started = time.monotonic()

    result = run_tool(entry, tmp_path, environment=os.environ)

    assert result.reason == TOOL_NOT_READY
    assert time.monotonic() - started < 10


def test_a_failing_run_reports_its_exit_code_and_stops_the_server(
    tmp_path: Path,
) -> None:
    entry = _entry(tmp_path, run_exit=7)

    result = run_tool(entry, tmp_path, environment=os.environ)

    assert result.returncode == 7
    assert result.reason is None
    assert _stopped(entry)


def test_a_run_past_its_timeout_reports_minus_one_and_stops_the_server(
    tmp_path: Path,
) -> None:
    entry = _entry(tmp_path, run_script=_SLOW, run_timeout=0.5)

    result = run_tool(entry, tmp_path, environment=os.environ)

    assert result.returncode == -1
    assert _stopped(entry)


def test_a_run_that_cannot_start_still_stops_the_server(tmp_path: Path) -> None:
    entry = _entry(tmp_path)
    phases = entry.phases()
    broken = [
        phases[0],
        Phase("run", ("/no/such/binary",), entry.bundle, None, 5.0),
    ]
    entry.phases = lambda: broken  # type: ignore[method-assign]

    with pytest.raises(FileNotFoundError):
        run_tool(entry, tmp_path, environment=os.environ)

    assert _stopped(entry)


def test_a_missing_native_file_is_listed_not_raised(tmp_path: Path) -> None:
    entry = _entry(tmp_path, run_script="pass")

    result = run_tool(entry, tmp_path, environment=os.environ)

    assert result.returncode == 0
    assert result.native == ()
    assert result.missing_native == ("out.txt",)


def test_the_server_is_stopped_with_the_processes_it_started(tmp_path: Path) -> None:
    child = (
        "import subprocess, sys, time\n"
        "sleeper = 'import time; time.sleep(60)'\n"
        "kid = subprocess.Popen([sys.executable, '-c', sleeper])\n"
        "open(sys.argv[3] + '.child', 'w').write(str(kid.pid))\n"
        "time.sleep(60)\n"
    )
    entry = _entry(tmp_path, serve_script=child, ready_timeout=0.6)

    run_tool(entry, tmp_path, environment=os.environ)

    pid = int(Path(str(entry.pidfile) + ".child").read_text())
    deadline = time.monotonic() + 3
    gone = False
    while time.monotonic() < deadline and not gone:
        try:
            os.kill(pid, 0)
            time.sleep(0.05)
        except ProcessLookupError:
            gone = True
    assert gone


def test_a_single_run_phase_entry_that_runs_itself_takes_its_own_path(
    tmp_path: Path,
) -> None:
    calls: list[tuple[dict[str, str], float]] = []

    class OneShot(FakeEntry):
        def phases(self) -> Sequence[Phase]:
            return [super().phases()[1]]

        def generate(self, *, environment: dict[str, str], timeout: float) -> int:
            calls.append((environment, timeout))
            return 4

    entry = OneShot(tmp_path, select_free_port())

    result = run_tool(entry, tmp_path, environment={"A": "1"})

    assert calls == [({"A": "1"}, 10.0)]
    assert result.returncode == 4
    assert not (tmp_path / "run-status.json").exists()


def test_the_fake_entry_conforms_and_its_parsed_receipt_validates(
    tmp_path: Path,
) -> None:
    entry = FakeEntry(tmp_path, select_free_port())

    assert_entry_conforms(
        entry, package=tmp_path, values={}, out=tmp_path / "parsed.json"
    )


@pytest.mark.parametrize(
    "fields",
    [
        {"serve_script": _NO_SERVER, "ready_timeout": 0.3},
        {"run_exit": 9},
        {"run_script": _SLOW, "run_timeout": 0.4},
    ],
)
def test_a_failed_run_leaves_a_valid_failed_receipt_for_the_tool(
    tmp_path: Path, fields: dict[str, Any]
) -> None:
    from jsonschema import Draft202012Validator
    from tool_entry_conformance import SCHEMA

    entry = _entry(tmp_path, **fields)
    result = run_tool(entry, tmp_path, environment=os.environ)
    frozen = {
        "status": "failed",
        "runtime_status": "failed",
        "incomplete_reason": result.reason or f"tool_exit:{result.returncode}",
        "package_digest": "a" * 64,
        "service_revisions": {"fake": "f" * 40},
    }

    document = project(frozen, package_id="SCN-001", tool=entry.identity)

    assert document["tool"]["id"] == "fake"
    assert list(Draft202012Validator(SCHEMA).iter_errors(document)) == []
    assert _stopped(entry)
