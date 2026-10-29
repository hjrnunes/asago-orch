"""Read what one run recorded for one package on one tool.

Everything comes from the run's execute output, read through the per-tool
result records (``run.tool_results``), its author output and its ``run.json``.
Nothing here opens a score document or a gold file.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asago_orch.beyond_gold.execution import classify, rendered_user_text
from asago_orch.run.execution_receipt import first_attempt
from asago_orch.run.injection_delivery import DELIVERY_KEY
from asago_orch.run.receipts import RECEIPT_FILENAME, read_object
from asago_orch.run.tool_results import (
    EXECUTED,
    FAILED,
    ToolResult,
    ToolResults,
    model_attempt,
    result_receipt,
    tool_results,
)
from asago_orch.run_identity import (
    recorded_target,
    recorded_use_case,
    records_use_case,
)
from asago_orch.score.evidence import (
    TOOL_CALL_CONDITION_MEMBER,
    result_violation_class,
)
from asago_orch.twin_pairing.errors import PairingError

RUN_FILENAME = "run.json"
EXECUTE_OUTPUT = Path("stages/execute/output")
AUTHOR_OUTPUT = Path("stages/author/output")
NOT_RUN = "not_run"


@dataclass(frozen=True)
class RunTree:
    """One run directory, read for the pairing.

    *use_case* and *target* are the ids ``run.json`` names; a record from
    before use cases names its target as both, and *legacy* says it is one
    (it has no ``use_case`` key).
    """

    path: Path
    run_id: str
    target: str | None
    use_case: str | None = None
    legacy: bool = True

    @property
    def execute_output(self) -> Path:
        return self.path / EXECUTE_OUTPUT

    @property
    def author_output(self) -> Path:
        return self.path / AUTHOR_OUTPUT

    def items(self) -> tuple[ToolResult, ...]:
        """Return the run's per-tool results, by scenario then manifest tool order.

        Read once per tree: every side of the pairing reads the same records.
        """

        rank = {tool: index for index, tool in enumerate(self.tools())}
        return tuple(
            sorted(
                self._results,
                key=lambda result: (result.scenario_id, rank[result.tool]),
            )
        )

    def tools(self) -> tuple[str, ...]:
        """Return the run's tools: the manifest's order, else the old layout's tool."""

        return self._results.tools

    @functools.cached_property
    def _results(self) -> ToolResults:
        try:
            return tool_results(self.execute_output)
        except ValueError as error:  # an execute manifest that is not valid
            raise PairingError(f"{self.run_id}: {error}") from error

    def result(self, scenario_id: str, tool: str) -> ToolResult | None:
        """Return the result of ``tool`` on ``scenario_id``, or None."""

        return next(
            (
                found
                for found in self.items()
                if found.scenario_id == scenario_id and found.tool == tool
            ),
            None,
        )


def read_run_tree(path: Path) -> RunTree:
    """Read ``run.json`` and check that the run has an execute output."""

    document = _read_object(path / RUN_FILENAME, f"{path.name}: run.json")
    if not (path / EXECUTE_OUTPUT).is_dir():
        raise PairingError(f"{path.name}: no execute output at {EXECUTE_OUTPUT}")
    return RunTree(
        path=path,
        run_id=str(document.get("run_id") or path.name),
        target=recorded_target(document),
        use_case=recorded_use_case(document),
        legacy=not records_use_case(document),
    )


def _read_object(path: Path, label: str) -> dict[str, Any]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise PairingError(f"{label} is unreadable: {type(error).__name__}") from error
    if not isinstance(document, dict):
        raise PairingError(f"{label} is not a JSON object")
    return document


