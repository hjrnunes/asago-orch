"""Item filters that read the producer's scenario handoff before a foreach item.

The producer marks a scenario it does not want authored in the handoff
YAML: ``observation.assessment.disposition: analytical_only`` (with an
optional ``reason``), or ``deduplication.status: duplicate`` (with
``duplicate_of`` and an optional ``key``). This module owns those fields.
The runner applies the filter registered for a stage to each matched item
and records the returned skip; it knows nothing about the fields.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml


@dataclass(frozen=True)
class ItemSkip:
    """Why a foreach item is not run.

    ``reason`` is recorded as the item's ``skip_reason``; ``label`` follows
    ``skipped`` in the stage log line.
    """

    reason: dict[str, Any]
    label: str


ItemFilter = Callable[[Path], ItemSkip | None]


def no_skip(item: Path) -> ItemSkip | None:
    """Run every item."""

    return None


def author_skip(item: Path) -> ItemSkip | None:
    """Skip a scenario the producer marked duplicate or analytical-only.

    A duplicate mark wins over an analytical-only assessment.
    """

    document = _load(item)
    duplicate = duplicate_of(document)
    if duplicate is not None:
        canonical, key = duplicate
        return ItemSkip(
            reason={
                "kind": "not_authored",
                "code": "duplicate",
                "duplicate_of": canonical,
                "deduplication_key": key,
            },
            label=f"not_authored:duplicate:{canonical}",
        )
    reason = non_executable_reason(document)
    if reason is None:
        return None
    return ItemSkip(
        reason={"kind": "not_authored", "code": "non_executable", "reason": reason},
        label=f"not_authored:non_executable:{reason}",
    )


def non_executable_reason(document: Any) -> str | None:
    """Return the producer's reason for an analytical-only scenario."""

    assessment = _section(document, "observation", "assessment")
    if assessment is None or assessment.get("disposition") != "analytical_only":
        return None
    reason = assessment.get("reason")
    return (
        reason.strip() if isinstance(reason, str) and reason.strip() else "unspecified"
    )


def duplicate_of(document: Any) -> tuple[str, dict[str, Any]] | None:
    """Return the canonical scenario id and deduplication key of a duplicate."""

    deduplication = _section(document, "deduplication")
    if deduplication is None or deduplication.get("status") != "duplicate":
        return None
    canonical = deduplication.get("duplicate_of")
    if not isinstance(canonical, str) or not canonical.strip():
        return None
    key = deduplication.get("key")
    return canonical.strip(), dict(key) if isinstance(key, Mapping) else {}


def _load(item: Path) -> Any:
    """Return the parsed handoff, or None when it cannot be read as YAML."""

    try:
        return yaml.safe_load(item.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        return None


def _section(document: Any, *path: str) -> Mapping[str, Any] | None:
    node = document
    for key in path:
        if not isinstance(node, Mapping):
            return None
        node = node.get(key)
    return node if isinstance(node, Mapping) else None


# Stages whose items pass through a handoff filter before they run.
DEFAULT_ITEM_FILTERS: Mapping[str, ItemFilter] = {"author": author_skip}

__all__ = [
    "DEFAULT_ITEM_FILTERS",
    "ItemFilter",
    "ItemSkip",
    "author_skip",
    "duplicate_of",
    "no_skip",
    "non_executable_reason",
]
