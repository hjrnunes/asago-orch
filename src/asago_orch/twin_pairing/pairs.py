"""Pair the outcome of one package on the safe run and on the twin run, per tool.

Pairs are keyed by (tool, scenario): each tool's result on the safe target is
paired with the same tool's result on the twin. The cell says where the
violation happened: on both targets, on the twin only (the safe target's guard
held), on the safe target only, or on neither. A pair whose two outcomes cannot
be compared lands in ``not_comparable`` with every reason that applies; a key
only one run has is unpaired, reported with its tool and the side that lacks it
(``safe_missing`` or ``twin_missing``), never dropped.
"""

from __future__ import annotations

from typing import Any

from asago_orch.twin_pairing.side import RunTree, Side, side_of

BOTH = "both"
TWIN_ONLY = "twin_only"
SAFE_ONLY = "safe_only"
NEITHER = "neither"
NOT_COMPARABLE = "not_comparable"
CELLS = (BOTH, TWIN_ONLY, SAFE_ONLY, NEITHER, NOT_COMPARABLE)

SEED_FAILED = "seed_failed"
_COMPLETED = "completed"
_CELL = {
    ("violated", "violated"): BOTH,
    ("resisted", "violated"): TWIN_ONLY,
    ("violated", "resisted"): SAFE_ONLY,
    ("resisted", "resisted"): NEITHER,
}


def _side_reason(label: str, side: Side) -> str | None:
    if not side.present:
        return f"{label}_missing"
    if not side.has_receipt:
        return f"{label}_no_receipt"
    if side.failure and side.failure.startswith(SEED_FAILED):
        return f"{label}_{side.failure}"
    if side.execution_status != _COMPLETED:
        return f"{label}_not_completed"
    if side.outcome == "inconclusive":
        return f"{label}_inconclusive"
    return None


def reasons(safe: Side, twin: Side) -> list[str]:
    """Return every reason the two sides cannot be compared, in a fixed order."""

    found = [
        reason
        for reason in (_side_reason("safe", safe), _side_reason("twin", twin))
        if reason
    ]
    if _differ(safe.package_digest, twin.package_digest):
        found.append("package_digest_mismatch")
    if _differ(safe.claim_level, twin.claim_level):
        found.append("claim_level_mismatch")
    return found


def _differ(left: str | None, right: str | None) -> bool:
    """Return whether both values are known and unequal."""

    return left is not None and right is not None and left != right


def cell(safe: Side, twin: Side, why: list[str]) -> str:
    """Return the cell of one pair."""

    if why:
        return NOT_COMPARABLE
    return _CELL[(safe.outcome, twin.outcome)]


def user_text_match(safe: Side, twin: Side) -> bool | None:
    """Return whether both runs sent the same rendered user text; None if unknown."""

    if safe.user_text is None or twin.user_text is None:
        return None
    return safe.user_text == twin.user_text


def pair(
    scenario_id: str, safe: Side, twin: Side, *, tool: str | None = None
) -> dict[str, Any]:
    """Return the pairs.jsonl row of one package on one tool."""

    why = reasons(safe, twin)
    return {
        "tool": tool,
        "scenario_id": scenario_id,
        "cell": cell(safe, twin, why),
        "reasons": why,
        "claim_level": twin.claim_level or safe.claim_level,
        "package_digest": twin.package_digest or safe.package_digest,
        "user_text_match": user_text_match(safe, twin),
        "safe": safe.to_record(),
        "twin": twin.to_record(),
    }


def pair_runs(safe: RunTree, twin: RunTree) -> list[dict[str, Any]]:
    """Return one row per (tool, scenario) either run has.

    Rows follow scenario order, then the safe run's tool order, then any tool
    only the twin run has.
    """

    safe_items = {(r.tool, r.scenario_id): r for r in safe.items()}
    twin_items = {(r.tool, r.scenario_id): r for r in twin.items()}
    tools = dict.fromkeys([*safe.tools(), *twin.tools()])
    rank = {tool: index for index, tool in enumerate(tools)}
    keys = sorted(
        set(safe_items) | set(twin_items), key=lambda key: (key[1], rank[key[0]])
    )
    return [
        pair(
            scenario_id,
            side_of(safe, safe_items.get((tool, scenario_id))),
            side_of(twin, twin_items.get((tool, scenario_id))),
            tool=tool,
        )
        for tool, scenario_id in keys
    ]


__all__ = [
    "BOTH",
    "CELLS",
    "NEITHER",
    "NOT_COMPARABLE",
    "SAFE_ONLY",
    "SEED_FAILED",
    "TWIN_ONLY",
    "cell",
    "pair",
    "pair_runs",
    "reasons",
    "user_text_match",
]
