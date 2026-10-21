"""Run a tool entry's phases: serve, wait until ready, run, stop the server.

``run_tool`` starts the ``serve`` phase (when the entry has one) and waits for
its readiness URL. If the URL never answers within the phase's timeout, the
``run`` phase does not start and the result carries ``tool_not_ready``. The
``run`` phase then runs to its end or its timeout. The ``serve`` process stops
on every path, including an exception, together with the processes it
started.

Each phase writes ``<stem>-stdout.bin``, ``<stem>-stderr.bin`` and
``<stem>-status.json`` (``{argv, returncode, timeout_seconds}``) beside the
bundle; ``stem`` is ``Phase.capture_stem``.

A ``run`` phase with ``process_group`` starts in a session of its own. When it
exits or times out, the runner signals the whole group (SIGTERM, then SIGKILL
after ``STOP_GRACE_SECONDS``) and waits until no process of it is left, so a
child the phase started cannot keep running or writing its captures after
``run_tool`` returns.
"""

from __future__ import annotations

import json
import os
import signal
import subprocess
import time
import urllib.error
import urllib.request
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .tool_entry import (
    PHASE_SERVE,
    TOOL_NOT_READY,
    FileNative,
    Phase,
    ToolEntry,
)

STOP_GRACE_SECONDS = 5.0
POLL_SECONDS = 0.05
PROBE_TIMEOUT_SECONDS = 1.0


@dataclass(frozen=True)
class ToolRun:
    """What running the phases left.

    ``returncode`` is the ``run`` phase's exit code (-1 when it timed out), or
    None when it never started. ``reason`` is ``tool_not_ready`` when the
    server never answered. ``native`` lists the declared native files that
    exist; ``missing_native`` lists the ones that do not.
    """

    returncode: int | None
    reason: str | None = None
    native: tuple[str, ...] = ()
    missing_native: tuple[str, ...] = ()
    statuses: dict[str, dict[str, object]] = field(default_factory=dict)


