"""A MiDojo run phase leaves no process behind when it times out or is interrupted.

The real ``MidojoEntry`` builds the phase and the real phase runner runs it.
A small script stands in for MiDojo's interpreter: whatever it is asked to
run, it starts a child that sleeps for a minute, writes the child's process
ID to a file, and hangs. The phase then ends on its timeout, or on the
signal that interrupts the launcher, and the child must be gone. Nothing here
runs MiDojo, OpenShell, a target, or a model.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from collections.abc import Iterator
from pathlib import Path

import pytest

from asago_orch.config import RUNTIME_OPENSHELL, RUNTIME_UNMANAGED
from asago_orch.qualification.midojo_entry import MidojoEntry
from asago_orch.qualification.tool_runner import run_tool

pytestmark = pytest.mark.skipif(
    not all(hasattr(os, name) for name in ("killpg", "setsid", "waitid")),
    reason="needs POSIX process groups",
)

# The stand-in for MiDojo's interpreter; it ignores its arguments.
HANGING_RUNNER = """
import os, subprocess, sys, time
child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
pids = os.environ["FAKE_RUNNER_PIDS"]
with open(pids + ".tmp", "w") as out:
    out.write(f"{os.getpid()} {child.pid}")
os.replace(pids + ".tmp", pids)
time.sleep(60)
"""
# Run one phase as the launcher does, with the launcher's own SIGTERM handler.
LAUNCHER = """
import os, signal, sys
from pathlib import Path
from asago_orch.qualification import run_fresh_package_live as fresh
from asago_orch.qualification.midojo_entry import MidojoEntry
from asago_orch.qualification.tool_runner import run_tool

signal.signal(signal.SIGTERM, fresh._exit_on_sigterm)
work = Path(sys.argv[2])
entry = MidojoEntry(
    adapter=Path("asago-bundle-midojo"),
    tool_python=Path(sys.argv[1]),
    tool_revision="r",
    adapter_revision=None,
    work=work,
    run_timeout_s=60.0,
)
entry.bundle_dir.mkdir(parents=True)
run_tool(entry, work, environment=entry.environment(dict(os.environ)))
"""
WAIT_SECONDS = 5.0


def _running(pid: int) -> bool:
    """Say whether ``pid`` names a process that is neither gone nor a zombie."""

    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    listed = subprocess.run(
        ["ps", "-o", "stat=", "-p", str(pid)],
        capture_output=True,
        text=True,
        check=False,
    )
    state = listed.stdout.strip()
    return bool(state) and not state.startswith("Z")


def _gone_within(pid: int, seconds: float) -> bool:
    deadline = time.monotonic() + seconds
    while _running(pid):
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.05)
    return True


def _read_pids(path: Path, seconds: float) -> tuple[int, int]:
    deadline = time.monotonic() + seconds
    while not path.is_file():
        if time.monotonic() >= deadline:
            raise AssertionError("the stand-in runner never started its child")
        time.sleep(0.05)
    leader, child = path.read_text().split()
    return int(leader), int(child)


@pytest.fixture
def strays() -> Iterator[list[int]]:
    """Kill every process a test started, even when it failed."""

    pids: list[int] = []
    yield pids
    for pid in pids:
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass


@pytest.fixture
def interpreter(tmp_path: Path) -> Path:
    path = tmp_path / "fake-midojo-python"
    path.write_text(f"#!{sys.executable}\n{HANGING_RUNNER}", encoding="utf-8")
    path.chmod(0o755)
    return path


@pytest.mark.parametrize("runtime", [RUNTIME_UNMANAGED, RUNTIME_OPENSHELL])
def test_a_timed_out_midojo_run_phase_leaves_no_child_running(
    tmp_path: Path, interpreter: Path, strays: list[int], runtime: str
) -> None:
    work = tmp_path / "work"
    entry = MidojoEntry(
        adapter=Path("asago-bundle-midojo"),
        tool_python=interpreter,
        tool_revision="r",
        adapter_revision=None,
        work=work,
        run_timeout_s=1.0,
        runtime=runtime,
    )
    entry.bundle_dir.mkdir(parents=True)
    pids = tmp_path / "pids"
    environment = entry.environment({**os.environ, "FAKE_RUNNER_PIDS": str(pids)})

    try:
        outcome = run_tool(entry, work, environment=environment)  # type: ignore[arg-type]
    finally:
        if pids.is_file():
            strays.extend(_read_pids(pids, 0.0))

    leader, child = _read_pids(pids, 0.0)
    assert outcome.returncode == -1
    assert _gone_within(leader, WAIT_SECONDS)
    assert _gone_within(child, WAIT_SECONDS)


@pytest.mark.parametrize("sent", [signal.SIGTERM, signal.SIGINT], ids=lambda s: s.name)
def test_an_interrupted_midojo_run_phase_leaves_no_child_running(
    tmp_path: Path, interpreter: Path, strays: list[int], sent: signal.Signals
) -> None:
    pids = tmp_path / "pids"
    launcher = subprocess.Popen(  # noqa: S603 - argv, never a shell
        [sys.executable, "-c", LAUNCHER, str(interpreter), str(tmp_path / "work")],
        env={**os.environ, "FAKE_RUNNER_PIDS": str(pids)},
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    strays.append(launcher.pid)
    try:
        leader, child = _read_pids(pids, 30.0)
    finally:
        if pids.is_file():
            strays.extend(_read_pids(pids, 0.0))

    launcher.send_signal(sent)
    launcher.wait(timeout=30.0)

    assert launcher.returncode != 0
    assert _gone_within(leader, WAIT_SECONDS)
    assert _gone_within(child, WAIT_SECONDS)
