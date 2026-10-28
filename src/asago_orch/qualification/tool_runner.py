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
exits or times out, or an exception unwinds the wait (the launcher's SIGTERM
exit, a ``KeyboardInterrupt``), the runner signals the whole group (SIGTERM,
then SIGKILL after ``STOP_GRACE_SECONDS``) and waits until no live process of
it is left, so a child the phase started cannot keep running or writing its
captures after ``run_tool`` returns or raises. The session leader is reaped
only after that: its unreaped exit keeps the group's ID from being reused, so
the signals never reach an unrelated group. A group still alive after the
SIGKILL grace raises ``RunGroupAlive``; the phase's captures are then not
settled.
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
# The reason of a ``run`` phase whose process group outlived the SIGKILL grace.
RUN_GROUP_ALIVE = "run_group_alive"
PS_TIMEOUT_SECONDS = 5.0
# The least time one ``ps`` probe gets, even past the grace's deadline.
PS_MIN_TIMEOUT_SECONDS = 0.5


class RunGroupAlive(RuntimeError):
    """A ``run`` phase's process group could not be confirmed gone."""

    reason = RUN_GROUP_ALIVE

    def __init__(self, pgid: int) -> None:
        super().__init__(
            f"process group {pgid} still had a live process "
            f"{STOP_GRACE_SECONDS:g}s after SIGKILL"
        )
        self.pgid = pgid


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
    """Run the phase in its own session; stop its whole group before returning.

    The leader's exit is observed without reaping it, the group is stopped,
    and only then is the leader reaped. Raises ``RunGroupAlive`` when a live
    process of the group outlives the SIGKILL grace.
    """

    process = _start(phase, work, environment)
    exited = False
    try:
        exited = _await_exit(process.pid, phase.timeout_s)
    finally:
        try:
            _end_group(process.pid)
        except RunGroupAlive:
            # Reap only a leader that has exited: waiting on a live one (stuck
            # in uninterruptible I/O, say) would block, and the failure must
            # reach the caller now. A live leader stays unreaped.
            if _has_exited(process.pid):
                process.wait()
            raise
        # The group is gone, so the leader has exited and reaping it cannot
        # block. Confirm it anyway: a leader still running is a live group.
        if not _has_exited(process.pid):
            raise RunGroupAlive(process.pid)
        returncode = process.wait()
    return returncode if exited else -1


def _has_exited(pid: int) -> bool:
    """Say whether ``pid`` has exited, without waiting and without reaping it."""

    return os.waitid(os.P_PID, pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None


def _await_exit(pid: int, timeout_s: float) -> bool:
    """Wait up to ``timeout_s`` for ``pid`` to exit, without reaping it."""

    deadline = time.monotonic() + timeout_s
    while not _has_exited(pid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(POLL_SECONDS)
    return True


def _end_group(pgid: int) -> None:
    """Stop every process of group ``pgid``; return once none is alive.

    The caller keeps the group's leader unreaped, so ``pgid`` names this group
    alone. Each signal gets ``STOP_GRACE_SECONDS``, and each ``ps`` probe at
    most the time left of it (``PS_MIN_TIMEOUT_SECONDS`` at least), so this
    returns or raises about ``STOP_GRACE_SECONDS`` after SIGKILL. Raises
    ``RunGroupAlive`` when a live process remains then. A leader that is the
    surviving member is left unreaped: reaping a live process would block until
    it exits, and the failure must reach the caller now.
    """

    for sent in (signal.SIGTERM, signal.SIGKILL):
        deadline = time.monotonic() + STOP_GRACE_SECONDS
        if not _group_alive(pgid, deadline):
            return
        _signal_pgid(pgid, sent)
        while True:
            if not _group_alive(pgid, deadline):
                return
            if time.monotonic() >= deadline:
                break
            time.sleep(POLL_SECONDS)
    raise RunGroupAlive(pgid)


def _signal_pgid(pgid: int, sent: signal.Signals) -> None:
    try:
        os.killpg(pgid, sent)
    except (ProcessLookupError, PermissionError):
        pass


def _group_alive(pgid: int, deadline: float) -> bool:
    """Return whether group ``pgid`` has a process that is not a zombie.

    A zombie runs no code and writes nothing, so it does not count. The
    group's own leader stays a zombie until the runner reaps it, and on macOS
    ``killpg(pgid, 0)`` cannot tell a group of zombies from a live one (it
    fails with EPERM), so the check reads each process's ID, group and state
    from ``ps`` instead, waiting at most until ``deadline``. Whatever ``ps``
    cannot settle counts as alive, so the runner never reports a group gone
    that it did not see go: see ``group_members``.
    """

    timeout = max(PS_MIN_TIMEOUT_SECONDS, deadline - time.monotonic())
    try:
        listed = subprocess.run(
            ["ps", "-A", "-o", "pid=", "-o", "pgid=", "-o", "stat="],
            capture_output=True,
            text=True,
            timeout=min(timeout, PS_TIMEOUT_SECONDS),
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return True
    if listed.returncode != 0:
        return True
    members = group_members(listed.stdout, pgid)
    return members is None or any(not stat.startswith("Z") for stat in members)


def group_members(listing: str, pgid: int) -> list[str] | None:
    """Return the states of group ``pgid``'s processes in a ``ps`` listing.

    ``listing`` holds ``pid pgid stat`` lines, as ``ps -A -o pid= -o pgid=
    -o stat=`` prints them on macOS and Linux. None means the listing cannot
    settle the question: a line that is not three fields with two integers,
    or no line for the group's leader (``pid == pgid``). The runner keeps the
    leader unreaped, so it is listed, as a zombie once it exited; a listing
    without it, an empty one included (``ps -A`` lists at least itself), is
    not one the runner can trust to say the group is gone.
    """

    states: list[str] = []
    leader = False
    for line in listing.splitlines():
        fields = line.split()
        if not fields:
            continue
        if len(fields) != 3 or not (fields[0].isdigit() and fields[1].isdigit()):
            return None
        if int(fields[1]) != pgid:
            continue
        states.append(fields[2])
        leader = leader or int(fields[0]) == pgid
    return states if leader else None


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


__all__ = [
    "RUN_GROUP_ALIVE",
    "RunGroupAlive",
    "ToolRun",
    "group_members",
    "run_tool",
]
