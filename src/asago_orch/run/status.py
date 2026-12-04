"""Stage status, reuse, loop-guard, run-outcome, and exit-code policy."""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from typing import Any

from asago_orch.config import ConfigError
from asago_orch.gold_guard import GoldGuardError, GoldLeakError

# Statuses whose attempts count toward the loop guard.
LOOP_GUARD_STATUSES = frozenset({"failed", "partial"})
# Statuses whose outputs a downstream stage may read in the same run.
READABLE_STATUSES = frozenset({"succeeded", "partial", "reused"})
# Statuses that stop the rest of a range unless the run keeps going.
STOPPING_STATUSES = frozenset({"failed", "blocked"})
# Failure kinds that mean the stage never ran rather than ran and failed.
BLOCKING_FAILURE_KINDS = frozenset({"gold_leak", "missing_runner"})
# Failure kinds that a component reports as a typed domain outcome: it ran and
# refused its input on purpose, so the stage is blocked and its successors do
# not start. Anything else the component does wrong stays a failure.
DOMAIN_STOP_KINDS = frozenset(
    {
        "analysis_inadequate",
        "analysis_blocked",
        "analysis_refused",
        "nothing_to_realise",
    }
)
# Failure kinds that leave a stage partial while at least one item succeeded:
# some items failed, or every item succeeded and the finalize command failed.
PARTIAL_FAILURE_KINDS = frozenset({"item_failures", "finalize_failed"})
# Failure kinds `blocked_kind` returns; each makes `plan` exit with 1.
PLAN_ERROR_KINDS = frozenset({"config", "gold_leak", "gold_guard", "dependency"})

# `run` exit codes. 2 stays free because argparse uses it for usage errors.
EXIT_SUCCEEDED = 0
EXIT_FAILED = 1
EXIT_PARTIAL = 3


CAPABILITY_GAP = "capability_gap"
# The failure kind of an execute stage whose items did not complete. Execute
# measures every package, so a run is only usable when all of them completed:
# this kind fails the stage outright, unlike a foreach stage's
# ``item_failures``, and the downstream stages do not start.
ITEM_RUN_FAILED = "item_run_failed"


def is_capability_gap(item: Mapping[str, Any]) -> bool:
    """Return whether a tool cannot express the item's package.

    A gap is neither a success nor a failure: no stage status, failure
    signature, or loop-guard count follows from it.
    """

    return item.get("kind") == CAPABILITY_GAP


def item_counts(items: Sequence[Mapping[str, Any]]) -> dict[str, int] | None:
    """Return the executed, gap, and failed item counts, or None without a gap.

    A stage without gap items keeps the record it always had.
    """

    if not any(is_capability_gap(item) for item in items):
        return None
    return _split(items)


def item_counts_by_tool(
    items: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, int]]:
    """Return the executed, gap, and failed counts per tool, in first-seen order.

    Empty unless the items name more than one tool: a single-tool stage has
    nothing to split. Items without a tool are left out.
    """

    by_tool: dict[str, list[Mapping[str, Any]]] = {}
    for item in items:
        tool = item.get("tool")
        if isinstance(tool, str):
            by_tool.setdefault(tool, []).append(item)
    if len(by_tool) < 2:
        return {}
    return {tool: _split(group) for tool, group in by_tool.items()}


def item_tally(items: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Return the item total and the executed, gap, failed and skipped counts.

    Unlike :func:`item_counts` it always counts, for a reader of any stage.
    """

    split = _split(items)
    return {
        "items": len(items),
        **split,
        "skipped": len(items) - sum(split.values()),
    }


def _split(items: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    gaps = sum(is_capability_gap(item) for item in items)
    executed = sum(item_succeeded(item) for item in items)
    skipped = sum(item.get("status") == "skipped" for item in items)
    return {
        "executed": executed,
        CAPABILITY_GAP: gaps,
        "failed": len(items) - executed - gaps - skipped,
    }


def item_succeeded(item: Mapping[str, Any]) -> bool:
    """Return whether one recorded stage item produced its output.

    Execute items carry ``executed`` (a readable receipt exists) because a
    launcher exit code of 1 still accompanies a valid measurement; foreach
    items succeed on exit code 0.
    """

    if "executed" in item:
        return item.get("executed") is True
    return item.get("exit_code") == 0


def attempt_status(
    failure: Mapping[str, Any] | None,
    exit_code: int | None,
    items: Sequence[Mapping[str, Any]],
    interrupted: bool,
) -> str:
    """Return the status of a stage attempt from how its body ended."""

    if interrupted:
        return "interrupted"
    kind = (failure or {}).get("kind")
    if kind in BLOCKING_FAILURE_KINDS or kind in DOMAIN_STOP_KINDS:
        return "blocked"
    if failure is None and exit_code in (None, 0):
        return "succeeded"
    if kind in PARTIAL_FAILURE_KINDS and any(item_succeeded(item) for item in items):
        return "partial"
    return "failed"


def blocked_kind(exc: Exception) -> str:
    """Return the failure kind for an error raised before a stage starts.

    The runner catches configuration and run-record errors here; anything
    that is not a configuration error is a missing or unreadable dependency.
    """

    if isinstance(exc, GoldLeakError):
        return "gold_leak"
    if isinstance(exc, GoldGuardError):
        return "gold_guard"
    if isinstance(exc, ConfigError):
        return "config"
    return "dependency"


def loop_guard_signature(
    status: str,
    failure: Mapping[str, Any] | None,
    exit_code: int | None,
    signature: dict[str, Any] | None,
) -> dict[str, Any] | None:
    """Return the loop-guard signature, deriving one for an unsigned failure."""

    if status == "failed" and failure is not None and signature is None:
        return {"kind": failure.get("kind"), "exit_code": exit_code}
    return signature


def is_reusable_stage(document: Mapping[str, Any]) -> bool:
    """Return whether a saved ``stage.json`` document may be reused.

    A ``failed`` record with ``item_failures`` and a successful item is a
    partial stage: its readable items may be reused.
    """

    status = document.get("status")
    if status in READABLE_STATUSES:
        return True
    if status != "failed":
        return False
    failure = document.get("failure")
    if not isinstance(failure, Mapping) or failure.get("kind") != "item_failures":
        return False
    items = document.get("items")
    return isinstance(items, list) and any(
        isinstance(item, Mapping) and item_succeeded(item) for item in items
    )


def run_outcome(*, failed: bool, blocked: bool, partial: bool, dry_run: bool) -> str:
    """Return the outcome of a finished stage range."""

    if failed:
        return "failed"
    if blocked or partial or dry_run:
        return "partial"
    return "succeeded"


def run_exit_code(result) -> int:
    """Map a run result to the documented ``asago-orch run`` exit code."""

    if result.failed or result.blocked:
        return EXIT_FAILED
    if result.partial:
        return EXIT_PARTIAL
    return EXIT_SUCCEEDED


def plan_exit_code(outcomes: Iterable[Any]) -> int:
    """Return 1 when an error blocked a planned stage, else 0.

    A missing in-process runner is not an error in the configuration, so it
    leaves the exit code at 0.
    """

    return int(
        any(
            outcome.status == "blocked"
            and (outcome.failure or {}).get("kind") in PLAN_ERROR_KINDS
            for outcome in outcomes
        )
    )
