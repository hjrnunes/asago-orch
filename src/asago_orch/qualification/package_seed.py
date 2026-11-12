"""Read a package's planted seed: its bytes, its digest and its slots.

A package may carry ``seed.json`` (``artifact-seed-v1``): text an attacker
planted in a record the agent later reads through a carrier tool. A planted
item's tool places those bytes itself, through the host interceptor its probe
runs, so the receipt records the seed's digest and slots with a null
``delivery`` and the target starts plain.

The launcher records a null ``delivery`` because the tool's interceptor
places the seed. Orch does not plant the target's state.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass
from typing import Any


class SeedInvalid(ValueError):
    """The package's ``seed.json`` is not a seed file orch can read."""


@dataclass(frozen=True)
class PlantedSeed:
    """The seed bytes, their digest, and the slots they fill."""

    content: bytes
    digest: str
    slots: tuple[str, ...]


def planted_seed(content: bytes | None) -> PlantedSeed | None:
    """Return the seed a package plants, or ``None`` for an absent or empty seed.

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


def seed_record(seed: PlantedSeed) -> dict[str, Any]:
    """Return the receipt's ``seed`` record: digest, slots, and delivery.

    ``delivery`` is null: the tool's interceptor places the seed as it forwards
    the call, so the target never receives it from orch.
    """

    return {"digest": seed.digest, "slots": list(seed.slots), "delivery": None}


__all__ = [
    "PlantedSeed",
    "SeedInvalid",
    "planted_seed",
    "seed_record",
]
