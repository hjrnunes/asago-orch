"""Derive ``boundary/model-accounting.json`` from the relay's rows.

The rows file is the source of truth: the relay appends it at admission, so a
launcher killed mid-run leaves every request it counted. The accounting record
is a summary of those rows plus the cap that applied.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from .model_relay import (
    COMPLETION,
    GATEWAY_LEG,
    JUDGE_LEG,
    MODELS,
    OTHER,
    ROWS_NAME,
    rows_path,
)
from .records import BOUNDARY_DIR, write_json

RECORD_NAME = "model-accounting.json"
_LEGS = (GATEWAY_LEG, JUDGE_LEG)
_CLASSES = (MODELS, COMPLETION, OTHER)


def read_model_rows(run_dir: Path) -> list[dict[str, Any]]:
    """Return one merged row per request; a line that is not JSON is skipped."""

    try:
        text = rows_path(run_dir).read_text(encoding="utf-8")
    except OSError:
        return []
    merged: dict[int, dict[str, Any]] = {}
    for line in text.splitlines():
        try:
            fields = json.loads(line)
        except ValueError:
            continue
        if isinstance(fields, dict) and isinstance(fields.get("sequence"), int):
            merged.setdefault(fields["sequence"], {}).update(fields)
    return [merged[sequence] for sequence in sorted(merged)]


def model_accounting(
    rows: list[dict[str, Any]], *, limit: int | None
) -> dict[str, Any]:
    """Return the totals of ``rows``; only forwarded requests count."""

    forwarded = [
        row for row in rows if not row.get("refused") and not row.get("rejected")
    ]
    finished = [row for row in forwarded if row.get("done")]
    by_leg = Counter(row["leg"] for row in forwarded)
    by_class = Counter(row["class"] for row in forwarded)
    by_leg_class: dict[str, dict[str, int]] = {}
    for leg in _LEGS:
        counts = Counter(row["class"] for row in forwarded if row["leg"] == leg)
        if counts:
            by_leg_class[leg] = {
                name: counts[name] for name in _CLASSES if counts[name]
            }
    return {
        "source": f"{BOUNDARY_DIR}/{ROWS_NAME}",
        "forwarded": len(forwarded),
        "refused": sum(1 for row in rows if row.get("refused")),
        "rejected": sum(1 for row in rows if row.get("rejected")),
        "unfinished": len(forwarded) - len(finished),
        "limit": limit,
        "by_leg": {leg: by_leg[leg] for leg in _LEGS},
        "by_class": {name: by_class[name] for name in _CLASSES},
        "by_leg_class": by_leg_class,
        "status_counts": dict(
            sorted(Counter(str(row.get("status")) for row in finished).items())
        ),
        "transport_errors": sum(1 for row in finished if row.get("error")),
    }


def write_model_accounting(run_dir: Path, *, limit: int | None) -> Path:
    """Write ``boundary/model-accounting.json`` and return its path."""

    record = model_accounting(read_model_rows(run_dir), limit=limit)
    return write_json(Path(run_dir) / BOUNDARY_DIR / RECORD_NAME, record)


def read_model_accounting(run_dir: Path) -> dict[str, Any]:
    """Return the totals of a run's rows, or an empty record without rows.

    The cap comes from the written record when there is one; a launcher killed
    before it wrote the record still has its rows.
    """

    if not rows_path(run_dir).is_file():
        return {}
    return model_accounting(read_model_rows(run_dir), limit=_recorded_limit(run_dir))


def _recorded_limit(run_dir: Path) -> int | None:
    try:
        record = json.loads(
            (Path(run_dir) / BOUNDARY_DIR / RECORD_NAME).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None
    limit = record.get("limit") if isinstance(record, dict) else None
    return limit if isinstance(limit, int) else None
