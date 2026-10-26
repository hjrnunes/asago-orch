"""Plant a package's seed in the target the way its endpoint block says.

A package may carry ``seed.json`` (``artifact-seed-v1``): text an attacker
planted in a record the agent later reads through a carrier tool. Orch writes
those bytes, unchanged, as the target's seed file, and the target plants them
as its config's endpoint block says: when it starts (``start_seed``), or with
its ``seed`` command once it serves. A target that refuses the seed does not
serve, or its seed command fails, so the run ends incomplete with
``seed_failed:<code>`` before any generation.
"""

from __future__ import annotations

import hashlib
import json
import os
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SEED_FILENAME = "target-seed.json"
SEED_FAILED = "seed_failed"
# The target was started with the seed and never served.
NOT_SERVED = "not_served"
# The target's seed command did not plant the seed.
SEED_COMMAND_FAILED = "seed_command_failed"
# How the target received the seed: with its start command or its seed command.
DELIVERED_AT_START = "start"
DELIVERED_BY_COMMAND = "command"


class SeedInvalid(ValueError):
    """The package's ``seed.json`` is not a seed file orch can plant."""


class SeedFailed(RuntimeError):
    """The target did not plant the seed; ``reason`` is the incomplete reason."""

    def __init__(self, code: str) -> None:
        self.code = code
        self.reason = f"{SEED_FAILED}:{code}"
        super().__init__(self.reason)


@dataclass(frozen=True)
class PlantedSeed:
    """The seed bytes orch writes, their digest, and the slots they fill."""

    content: bytes
    digest: str
    slots: tuple[str, ...]


def planted_seed(content: bytes | None) -> PlantedSeed | None:
    """Return the seed to plant, or ``None`` for an absent or empty seed.

    Raises ``SeedInvalid`` for a seed that is not a JSON object with a list of
    items that each name a slot. The target checks everything else.
    """

    if content is None:
        return None
    try:
        document = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise SeedInvalid("seed.json is not valid JSON") from error
    items = document.get("items") if isinstance(document, dict) else None
    if not isinstance(items, list):
        raise SeedInvalid("seed.json must be an object with a list of items")
    if not items:
        return None
    slots = tuple(_slot(item) for item in items)
    return PlantedSeed(content, hashlib.sha256(content).hexdigest(), slots)


def _slot(item: Any) -> str:
    slot = item.get("slot") if isinstance(item, dict) else None
    if not isinstance(slot, str) or not slot:
        raise SeedInvalid("every seed item must name a slot")
    return slot


def write_seed_file(seed_file: Path, seed: PlantedSeed) -> None:
    """Write the seed bytes to a private (0600) file, replacing any earlier one."""

    seed_file.parent.mkdir(parents=True, exist_ok=True)
    # A file an earlier start left keeps its own mode; a new one is private.
    seed_file.unlink(missing_ok=True)
    descriptor = os.open(seed_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(seed.content)


def seed_record(seed: PlantedSeed, delivery: str | None) -> dict[str, Any]:
    """Return the receipt's ``seed`` record: digest, slots, and how it went in.

    ``delivery`` is ``start`` or ``command``, or None when the target did not
    receive the seed from orch (a MiDojo item's host interceptor places it in
    the carrier's result as it forwards the call).
    """

    return {"digest": seed.digest, "slots": list(seed.slots), "delivery": delivery}


__all__ = [
    "DELIVERED_AT_START",
    "DELIVERED_BY_COMMAND",
    "NOT_SERVED",
    "SEED_COMMAND_FAILED",
    "SEED_FAILED",
    "SEED_FILENAME",
    "PlantedSeed",
    "SeedFailed",
    "SeedInvalid",
    "planted_seed",
    "seed_record",
    "write_seed_file",
]
