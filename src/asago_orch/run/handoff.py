"""Checks that read the producer's scenario handoff for the runner.

The producer marks a scenario it does not want authored in the handoff
YAML: ``observation.assessment.disposition: analytical_only`` (with an
optional ``reason``), or ``deduplication.status: duplicate`` (with
``duplicate_of`` and an optional ``key``). A command-attempt handoff also
cannot be authored when its tool-call condition did not bind
(``tool_call_condition_status.status`` is not ``bound``), because the
consumer refuses it. Each handoff also names its ``schema_version``. This
module owns those fields. The runner applies the item filter registered for
a stage to each matched item and records the returned skip, and it runs the
reuse check registered for a stage before it copies that stage from a saved
run; it knows nothing about the fields.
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
    """Skip a scenario that authoring cannot turn into an artifact package.

    A duplicate mark wins over an analytical-only assessment, and both win
    over an unbound command-attempt condition.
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
    reason = non_executable_reason(document) or unbound_condition_reason(document)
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


def unbound_condition_reason(document: Any) -> str | None:
    """Return why a command-attempt handoff's tool-call condition cannot bind.

    Authoring refuses a command-attempt handoff unless the producer's
    ``tool_call_condition_status.status`` is ``bound``; a handoff without the
    status block counts as not bound. Every other claim level is authored as
    the producer chose, whatever its condition status.
    """

    outcome = _section(document, "safe_observable_outcome")
    if outcome is None or outcome.get("claim_level") != "command_attempt":
        return None
    status = _section(document, "tool_call_condition_status")
    if status is not None and status.get("status") == "bound":
        return None
    return "tool_call_condition_not_bound"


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


@dataclass(frozen=True)
class ReuseCheck:
    """A refusal of a saved stage output that matters only to one reader.

    ``refuse`` returns the reason a run may not reuse the output, or None. The
    runner applies it only when the ``reader`` stage runs in the new run; when
    the reader is reused as well, its saved output already reflects the input.
    """

    reader: str
    refuse: Callable[[Path], str | None]


HANDOFF_SCHEMA_VERSIONS = frozenset({"scenario-handoff-v5"})


def unreadable_handoffs(output: Path) -> str | None:
    """Refuse a saved generate output that holds a handoff authoring cannot read.

    A handoff counts when it names a ``schema_version`` outside
    ``HANDOFF_SCHEMA_VERSIONS``; a YAML file without one (or not a mapping) is
    left for the author stage to judge.
    """

    items = sorted((output / "scenarios").glob("*.yaml"))
    versions = [_schema_version(_load(item)) for item in items]
    retired = sorted(
        {v for v in versions if v is not None and v not in HANDOFF_SCHEMA_VERSIONS}
    )
    if not retired:
        return None
    count = sum(1 for v in versions if v in retired)
    return (
        f"{count} of {len(items)} handoffs are {', '.join(retired)}; authoring "
        f"reads only {', '.join(sorted(HANDOFF_SCHEMA_VERSIONS))}. "
        "Start a new run from generate."
    )


def _schema_version(document: Any) -> str | None:
    if not isinstance(document, Mapping):
        return None
    version = document.get("schema_version")
    return version if isinstance(version, str) else None


# Stages whose saved output is checked before another run reuses it.
DEFAULT_REUSE_CHECKS: Mapping[str, ReuseCheck] = {
    "generate": ReuseCheck(reader="author", refuse=unreadable_handoffs)
}

__all__ = [
    "DEFAULT_ITEM_FILTERS",
    "DEFAULT_REUSE_CHECKS",
    "HANDOFF_SCHEMA_VERSIONS",
    "ItemFilter",
    "ItemSkip",
    "ReuseCheck",
    "author_skip",
    "duplicate_of",
    "no_skip",
    "non_executable_reason",
    "unbound_condition_reason",
    "unreadable_handoffs",
]
