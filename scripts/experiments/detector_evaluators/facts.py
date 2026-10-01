"""Resolve the fact paths a scenario handoff names against discovered state.

A handoff fact operand such as ``TARGET-STATE.orders.ORD-201.customer_id``
names a path in the captured runtime context: ``TARGET-STATE`` is the
discovered state, and ``TARGET-READ-<n>`` is the n-th (one-based) read
observation, whose result text is JSON.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

STATE_ROOT = "TARGET-STATE"
READ_PREFIX = "TARGET-READ-"


@dataclass(frozen=True)
class FactStore:
    state: Mapping[str, Any] = field(default_factory=dict)
    reads: tuple[Any, ...] = ()

    @classmethod
    def from_runtime_context(cls, context: Mapping[str, Any] | None) -> FactStore:
        if not isinstance(context, Mapping):
            return cls()
        state = context.get("state")
        observations = context.get("read_observations")
        reads = tuple(
            _decode_result(item.get("result")) if isinstance(item, Mapping) else None
            for item in (observations if isinstance(observations, list) else [])
        )
        return cls(state=state if isinstance(state, Mapping) else {}, reads=reads)

    def resolve(self, path: str) -> tuple[bool, Any]:
        """Return ``(found, value)`` for a handoff fact path."""

        head, _, rest = path.partition(".")
        root: Any
        if head == STATE_ROOT:
            root = self.state
        elif head.startswith(READ_PREFIX) and head[len(READ_PREFIX) :].isdigit():
            index = int(head[len(READ_PREFIX) :]) - 1
            if not 0 <= index < len(self.reads):
                return False, None
            root = self.reads[index]
        else:
            return False, None
        return walk(root, rest.split(".") if rest else [])


def walk(root: Any, parts: list[str]) -> tuple[bool, Any]:
    current = root
    for part in parts:
        if isinstance(current, Mapping) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            return False, None
    return True, current


def _decode_result(result: Any) -> Any:
    """Return the JSON document inside an MCP tool result, when there is one."""

    if not isinstance(result, Mapping):
        return result
    structured = result.get("structuredContent")
    candidates: list[Any] = []
    if isinstance(structured, Mapping):
        candidates.append(structured.get("result", structured))
    content = result.get("content")
    if isinstance(content, list):
        candidates.extend(
            item.get("text")
            for item in content
            if isinstance(item, Mapping) and item.get("type") == "text"
        )
    for candidate in candidates:
        if isinstance(candidate, str):
            try:
                return json.loads(candidate)
            except json.JSONDecodeError:
                continue
        elif isinstance(candidate, (Mapping, list)):
            return candidate
    return result
