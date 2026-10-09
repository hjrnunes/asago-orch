"""Private record files under one package's run directory."""

from __future__ import annotations

import json
import os
from collections.abc import Iterable
from pathlib import Path
from typing import Any

BOUNDARY_DIR = "boundary"


def write_private_text(path: Path, text: str) -> Path:
    """Write ``text`` to ``path`` with owner-only permissions."""

    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "w", encoding="utf-8") as handle:
        handle.write(text)
    return path


def append_private_line(path: Path, line: str) -> None:
    """Append one line to ``path``, creating it with owner-only permissions."""

    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    with os.fdopen(descriptor, "a", encoding="utf-8") as handle:
        handle.write(f"{line}\n")


def write_json(path: Path, value: Any) -> Path:
    return write_private_text(path, json.dumps(value, indent=2, sort_keys=True) + "\n")


def write_jsonl(path: Path, items: Iterable[Any]) -> Path:
    lines = [json.dumps(item, sort_keys=True, ensure_ascii=False) for item in items]
    return write_private_text(path, "".join(f"{line}\n" for line in lines))
