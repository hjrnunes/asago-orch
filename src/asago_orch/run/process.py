"""Launch child processes in their own sessions with output in a log."""

from __future__ import annotations

import os
import shlex
import subprocess
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import IO

from asago_orch.run.interrupt import terminate_process_group, wait_or_stop

CommandRunner = Callable[[Sequence[str], Path, Path, float], int]


def prepend_interpreter_bin(
    interpreter: str | Path, path: str, *, drop_all: bool = True
) -> str:
    """Put an interpreter's sibling ``bin`` directory first on ``PATH``.

    With ``drop_all`` false only the first existing copy of the directory is
    removed; stage subprocesses have always kept later copies on their PATH.
    """

    interpreter_path = Path(interpreter)
    if not interpreter_path.is_absolute():
        return path
    bin_dir = str(interpreter_path.parent)
    entries = [entry for entry in path.split(os.pathsep) if entry]
    if drop_all:
        entries = [entry for entry in entries if entry != bin_dir]
    elif bin_dir in entries:
        entries.remove(bin_dir)
    return os.pathsep.join([bin_dir, *entries])


def launch(
    argv: Sequence[str],
    *,
    cwd: Path,
    env: Mapping[str, str],
    log: IO[str],
    timeout: float | None,
) -> int:
    """Run ``argv`` in its own session with output to ``log``; return its code.

    On timeout the child's process group is stopped and
    ``subprocess.TimeoutExpired`` propagates.
    """

    process = subprocess.Popen(
        argv,
        cwd=cwd,
        env=env,
        stdout=log,
        stderr=subprocess.STDOUT,
        start_new_session=True,
    )
    try:
        return wait_or_stop(process, timeout)
    except subprocess.TimeoutExpired:
        terminate_process_group(process)
        raise


def run_command(
    argv: Sequence[str],
    cwd: Path,
    log_path: Path,
    timeout: float,
    env: Mapping[str, str] | None = None,
) -> int:
    """Run one command and append its output to the stage log.

    ``env`` replaces the inherited environment when given.
    """

    base = dict(os.environ if env is None else env)
    with log_path.open("a", encoding="utf-8") as log:
        log.write(f"$ {shlex.join([str(item) for item in argv])}\n")
        log.flush()
        try:
            try:
                exit_code = launch(
                    [str(item) for item in argv],
                    cwd=cwd,
                    env={
                        **base,
                        "PATH": prepend_interpreter_bin(argv[0], base.get("PATH", "")),
                    },
                    log=log,
                    timeout=timeout,
                )
            except subprocess.TimeoutExpired:
                log.write(f"command timed out after {timeout:g}s\n")
                return -1
        except OSError as error:
            log.write(f"could not start command: {error}\n")
            return -1
        log.write(f"exit code: {exit_code}\n")
        return exit_code


__all__ = ["CommandRunner", "launch", "prepend_interpreter_bin", "run_command"]
