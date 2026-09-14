"""Tests for target stack lifecycle: start, health, stop, and cleanup.

These tests supervise a real, trivial long-running process. They verify the
process-supervision logic without depending on the target package, which keeps
them deterministic and fast.
"""

from __future__ import annotations

import socket
import subprocess
import sys
import time
from pathlib import Path

import pytest

from asago_orch.targets.stack import (
    ServerSpec,
    StackError,
    TargetStack,
    is_port_open,
    smoke_server_argv,
    wait_for_port,
    wait_for_ports,
)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


class _SmokeSpec(ServerSpec):
    """A ServerSpec that launches an HTTP server instead of a mini-agent."""

    def argv(self, python: str | Path, host: str = "127.0.0.1") -> list[str]:
        return smoke_server_argv(self.port, python)


def _smoke_stack(port: int, **kwargs: object) -> TargetStack:
    return TargetStack(
        python=sys.executable,
        servers=(_SmokeSpec("smoke", port),),
        **kwargs,  # type: ignore[arg-type]
    )


# --- port helpers ------------------------------------------------------------


def test_is_port_open_is_false_for_a_closed_port() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
    # Closed now, because the listening socket above was released.
    assert is_port_open("127.0.0.1", port) is False


def test_wait_for_port_raises_after_the_timeout() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])
    start = time.monotonic()
    with pytest.raises(StackError, match="did not become ready"):
        wait_for_port("127.0.0.1", port, timeout=0.4)
    assert time.monotonic() - start >= 0.3


def test_wait_for_ports_reports_the_port_it_ran_out_of_time_on() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        closed = int(sock.getsockname()[1])
    with pytest.raises(StackError, match="ran out of time|did not become ready"):
        wait_for_ports([closed], "127.0.0.1", timeout=0.3)


# --- lifecycle ---------------------------------------------------------------


def test_start_reaches_readiness_and_stop_releases_the_port(tmp_path: Path) -> None:
    port = _free_port()
    stack = _smoke_stack(port, log_dir=tmp_path)
    stack.start()
    try:
        assert is_port_open("127.0.0.1", port) is True
        assert stack.health() == {"smoke-safe": True}
        assert (tmp_path / "smoke-safe.log").is_file()
    finally:
        stack.stop()
    assert is_port_open("127.0.0.1", port) is False


def test_context_manager_stops_the_stack_on_exception() -> None:
    port = _free_port()
    with pytest.raises(RuntimeError, match="boom"):
        with _smoke_stack(port):
            raise RuntimeError("boom")
    assert is_port_open("127.0.0.1", port) is False


def test_start_fails_when_the_command_does_not_listen() -> None:
    port = _free_port()
    stack = TargetStack(
        python=sys.executable,
        servers=(ServerSpec("broken", port),),
        ready_timeout=0.5,
    )
    # `python -m mini_agents` is absent from this interpreter, so the child
    # exits instead of listening.
    with pytest.raises(StackError):
        stack.start()
    assert stack.processes == []


def test_start_twice_is_rejected() -> None:
    port = _free_port()
    stack = _smoke_stack(port)
    stack.start()
    try:
        with pytest.raises(StackError, match="already started"):
            stack.start()
    finally:
        stack.stop()


def test_stop_is_idempotent_when_nothing_is_running() -> None:
    stack = _smoke_stack(_free_port())
    assert stack.stop() == []
    assert stack.stop() == []


def test_stop_kills_a_child_that_ignores_sigterm() -> None:
    """A server that traps SIGTERM must still be stopped, not left holding its port."""

    port = _free_port()
    stub = (
        "import signal, sys, time;"
        "signal.signal(signal.SIGTERM, signal.SIG_IGN);"
        "print('ready', flush=True);"
        "time.sleep(60)"
    )
    process = subprocess.Popen(
        [sys.executable, "-c", stub],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    stack = TargetStack(python=sys.executable, servers=(), stop_timeout=1.0)
    stack.processes.append(process)
    codes = stack.stop()
    assert codes == []
    assert process.poll() is not None
    assert is_port_open("127.0.0.1", port) is False


def test_health_reports_false_for_a_stopped_server() -> None:
    port = _free_port()
    stack = _smoke_stack(port)
    stack.start()
    stack.stop()
    assert stack.health() == {"smoke-safe": False}


# --- the real target --------------------------------------------------------


@pytest.mark.integration
def test_real_mini_agents_server_serves_and_stops(tmp_path: Path) -> None:
    """Opt-in: start one real mini-agent server and stop it cleanly.

    Requires the target checkout's environment. Run with
    ``pytest -m integration``.
    """

    from asago_orch.config import load_config

    target = load_config().repository("target").require()
    port = _free_port()
    stack = TargetStack(
        python=target.python,
        servers=(ServerSpec("klarna", port),),
        log_dir=tmp_path,
    )
    stack.start()
    try:
        assert is_port_open("127.0.0.1", port) is True
        assert stack.health() == {"klarna-safe": True}
    finally:
        stack.stop()
    assert is_port_open("127.0.0.1", port) is False
    log = (tmp_path / "klarna-safe.log").read_text(encoding="utf-8", errors="replace")
    assert "SSE endpoint" in log