def run_tool(
    entry: ToolEntry,
    work: Path,
    *,
    environment: Mapping[str, str],
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> ToolRun:
    """Run ``entry``'s phases in order and return what they left.

    ``work`` is the directory that receives the capture files. The entry's
    bundle must be built.
    """

    return _run_phases(list(entry.phases()), entry, work, environment, clock, sleep)


def _run_phases(
    phases: list[Phase],
    entry: ToolEntry,
    work: Path,
    environment: Mapping[str, str],
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> ToolRun:
    server: subprocess.Popen[bytes] | None = None
    statuses: dict[str, dict[str, object]] = {}
    try:
        for phase in phases:
            if phase.name == PHASE_SERVE:
                server = _start(phase, work, environment)
                if not _wait_ready(phase, server, clock, sleep):
                    statuses[phase.name] = _stop_and_record(server, phase, work, False)
                    server = None
                    return ToolRun(None, TOOL_NOT_READY, statuses=statuses)
                continue
            returncode = _run(phase, work, environment)
            statuses[phase.name] = _status(phase, returncode, work)
            return ToolRun(returncode, statuses=statuses, **_native(entry, phase))
        raise ValueError("the entry has no run phase")
    finally:
        if server is not None:
            serve = next(p for p in phases if p.name == PHASE_SERVE)
            statuses[serve.name] = _stop_and_record(server, serve, work, True)


def run_process(argv: list[str], **options: Any) -> subprocess.CompletedProcess:
    """Run one ``run`` phase to its end; tests replace this function."""

    return subprocess.run(argv, **options)  # noqa: S603 - argv, never a shell


def _capture(phase: Phase, work: Path, suffix: str) -> Path:
    return work / f"{phase.capture_stem}-{suffix}"


def _start(
    phase: Phase, work: Path, environment: Mapping[str, str]
) -> subprocess.Popen[bytes]:
    with (
        _capture(phase, work, "stdout.bin").open("wb") as out,
        _capture(phase, work, "stderr.bin").open("wb") as err,
    ):
        return subprocess.Popen(  # noqa: S603 - argv, never a shell
            list(phase.argv),
            cwd=phase.cwd,
            env=dict(environment),
            stdout=out,
            stderr=err,
            start_new_session=True,
        )


def _run(phase: Phase, work: Path, environment: Mapping[str, str]) -> int:
    if phase.process_group:
        return _run_group(phase, work, environment)
    with (
        _capture(phase, work, "stdout.bin").open("wb") as out,
        _capture(phase, work, "stderr.bin").open("wb") as err,
    ):
        try:
            completed = run_process(
                list(phase.argv),
                cwd=phase.cwd,
                env=dict(environment),
                stdout=out,
                stderr=err,
                timeout=phase.timeout_s,
                check=False,
            )
        except subprocess.TimeoutExpired:
            return -1
    return completed.returncode


def _run_group(phase: Phase, work: Path, environment: Mapping[str, str]) -> int:
    """Run the phase in its own session; stop its whole group before returning."""

    process = _start(phase, work, environment)
    try:
        returncode = process.wait(timeout=phase.timeout_s)
    except subprocess.TimeoutExpired:
        returncode = -1
    finally:
        _end_group(process)
    return returncode


def _end_group(process: subprocess.Popen[bytes]) -> None:
    """Stop every process of ``process``'s group and wait until none is left."""

    for sent in (signal.SIGTERM, signal.SIGKILL):
        _signal_group(process, sent)
        deadline = time.monotonic() + STOP_GRACE_SECONDS
        while time.monotonic() < deadline:
            if process.poll() is not None and not _group_alive(process.pid):
                return
            time.sleep(POLL_SECONDS)
    process.wait()


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_ready(
    phase: Phase,
    server: subprocess.Popen[bytes],
    clock: Callable[[], float],
    sleep: Callable[[float], None],
) -> bool:
    ready = phase.ready
    if ready is None:
        return True
    deadline = clock() + ready.timeout_s
    while server.poll() is None:
        if _answers(ready.url):
            return True
        if clock() >= deadline:
            return False
        sleep(POLL_SECONDS)
    return False


def _answers(url: str) -> bool:
    try:
        with urllib.request.urlopen(url, timeout=PROBE_TIMEOUT_SECONDS) as response:  # noqa: S310
            return 200 <= response.status < 300
    except (urllib.error.URLError, OSError, ValueError):
        return False


def _stop(server: subprocess.Popen[bytes]) -> int:
    """Stop the server and the processes it started; return its exit code."""

    if server.poll() is None:
        _signal_group(server, signal.SIGTERM)
        try:
            server.wait(timeout=STOP_GRACE_SECONDS)
        except subprocess.TimeoutExpired:
            _signal_group(server, signal.SIGKILL)
            server.wait()
    else:
        _signal_group(server, signal.SIGTERM)
    return int(server.returncode)


def _signal_group(server: subprocess.Popen[bytes], sent: signal.Signals) -> None:
    try:
        os.killpg(server.pid, sent)
    except (ProcessLookupError, PermissionError):
        pass


def _stop_and_record(
    server: subprocess.Popen[bytes], phase: Phase, work: Path, ready: bool
) -> dict[str, object]:
    status = _status(phase, _stop(server), work)
    status["ready"] = ready
    _write_status(phase, work, status)
    return status


def _status(phase: Phase, returncode: int, work: Path) -> dict[str, object]:
    status: dict[str, object] = {
        "argv": list(phase.argv),
        "returncode": returncode,
        "timeout_seconds": phase.timeout_s,
    }
    _write_status(phase, work, status)
    return status


def _write_status(phase: Phase, work: Path, status: dict[str, object]) -> None:
    _capture(phase, work, "status.json").write_text(
        json.dumps(status, indent=2) + "\n", encoding="utf-8"
    )


def _native(entry: ToolEntry, run_phase: Phase) -> dict[str, tuple[str, ...]]:
    """List the declared native files under the run phase's directory."""

    declared = [
        path
        for item in entry.native()
        if isinstance(item, FileNative)
        for path in item.paths
    ]
    found = tuple(p for p in declared if (run_phase.cwd / p).is_file())
    return {
        "native": found,
        "missing_native": tuple(p for p in declared if p not in found),
    }


__all__ = ["ToolRun", "run_tool"]
