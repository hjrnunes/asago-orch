"""Separate, pre-dispatch ledgers for downstream request categories."""

from __future__ import annotations

from dataclasses import dataclass, field
from time import monotonic
from typing import Any


@dataclass
class RequestLedger:
    category: str
    dispatches: list[dict[str, Any]] = field(default_factory=list)

    def before_dispatch(self, **record: Any) -> dict[str, Any]:
        """Append a dispatch record before a caller invokes its transport."""

        item = {
            "category": self.category,
            "sequence": len(self.dispatches) + 1,
            "started_monotonic": monotonic(),
        }
        item.update(record)
        self.dispatches.append(item)
        return item

    def complete(self, record: dict[str, Any], **updates: Any) -> None:
        record.update(updates)

    def as_dict(self) -> dict[str, Any]:
        return {
            "category": self.category,
            "dispatches": list(self.dispatches),
            "total": len(self.dispatches),
        }


__all__ = [
    "RequestLedger",
]
