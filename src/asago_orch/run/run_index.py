"""Write a run's index with the stage counts orch computes from its records.

The reporting module renders the index (``reporting.run_index``); counting a
stage's items needs orch's rule for an item that succeeded
(``run.status.item_tally``), so this module reads each ``stage.json`` and hands
the counts over. It reads no stage output.
"""

from __future__ import annotations

import json
from pathlib import Path

from asago_orch.reporting.render import RenderResult
from asago_orch.reporting.run_index import write_run_index
from asago_orch.run.record import STAGE_FILENAME
from asago_orch.run.status import item_tally


def stage_counts(run_dir: Path) -> dict[str, dict[str, int]]:
    """Return each recorded stage's item counts, by stage id.

    A stage whose ``stage.json`` is absent or unreadable is left out.
    """

    counts: dict[str, dict[str, int]] = {}
    stages = run_dir / "stages"
    try:
        directories = sorted(path for path in stages.iterdir() if path.is_dir())
    except OSError:
        return counts
    for directory in directories:
        try:
            document = json.loads(
                (directory / STAGE_FILENAME).read_text(encoding="utf-8")
            )
        except (OSError, UnicodeDecodeError, ValueError):
            continue
        if not isinstance(document, dict):
            continue
        items = document.get("items")
        items = items if isinstance(items, list) else []
        stage = document.get("id")
        key = stage if isinstance(stage, str) and stage else directory.name
        counts[key] = item_tally([item for item in items if isinstance(item, dict)])
    return counts


def write_index(run_dir: Path, out_dir: Path, *, pages_dir: Path) -> RenderResult:
    """Write ``index.html`` and ``index.md`` for *run_dir* into *out_dir*.

    *pages_dir* holds the run's summary, engineering and results files. A
    failure becomes a warning in the result; nothing raises.
    """

    try:
        counts = stage_counts(run_dir)
    except Exception as error:  # noqa: BLE001 - an index never fails the run
        return RenderResult(
            written=(),
            warnings=(f"run index not written: {type(error).__name__}: {error}",),
        )
    return write_run_index(run_dir, out_dir, pages_dir=pages_dir, stage_counts=counts)


__all__ = ["stage_counts", "write_index"]
