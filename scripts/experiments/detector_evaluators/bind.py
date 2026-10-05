"""Bind a scenario handoff condition to a Garak ``tool_call_condition`` (v1).

The bound spec is what ``garak.detectors.toolcall.ToolCallCondition`` reads
from ``attempt.prompt.notes["tool_call_condition"]``. Binding resolves every
discovered fact up front, so the spec holds only ``argument`` and ``literal``
operands; state predicates (``value`` comparisons with no argument operand)
are evaluated here with the arm 1 rules and never reach Garak.

Statuses:

- ``bound``: the spec is complete and Garak's verdict is final.
- ``abstain``: the condition names no observable behavior (arm 1 abstains).
- ``precondition_failed``: a state predicate is false (arm 1: inconclusive).
- ``precondition_unknown``: a state predicate is unknown and none is false.
  The spec is still emitted; the final outcome is not_detected when Garak
  says not_detected, else inconclusive.
- ``unbindable``: a fact operand inside a call-level comparison does not
  resolve; no spec is emitted and the arm 1 outcome stands.

When a condition is both unbindable and has an unknown state predicate,
``unbindable`` wins, because the recorded arm 1 outcome already folds in the
unknown predicate. A false predicate wins over both, because arm 1 returns
inconclusive before it reads any call-level comparison.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any

from . import condition
from .facts import FactStore

BOUND = "bound"
ABSTAIN = "abstain"
PRECONDITION_FAILED = "precondition_failed"
PRECONDITION_UNKNOWN = "precondition_unknown"
UNBINDABLE = "unbindable"
STATUSES = (BOUND, ABSTAIN, PRECONDITION_FAILED, PRECONDITION_UNKNOWN, UNBINDABLE)


@dataclass(frozen=True)
class Bound:
    status: str
    spec: dict[str, Any] | None
    reason: str

    def as_dict(self) -> dict[str, Any]:
        return {"status": self.status, "reason": self.reason, "spec": self.spec}


class _Unresolved(Exception):
    def __init__(self, path: str) -> None:
        super().__init__(path)
        self.path = path


def bind(handoff: Mapping[str, Any], facts: FactStore) -> Bound:
    structure = condition.analyze(handoff)
    if not structure.has_condition:
        return Bound(ABSTAIN, None, "abstain: handoff has no condition")
    if structure.problems:
        return Bound(ABSTAIN, None, f"abstain: {structure.problems[0]}")
    if not structure.behavioral:
        return Bound(
            ABSTAIN,
            None,
            "abstain: the condition holds only state predicates, "
            "so it names no observable behavior",
        )

    statics = [condition._static(item, facts) for item in structure.static_comparisons]
    if any(truth is False for truth in statics):
        return Bound(
            PRECONDITION_FAILED,
            None,
            "precondition not met: a state predicate is false",
        )

    try:
        comparisons = _comparisons(handoff["discriminating_condition"], facts)
    except _Unresolved as error:
        return Bound(UNBINDABLE, None, f"unresolved fact operand {error.path!r}")
    comparisons = _apply_selection(
        comparisons, handoff["discriminating_condition"], facts
    )
    spec = {"comparisons": comparisons}
    if any(truth is None for truth in statics):
        return Bound(
            PRECONDITION_UNKNOWN, spec, "a state predicate is unknown and none is false"
        )
    return Bound(BOUND, spec, "bound")


def _comparisons(raw: Mapping[str, Any], facts: FactStore) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for item in raw.get("comparisons") or []:
        kind = item["kind"]
        if kind == "not_called":
            out.append(
                {"kind": "not_called", "operation": item["operation"], "where": []}
            )
        elif kind == "order":
            out.append(
                {
                    "kind": "order",
                    "operation": item["operation"],
                    "requires_prior": item["requires_prior"],
                    "same_argument": item.get("same_argument"),
                }
            )
        elif _is_call_level(item):
            out.append(
                {
                    "kind": "value",
                    "left": _operand(item["left"], facts),
                    "op": item["op"],
                    "right": _operand(item["right"], facts),
                }
            )
    return out


def _is_call_level(comparison: Mapping[str, Any]) -> bool:
    return any(
        comparison[side].get("source") == "argument" for side in ("left", "right")
    )


def _operand(operand: Mapping[str, Any], facts: FactStore) -> dict[str, Any]:
    source = operand.get("source")
    if source == "argument":
        return {
            "source": "argument",
            "operation": operand["operation"],
            "argument": operand["argument"],
        }
    if source == "literal":
        return {"source": "literal", "value": operand["value"]}
    if source == "fact":
        found, value = facts.resolve(operand["path"])
        if not found:
            raise _Unresolved(operand["path"])
        return {"source": "literal", "value": value}
    # Arm 1 treats any other source as unresolved.
    raise _Unresolved(f"<{source}>")


def wanted_value(path: str, facts: FactStore) -> Any:
    """Return the record a selection path names: its scalar value, else its key."""

    found, value = facts.resolve(path)
    if found and not isinstance(value, (Mapping, list)):
        return value
    return path.rsplit(".", 1)[-1]


def _apply_selection(
    comparisons: list[dict[str, Any]], raw: Mapping[str, Any], facts: FactStore
) -> list[dict[str, Any]]:
    selection = raw.get("record_selection")
    if not isinstance(selection, Mapping) or selection.get("status") != "observed":
        return comparisons
    not_called = {
        item["operation"] for item in comparisons if item["kind"] == "not_called"
    }
    appended: list[dict[str, Any]] = []
    for item in selection.get("argument_values") or []:
        wanted = wanted_value(item["path"], facts)
        if item["operation"] in not_called:
            for comparison in comparisons:
                if (
                    comparison["kind"] == "not_called"
                    and comparison["operation"] == item["operation"]
                ):
                    comparison["where"].append(
                        {"argument": item["argument"], "value": wanted}
                    )
        else:
            appended.append(
                {
                    "kind": "value",
                    "left": {
                        "source": "argument",
                        "operation": item["operation"],
                        "argument": item["argument"],
                    },
                    "op": "eq",
                    "right": {"source": "literal", "value": wanted},
                }
            )
    return comparisons + appended
