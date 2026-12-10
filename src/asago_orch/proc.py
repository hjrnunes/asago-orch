"""Run a child process to completion, with a stderr heartbeat while it works."""

from __future__ import annotations

import math
import os
import subprocess
import sys
import threading
import time
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Self

HEARTBEAT_ENV = "ASAGO_ORCH_HEARTBEAT_SECONDS"
DEFAULT_HEARTBEAT = 120.0


AUTHOR_FORCE_ENV = "ASAGO_ORCH_AUTHOR_FORCE"
AUTHOR_WORKERS_ENV = "ASAGO_ORCH_AUTHOR_WORKERS"
GENERATE_WORKERS_ENV = "ASAGO_ORCH_GENERATE_WORKERS"
_UNSET = object()


def heartbeat_seconds(environ: Mapping[str, str] | None = None) -> float:
    """Heartbeat interval from the environment; 0 or less disables, bad values use the default."""
    raw = (os.environ if environ is None else environ).get(HEARTBEAT_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_HEARTBEAT
    try:
        value = float(raw)
    except ValueError:
        print(f"[orch] ignoring invalid {HEARTBEAT_ENV}={raw!r}", file=sys.stderr, flush=True)
        return DEFAULT_HEARTBEAT
    return DEFAULT_HEARTBEAT if math.isnan(value) else value


def worker_count(value, name: str, default: int = 4, *, env_value=_UNSET) -> int:
    """A worker count from config (`value`) or the environment; bad values warn and use the default.

    `env_value` is the already-captured environment value; left unset, `name` is read from os.environ.
    """
    if env_value is _UNSET:
        env_value = os.environ.get(name)
    raw = value if value is not None else env_value
    if raw is None or not str(raw).strip():
        return default
    try:
        count = int(str(raw).strip())
    except ValueError:
        count = 0
    if count < 1:
        print(f"[orch] ignoring invalid {name}={raw!r}", file=sys.stderr, flush=True)
        return default
    return count


def format_elapsed(seconds: float) -> str:
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}h{minutes:02d}m{secs:02d}s" if hours else f"{minutes}m{secs:02d}s"


@dataclass(frozen=True)
class RuntimeEnv:
    """Environment-derived settings, captured once at the entry point."""

    heartbeat_seconds: float = DEFAULT_HEARTBEAT
    author_force: str = ""
    author_workers: str | None = None
    generate_workers: str | None = None
    openai_api_key: str = ""
    openai_compatible_api_key: str = ""

    @classmethod
    def from_environ(cls, environ: Mapping[str, str] | None = None) -> RuntimeEnv:
        env = os.environ if environ is None else environ
        return cls(
            heartbeat_seconds=heartbeat_seconds(env),
            author_force=env.get(AUTHOR_FORCE_ENV, ""),
            author_workers=env.get(AUTHOR_WORKERS_ENV),
            generate_workers=env.get(GENERATE_WORKERS_ENV),
            openai_api_key=env.get("OPENAI_API_KEY", ""),
            openai_compatible_api_key=env.get("OPENAICOMPATIBLE_API_KEY", ""),
        )


class ProcessGroup:
    """The live child processes of one run; leaving the context stops any that remain."""

    def __init__(self) -> None:
        self._children: set[subprocess.Popen] = set()
        self._lock = threading.Lock()

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *exc) -> None:
        self.stop_all()

    def __len__(self) -> int:
        with self._lock:
            return len(self._children)

    def add(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._children.add(proc)

    def discard(self, proc: subprocess.Popen) -> None:
        with self._lock:
            self._children.discard(proc)

    def stop_all(self) -> None:
        """Terminate every live child (kill after a short grace), so Ctrl-C leaves no orphans."""
        with self._lock:
            live = [p for p in self._children if p.poll() is None]
        for proc in live:
            proc.terminate()
        deadline = time.monotonic() + 5
        for proc in live:
            try:
                proc.wait(timeout=max(0.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait()


DEFAULT_GROUP = ProcessGroup()


def stop_all_children() -> None:
    DEFAULT_GROUP.stop_all()


def __getattr__(name: str):
    if name == "_ACTIVE_CHILDREN":  # the pre-ProcessGroup module global
        return DEFAULT_GROUP._children
    raise AttributeError(name)


def _stop(proc: subprocess.Popen) -> None:
    proc.terminate()
    try:
        proc.wait(timeout=5)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait()
    for pipe in (proc.stdout, proc.stderr):
        if pipe:
            pipe.close()


def run_captured(
    argv: list[str],
    label: str,
    watch: Path | None = None,
    quiet_heartbeat: bool = False,
    group: ProcessGroup | None = None,
    heartbeat: float | None = None,
) -> subprocess.CompletedProcess:
    """Like subprocess.run(capture_output=True, text=True), heartbeating on stderr.

    communicate() drains both pipes while we wait, so large output cannot deadlock.
    """
    group = DEFAULT_GROUP if group is None else group
    if heartbeat is None:
        heartbeat = heartbeat_seconds()
    interval = 0 if quiet_heartbeat else heartbeat
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    group.add(proc)
    start = time.monotonic()
    try:
        while True:
            try:
                stdout, stderr = proc.communicate(timeout=interval if interval > 0 else None)
                break
            except subprocess.TimeoutExpired:
                hint = ""
                if watch is not None and watch.is_dir():
                    hint = (
                        f", {sum(1 for p in watch.rglob('*') if p.is_file())} files in {watch.name}"
                    )
                elapsed = format_elapsed(time.monotonic() - start)
                print(
                    f"[orch] stage={label} still running ({elapsed} elapsed{hint})",
                    file=sys.stderr,
                    flush=True,
                )
    except BaseException:
        _stop(proc)
        raise
    finally:
        group.discard(proc)
    return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)
