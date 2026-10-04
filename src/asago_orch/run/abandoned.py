"""Read-only detection of stage records left ``running`` by a dead process.

A stage record stays ``running`` when the orch process died without handling
a signal (SIGKILL, a crash, or a run from before interruption handling). The
record is evidence and is never rewritten; this module only reports it.
"""

from __future__ import annotations

import json
import re
import subprocess
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path

from asago_orch.run.record import STAGE_FILENAME

Process = tuple[int, str]

_ORCH_COMMAND = re.compile(r"asago[-_]orch")


@dataclass(frozen=True)
class AbandonedStage:
    """One ``running`` stage record with no live orch process behind it.

    ``orphan_pids`` lists surviving processes that still name the run, such
    as a stage child that outlived the orch process that started it.
    """

    run_id: str
    stage_id: str
    path: Path
    last_written: str
    orphan_pids: tuple[int, ...] = ()


def list_processes() -> list[Process]:
    """Return ``(pid, command line)`` for every visible process."""

    try:
        completed = subprocess.run(
            ["ps", "-axo", "pid=,command="],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return []
    processes: list[Process] = []
    for line in completed.stdout.splitlines():
        pid, _, command = line.strip().partition(" ")
        if pid.isdigit():
            processes.append((int(pid), command.strip()))
    return processes


def _mentions(command: str, run_id: str) -> bool:
    pattern = rf"(?<![A-Za-z0-9._-]){re.escape(run_id)}(?![A-Za-z0-9._-])"
    return re.search(pattern, command) is not None


def _orch_is_live(
    run_id: str,
    runner_pid: object,
    processes: Iterable[Process],
) -> bool:
    for pid, command in processes:
        if not _ORCH_COMMAND.search(command):
            continue
        # A recorded pid counts only while it still runs orch, so a pid the
        # system reused for another program does not hide an abandoned record.
        if pid == runner_pid or _mentions(command, run_id):
            return True
    return False


def find_abandoned_stages(
    runs_dir: Path,
    *,
    processes: Iterable[Process] | None = None,
) -> list[AbandonedStage]:
    """Return ``running`` stage records whose run has no live orch process.

    A record is live when its ``runner_pid`` still runs orch, or when an orch
    command line names its run id (``--run-id`` or a ``--reuse`` path). Other
    processes that name the run are reported as orphans. ``runs/legacy`` is
    skipped.
    """

    runs_dir = Path(runs_dir)
    if not runs_dir.is_dir():
        return []
    snapshot = list(list_processes() if processes is None else processes)
    abandoned: list[AbandonedStage] = []
    for path in sorted(runs_dir.glob(f"*/stages/*/{STAGE_FILENAME}")):
        run_id = path.relative_to(runs_dir).parts[0]
        if run_id == "legacy":
            continue
        document = _running_document(path)
        if document is None or _orch_is_live(
            run_id, document.get("runner_pid"), snapshot
        ):
            continue
        abandoned.append(_abandoned_stage(run_id, document, path, snapshot))
    return abandoned


def _abandoned_stage(
    run_id: str, document: dict, path: Path, snapshot: list[Process]
) -> AbandonedStage:
    orphans = tuple(
        pid
        for pid, command in snapshot
        if _mentions(command, run_id) and not _ORCH_COMMAND.search(command)
    )
    written = datetime.fromtimestamp(path.stat().st_mtime, UTC)
    return AbandonedStage(
        run_id=run_id,
        stage_id=str(document.get("id") or path.parent.name),
        path=path,
        last_written=written.strftime("%Y-%m-%dT%H:%M:%SZ"),
        orphan_pids=orphans,
    )


def _running_document(path: Path) -> dict | None:
    """Return a stage record that says ``running``, or None."""

    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    if not isinstance(document, dict) or document.get("status") != "running":
        return None
    return document


__all__ = ["AbandonedStage", "find_abandoned_stages", "list_processes"]
