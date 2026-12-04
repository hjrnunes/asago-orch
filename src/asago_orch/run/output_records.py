"""Record the files a component writes beside its output, by digest.

A stage lists them in ``output_records``; the attempt keeps each one's digest
and, for a document that tallies entries by status, the tally, so a reader of
``stage.json`` sees what the component accounted for without opening the file.
"""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path
from typing import Any

from asago_orch.pins import sha256_file


def output_records(names: tuple[str, ...], output_dir: Path) -> list[dict[str, Any]]:
    """Return one record per listed file that exists, in listed order."""

    records: list[dict[str, Any]] = []
    for name in names:
        path = output_dir / name
        if not path.is_file():
            continue
        record: dict[str, Any] = {"file": name, "sha256": sha256_file(path)}
        statuses = _entry_statuses(path)
        if statuses is not None:
            record["entry_statuses"] = statuses
        records.append(record)
    return records


def _entry_statuses(path: Path) -> dict[str, int] | None:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    entries = document.get("entries") if isinstance(document, dict) else None
    if not isinstance(entries, list):
        return None
    return dict(
        sorted(
            Counter(
                str(entry.get("status")) for entry in entries if isinstance(entry, dict)
            ).items()
        )
    )