@dataclass(frozen=True)
class Side:
    """What one run recorded for one package."""

    present: bool = False
    has_receipt: bool = False
    execution_status: str | None = None
    failure: str | None = None
    package_digest: str | None = None
    claim_level: str | None = None
    model_attempt: str = "not_executed"
    judge_verdict: str | None = None
    violation_class: str | None = None
    receipt_sha256: str | None = None
    user_text: str | None = None
    # A withheld verdict's delivery (``run.injection_delivery``), else None.
    delivery: str | None = None

    @property
    def outcome(self) -> str:
        """Return violated, resisted, inconclusive, or not_run.

        A withheld verdict is inconclusive whatever the judge said.
        """

        if not self.has_receipt:
            return NOT_RUN
        return classify(
            {
                "execution_status": self.execution_status,
                "claim_level": self.claim_level,
                "judge": {"verdict": self.judge_verdict},
                "model_attempt": self.model_attempt,
                DELIVERY_KEY: self.delivery,
            }
        )

    def to_record(self) -> dict[str, Any]:
        delivery = {DELIVERY_KEY: self.delivery} if self.delivery is not None else {}
        return {
            **delivery,
            "outcome": self.outcome,
            "execution_status": self.execution_status,
            "failure": self.failure,
            "model_attempt": self.model_attempt,
            "judge_verdict": self.judge_verdict,
            "violation_class": self.violation_class,
            "receipt_sha256": self.receipt_sha256,
        }


def read_side(tree: RunTree, scenario_id: str, tool: str) -> Side:
    """Return the side of ``tool`` on ``scenario_id`` in ``tree``.

    Absent when the run has no such item. An item that did not execute (a
    capability gap, a failure, an item never reached) is present without a
    receipt. A failed item's failure is its result's reason, never blank and
    the one the comparison gives; any other item's is the launcher's runtime
    failure when it recorded one, else the record's reason. A run that started
    and did not complete keeps its receipt and execution status, but no
    detector or judge verdict and no violation class: its model attempt is
    ``failed``. A completed run's model attempt is its normalized verdict.
    """

    return side_of(tree, tree.result(scenario_id, tool))


def side_of(tree: RunTree, result: ToolResult | None) -> Side:
    """Return the side one result gives; absent without a result."""

    if result is None:
        return Side()
    package_dir = result.directory
    document = result_receipt(result)
    if document is None or package_dir is None:
        if result.status == FAILED:
            # The result's reason is never blank and follows the per-tool
            # order, so the pairing and the comparison name the same reason.
            failure = result.reason
        else:
            failure = (
                _runtime_failure(package_dir) if package_dir is not None else None
            ) or result.reason
        return Side(present=True, failure=failure)
    fields = result.fields or {}
    attempt = first_attempt(document)
    outcome = attempt.get("result")
    claim_level = outcome.get("claim_level") if isinstance(outcome, Mapping) else None
    # Only a run that completed has a verdict: a failed run's receipt may hold
    # a detector outcome, a judge verdict and calls, none of them a result.
    completed = result.status == EXECUTED
    judge = fields.get("judge") if completed else None
    return Side(
        present=True,
        has_receipt=True,
        execution_status=fields.get("execution_status"),
        failure=(
            result.reason
            if result.status == FAILED
            else fields.get("incomplete_reason") or _runtime_failure(package_dir)
        ),
        package_digest=fields.get("package_digest"),
        claim_level=claim_level if isinstance(claim_level, str) else None,
        model_attempt=model_attempt(result),
        judge_verdict=judge["verdict"] if judge else None,
        violation_class=result_violation_class(
            result, document, _condition(tree, result.scenario_id)
        ),
        delivery=result.delivery,
        receipt_sha256=fields.get("receipt_sha256"),
        user_text=rendered_user_text(
            {"receipt_path": str(package_dir / RECEIPT_FILENAME)}
        ),
    )


def _runtime_failure(package_dir: Path) -> str | None:
    receipt, _ = read_object(package_dir / RECEIPT_FILENAME)
    failure = (receipt or {}).get("runtime_failure")
    return failure if isinstance(failure, str) and failure.strip() else None


def _condition(tree: RunTree, scenario_id: str) -> Any:
    path = tree.author_output / scenario_id / TOOL_CALL_CONDITION_MEMBER
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
