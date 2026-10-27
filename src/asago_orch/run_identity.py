"""Read the use case and the target a run document names.

Standard library only, so the run records, the reports and the pairing read
both ids by one rule: the reporting module may import this and nothing else of
the orchestrator.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def recorded_target(document: Mapping[str, Any]) -> str | None:
    """Return the target id a run document names, or None."""

    return _recorded_id(document.get("target"))


def recorded_use_case(document: Mapping[str, Any]) -> str | None:
    """Return the use case id a run document names, or None.

    A record written before use cases names only ``target.id``, the key of a
    bundle that was at once the use case and the target, so it reads as both.
    """

    if "use_case" in document:
        return _recorded_id(document.get("use_case"))
    return recorded_target(document)


def records_use_case(document: Mapping[str, Any]) -> bool:
    """Return whether a run document has a ``use_case`` key at all.

    A record without one was written before use cases existed.
    """

    return "use_case" in document


def _recorded_id(value: Any) -> str | None:
    identifier = value.get("id") if isinstance(value, Mapping) else None
    return identifier if isinstance(identifier, str) and identifier else None


__all__ = ["recorded_target", "recorded_use_case", "records_use_case"]
