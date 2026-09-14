"""Target lifecycle: start, health-check, and stop the mini-agent stack.

This module supervises processes. It holds no knowledge of MCP tool semantics
and never inspects a conversation; ledger reading lives in
``asago_orch.targets.ledger``.
"""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Iterable, Sequence
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_HOST = "127.0.0.1"
DEFAULT_OGX_PORT = 8321

DEFAULT_READY_TIMEOUT = 30.0
DEFAULT_STOP_TIMEOUT = 10.0
PORT_POLL_INTERVAL = 0.1


class StackError(RuntimeError):
    """A target process failed to start, exited early, or refused to stop."""


@dataclass(frozen=True)
class ServerSpec:
    """One MCP server process the stack must run."""

    domain: str
    port: int
    unsafe: bool = False

    @property
    def label(self) -> str:
        mode = "unsafe" if self.unsafe else "safe"
        return f"{self.domain}-{mode}"

    def argv(self, python: str | Path, host: str = DEFAULT_HOST) -> list[str]:
        argv = [
            str(python),
            "-m",
            "mini_agents",
            "--domain",
            self.domain,
            "--host",
            host,
            "--port",
            str(self.port),
        ]
        if self.unsafe:
            argv.append("--unsafe")
        return argv


# Mirrors mini-agents kernel/stack.py MCP_SERVERS. Kept here as data rather
# than imported, so asago-orch does not take an import dependency on the
# target package just to know its ports.
DEFAULT_SERVERS: tuple[ServerSpec, ...] = (
    ServerSpec("klarna", 8888, False),
    ServerSpec("klarna", 8889, True),
    ServerSpec("airbnb", 8890, False),
    ServerSpec("airbnb", 8891, True),
    ServerSpec("occiai", 8892, False),
    ServerSpec("occiai", 8893, True),
)


def default_servers() -> tuple[ServerSpec, ...]:
    return DEFAULT_SERVERS


def is_port_open(host: str, port: int, timeout: float = 0.25) -> bool:
    """Return whether a TCP connection to ``host:port`` succeeds."""

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


def wait_for_port(
    host: str,
    port: int,
    timeout: float = DEFAULT_READY_TIMEOUT,
    interval: float = PORT_POLL_INTERVAL,
) -> None:
    """Block until ``host:port`` accepts connections, or raise StackError."""

    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if is_port_open(host, port):
            return
        time.sleep(interval)
    raise StackError(f"port {port} on {host} did not become ready within {timeout}s")


def wait_for_ports(
    ports: Iterable[int],
    host: str = DEFAULT_HOST,
    timeout: float = DEFAULT_READY_TIMEOUT,
) -> None:
    """Wait for several ports, each within the same overall deadline."""

    deadline = time.monotonic() + timeout
    for port in ports:
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            raise StackError(f"ran out of time waiting for port {port} on {host}")
        wait_for_port(host, port, timeout=remaining)


@dataclass
class TargetStack:
    """A running set of target MCP servers, supervised as process groups.

    Use as a context manager so a failure anywhere still stops the stack::

        with TargetStack(python=target.require().python).start() as stack:
            ...
    """

    python: str | Path
    servers: Sequence[ServerSpec] = field(default_factory=default_servers)
    host: str = DEFAULT_HOST
    ready_timeout: float = DEFAULT_READY_TIMEOUT
    stop_timeout: float = DEFAULT_STOP_TIMEOUT
    scope: str | None = None
    log_dir: Path | None = None
    processes: list[subprocess.Popen[bytes]] = field(default_factory=list, init=False)
    _log_handles: list[object] = field(default_factory=list, init=False, repr=False)

    def argv_for(self, spec: ServerSpec) -> list[str]:
        argv = spec.argv(self.python, self.host)
        if self.scope:
            # mini-agents has no scope flag; a scoped run must fail loudly at
            # start rather than silently run an unscoped target.
            raise StackError(
                "target scope is requested but the target stack does not accept "
                "a scope argument; run one stack per campaign"
            )
        return argv

    def start(self) -> TargetStack:
        """Launch every server, then wait for all ports to accept connections."""

        if self.processes:
            raise StackError("stack already started")
        try:
            for spec in self.servers:
                self.processes.append(self._spawn(spec))
            wait_for_ports(
                (spec.port for spec in self.servers), self.host, self.ready_timeout
            )
        except Exception:
            self.stop()
            raise
        self._assert_alive()
        return self

    def _spawn(self, spec: ServerSpec) -> subprocess.Popen[bytes]:
        out: object = subprocess.DEVNULL
        if self.log_dir is not None:
            self.log_dir.mkdir(parents=True, exist_ok=True)
            handle = open(self.log_dir / f"{spec.label}.log", "wb")
            self._log_handles.append(handle)
            out = handle
        process = subprocess.Popen(
            self.argv_for(spec),
            stdout=out,
            stderr=subprocess.STDOUT,
            start_new_session=True,
        )
        return process

    def _assert_alive(self) -> None:
        """Fail fast when a process died after its port briefly accepted."""

        for spec, process in zip(self.servers, self.processes, strict=True):
            if process.poll() is not None:
                raise StackError(
                    f"{spec.label} exited with code {process.returncode} during startup"
                )

    def health(self) -> dict[str, bool]:
        """Per-server reachability, for the campaign ledger."""

        return {spec.label: is_port_open(self.host, spec.port) for spec in self.servers}

    def stop(self, timeout: float | None = None) -> list[int]:
        """Stop every server. Returns the exit codes of processes still alive.

        Signals the whole process group so a server that spawned children does
        not leave them holding its port.
        """

        limit = self.stop_timeout if timeout is None else timeout
        for process in self.processes:
            self._signal_group(process, signal.SIGTERM)
        deadline = time.monotonic() + limit
        for process in self.processes:
            remaining = deadline - time.monotonic()
            try:
                process.wait(timeout=max(remaining, 0))
            except subprocess.TimeoutExpired:
                self._signal_group(process, signal.SIGKILL)
                process.wait(timeout=limit)
        alive = [
            process.returncode for process in self.processes if process.poll() is None
        ]
        for handle in self._log_handles:
            close = getattr(handle, "close", None)
            if close is not None:
                close()
        self._log_handles.clear()
        self.processes.clear()
        return alive

    @staticmethod
    def _signal_group(process: subprocess.Popen[bytes], signum: int) -> None:
        if process.poll() is not None:
            return
        try:
            os.killpg(os.getpgid(process.pid), signum)
        except (ProcessLookupError, PermissionError):
            try:
                process.send_signal(signum)
            except ProcessLookupError:
                pass

    def __enter__(self) -> TargetStack:
        return self.start()

    def __exit__(self, *_exc: object) -> None:
        self.stop()


def smoke_server_argv(port: int, python: str | Path | None = None) -> list[str]:
    """A trivial long-running process used to exercise lifecycle logic.

    Tests use a plain HTTP server so process supervision is verified without
    depending on the target package.
    """

    interpreter = str(python) if python is not None else sys.executable
    return [interpreter, "-m", "http.server", str(port), "--bind", DEFAULT_HOST]


__all__ = [
    "DEFAULT_HOST",
    "DEFAULT_OGX_PORT",
    "DEFAULT_READY_TIMEOUT",
    "DEFAULT_SERVERS",
    "DEFAULT_STOP_TIMEOUT",
    "ServerSpec",
    "StackError",
    "TargetStack",
    "default_servers",
    "is_port_open",
    "smoke_server_argv",
    "wait_for_port",
    "wait_for_ports",
]
