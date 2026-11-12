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
    """Return the use case id a run document names, or None."""

    return _recorded_id(document.get("use_case"))


def _recorded_id(value: Any) -> str | None:
    identifier = value.get("id") if isinstance(value, Mapping) else None
    return identifier if isinstance(identifier, str) and identifier else None


__all__ = ["recorded_target", "recorded_use_case"]
