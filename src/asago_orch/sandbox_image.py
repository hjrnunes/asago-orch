"""Compare a tool's sandbox image record with its pin, without running docker.

``scripts/setup-<tool>-image.sh`` builds the image named by ``tools.<id>.image``
and writes ``image.json`` beside the tool's checkout. Doctor reports the image
as built when that record names the pinned tag and revision; the execute
preflight checks the recorded image ID against docker itself.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asago_orch.config import ToolImage

# The keys every record holds; the setup script writes them all.
RECORD_KEYS = (
    "tag",
    "image_id",
    "revision",
    "dockerfile",
    "built_at",
    "docker_version",
)


@dataclass(frozen=True)
class ImageCheck:
    """The record when it matches the pin, or why the image counts as missing."""

    record: Mapping[str, Any] | None
    problem: str | None

    @property
    def built(self) -> bool:
        return self.problem is None


def check_image_record(pin: ToolImage, record_path: Path) -> ImageCheck:
    """Return whether ``record_path`` records an image built for ``pin``."""

    if not record_path.is_file():
        return ImageCheck(None, f"no record at {record_path}")
    try:
        record = json.loads(record_path.read_text(encoding="utf-8"))
    # ValueError covers a malformed document and an integer past Python's
    # digit limit; RecursionError a document nested too deep.
    except (OSError, ValueError, RecursionError) as error:
        return ImageCheck(None, f"unreadable record {record_path}: {error}")
    if not isinstance(record, dict):
        return ImageCheck(None, f"record {record_path} is not a JSON object")
    absent = [
        key
        for key in RECORD_KEYS
        if not isinstance(record.get(key), str) or not record[key].strip()
    ]
    if absent:
        return ImageCheck(
            None,
            f"record {record_path} lacks a non-empty string {', '.join(absent)}",
        )
    pinned_values = (
        ("tag", pin.tag),
        ("revision", pin.revision),
        ("dockerfile", pin.dockerfile),
    )
    for key, pinned in pinned_values:
        if record[key] != pinned:
            return ImageCheck(
                None, f"record {record_path} has {key} {record[key]}, pinned {pinned}"
            )
    return ImageCheck(record, None)


def write_image_record(record_path: Path, record: Mapping[str, str]) -> None:
    """Write ``record`` to ``record_path`` atomically.

    A temporary file in the same directory is replaced into place, so a reader
    sees the old record or the new one, never part of one; it is removed when
    the write fails.
    """

    handle = tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        dir=record_path.parent,
        prefix=f".{record_path.name}.",
        suffix=".tmp",
        delete=False,
    )
    try:
        with handle:
            json.dump(dict(record), handle, indent=2)
            handle.write("\n")
        os.replace(handle.name, record_path)
    except BaseException:
        Path(handle.name).unlink(missing_ok=True)
        raise


__all__ = ["ImageCheck", "RECORD_KEYS", "check_image_record", "write_image_record"]
