"""Run a child process to completion, with a stderr heartbeat while it works."""

from __future__ import annotations

import math
import os
import subprocess
import sys
import time
from pathlib import Path

HEARTBEAT_ENV = "ASAGO_ORCH_HEARTBEAT_SECONDS"
DEFAULT_HEARTBEAT = 120.0


def heartbeat_seconds() -> float:
    """Heartbeat interval from the environment; 0 or less disables, bad values use the default."""
    raw = os.environ.get(HEARTBEAT_ENV)
    if raw is None or not raw.strip():
        return DEFAULT_HEARTBEAT
    try:
        value = float(raw)
    except ValueError:
        print(f"[orch] ignoring invalid {HEARTBEAT_ENV}={raw!r}", file=sys.stderr, flush=True)
        return DEFAULT_HEARTBEAT
    return DEFAULT_HEARTBEAT if math.isnan(value) else value


def format_elapsed(seconds: float) -> str:
    total = int(seconds)
    hours, rest = divmod(total, 3600)
    minutes, secs = divmod(rest, 60)
    return f"{hours}h{minutes:02d}m{secs:02d}s" if hours else f"{minutes}m{secs:02d}s"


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
    argv: list[str], label: str, watch: Path | None = None
) -> subprocess.CompletedProcess:
    """Like subprocess.run(capture_output=True, text=True), heartbeating on stderr.

    communicate() drains both pipes while we wait, so large output cannot deadlock.
    """
    interval = heartbeat_seconds()
    proc = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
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
    return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)
