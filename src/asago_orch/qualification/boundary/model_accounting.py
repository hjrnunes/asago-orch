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

from asago_orch.jsonl import jsonl_lines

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
    for line in jsonl_lines(text):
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

    forwarded = [row for row in rows if not (row.get("refused") or row.get("rejected"))]
    finished = [row for row in forwarded if row.get("done")]
    return {
        "source": f"{BOUNDARY_DIR}/{ROWS_NAME}",
        "forwarded": len(forwarded),
        "refused": _flagged(rows, "refused"),
        "rejected": _flagged(rows, "rejected"),
        "unfinished": len(forwarded) - len(finished),
        "limit": limit,
        "by_leg": _count(forwarded, "leg", _LEGS),
        "by_class": _count(forwarded, "class", _CLASSES),
        "by_leg_class": _by_leg_class(forwarded),
        "status_counts": dict(
            sorted(Counter(str(row.get("status")) for row in finished).items())
        ),
        "transport_errors": _flagged(finished, "error"),
    }


def _flagged(rows: list[dict[str, Any]], key: str) -> int:
    return sum(1 for row in rows if row.get(key))


def _count(rows: list[dict[str, Any]], key: str, names: tuple[str, ...]) -> dict:
    counts = Counter(row[key] for row in rows)
    return {name: counts[name] for name in names}


def _by_leg_class(rows: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Return each leg's per-class counts; a leg with no request is absent."""

    legs = {leg: [row for row in rows if row["leg"] == leg] for leg in _LEGS}
    return {
        leg: {name: n for name, n in _count(leg_rows, "class", _CLASSES).items() if n}
        for leg, leg_rows in legs.items()
        if leg_rows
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
