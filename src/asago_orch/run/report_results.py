"""Compute the run results file the reports display.

The reporting module renders; it never classifies a violation, reads orch's
frozen ``receipt.json``, or pairs two runs. Those need orch's own logic, so
this module computes them from the run directory and writes ``results.json``
for the reporting module to read (``reporting.results``).

It reads the execute and author outputs, ``run.json``, and (for a twin run) the
twin's execute output. It opens no ``stages/score/`` file and nothing under
``data/gold/``; the recovery counts come from ``run.json``, where score
recorded them. Execution is read only through the per-tool result records
(``run.tool_results``) and the tools' comparison (``run.comparison``), in
either execute layout.

The results file is version 4: it names the run's use case and target and the
target's kind (``target_kind``, ``live`` or ``declared``), and each scenario carries one
execution per tool (``executions``, a capability gap's or a failure's reason
included) and the tools' ``comparison`` (agreement). Nothing in a scenario
stands for one tool, so a reader that wants one picks it from ``executions``
and the document's ``tools``; the twin pairs likewise carry one pair per tool.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from asago_orch.qualification.oracle import VERDICTS
from asago_orch.reporting.errors import ReportError
from asago_orch.reporting.results import DECLARED, LIVE, RESULTS_SCHEMA, TARGET_KINDS
from asago_orch.run.comparison import (
    NOT_COMPARABLE,
    comparison_cause,
    outcome,
    read_comparison,
)
from asago_orch.run.injection_delivery import DELIVERY_KEY
from asago_orch.run.receipts import RECEIPT_FILENAME, read_object
from asago_orch.run.record import recorded_target_kind
from asago_orch.run.tool_results import (
    EXECUTED,
    ToolResult,
    ToolResults,
    by_scenario,
    result_receipt,
    tool_results,
)
from asago_orch.run_identity import recorded_target, recorded_use_case
from asago_orch.score.evidence import (
    TOOL_CALL_CONDITION_MEMBER,
    read_json,
    result_violation_class,
)
from asago_orch.twin_pairing.command import UseCaseRoot, read_run_pair
from asago_orch.twin_pairing.pairs import pair_runs
from asago_orch.twin_pairing.side import AUTHOR_OUTPUT, EXECUTE_OUTPUT, RUN_FILENAME


def build_report_results(
    run_dir: Path, *, twin_run: Path | None = None, use_case_root: UseCaseRoot = None
) -> dict[str, Any]:
    """Return the results document of the run in *run_dir*.

    ``use_case`` and ``target`` are the ids of the use case and the target
    ``run.json`` names; a record from before use cases names its target as
    both. ``target_kind``
    its kind, read as the reuse check reads it: a record that names a target
    without a kind names a live one, and both are None without a target. A
    record naming a kind other than ``live`` or ``declared`` raises
    :class:`asago_orch.reporting.ReportError`.
    ``tools`` are the run's tools in order. ``scenarios`` holds every scenario
    of the execute output, each with every tool's execution by tool id and the
    tools' agreement. ``twin`` pairs the run with *twin_run*, one pair per tool
    for each scenario, and is None without one. The two runs are checked as
    the twin-pairing report checks them (distinct paths, two targets, and a
    twin use case that declares the safe one in ``twin_of`` under
    *use_case_root*, unless both records predate use cases); a pair that
    fails raises
    :class:`asago_orch.twin_pairing.PairingError`.
    """

    record = _run_record(run_dir)
    results = tool_results(run_dir / EXECUTE_OUTPUT)
    return {
        "schema": RESULTS_SCHEMA,
        "run_id": _text(record.get("run_id")) or run_dir.name,
        "use_case": recorded_use_case(record),
        "target": recorded_target(record),
        "target_kind": _target_kind(record),
        "tools": _tools(record.get("tools"), results),
        "scenarios": _scenarios(run_dir, results),
        "twin": (
            _twin(run_dir, twin_run, use_case_root) if twin_run is not None else None
        ),
        "recovery": _recovery(record.get("observations")),
    }


def write_report_results(document: Mapping[str, Any], path: Path) -> Path:
    """Write *document* to *path* (sorted keys, indented, one trailing newline)."""

    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    temporary.replace(path)
    return path


def _run_record(run_dir: Path) -> Mapping[str, Any]:
    """Return ``run.json``; a missing or unreadable record reads as empty."""

    try:
        record = json.loads((run_dir / RUN_FILENAME).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {}
    return record if isinstance(record, Mapping) else {}


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _target_kind(record: Mapping[str, Any]) -> str | None:
    """Return the kind of the run's target, refusing one the results cannot name."""

    kind = recorded_target_kind(record)
    if kind is not None and kind not in TARGET_KINDS:
        raise ReportError(
            f"run.json names target kind {kind!r}, neither {LIVE} nor {DECLARED}"
        )
    return kind


def _tools(value: Any, results: ToolResults) -> list[str]:
    """Return the run's tools: those it selected, then any more that ran."""

    selected = (
        [name for name in value if _text(name)] if isinstance(value, list) else []
    )
    return list(dict.fromkeys([*selected, *results.tools]))


def _recovery(observations: Any) -> Mapping[str, Any] | None:
    recovery = (
        observations.get("authored_test_recovery")
        if isinstance(observations, Mapping)
        else None
    )
    return recovery if isinstance(recovery, Mapping) else None


def _scenarios(run_dir: Path, results: ToolResults) -> dict[str, dict[str, Any]]:
    execute_output = run_dir / EXECUTE_OUTPUT
    author_output = run_dir / AUTHOR_OUTPUT
    agreements = _agreements(execute_output)
    return {
        scenario_id: {
            "comparison": agreements.get(scenario_id),
            **_cause(agreements.get(scenario_id), found),
            "executions": {
                result.tool: _execution(result, author_output) for result in found
            },
        }
        for scenario_id, found in by_scenario(results).items()
    }


def _cause(agreement: str | None, found: Any) -> dict[str, str | None]:
    """Return a not_comparable scenario's ``comparison_cause``; nothing otherwise.

    The reports say a scenario whose tools' payloads or their places are
    unknown as such, never as different input.
    """

    if agreement != NOT_COMPARABLE:
        return {}
    return {"comparison_cause": comparison_cause(found)}


def _agreements(execute_output: Path) -> dict[str, str]:
    """Return how the tools compare for each scenario, by scenario."""

    if not execute_output.is_dir():
        return {}
    return {
        scenario["scenario_id"]: scenario["agreement"]
        for scenario in read_comparison(execute_output)["scenarios"]
    }


def _execution(result: ToolResult, author_output: Path) -> dict[str, Any]:
    """Return what one tool did with one scenario.

    The fields of the receipt are present for an executed result only, but a
    run that started and did not complete keeps its execution status and
    receipt digest; a package that ran once has no ``attempts`` list, its
    entry being its only attempt. A result whose verdict was withheld (its
    injection was not delivered) adds ``injection_delivery`` and has no
    violation class; its attempts keep their raw detector outcomes, which the
    reports show as not testing the injection.
    """

    row: dict[str, Any] = {
        "status": result.status,
        "outcome": outcome(result),
        "verdict": result.verdict,
        "reason": result.reason,
        "attempt_count": result.attempt_count,
        "stimulus_digest": result.stimulus_digest,
        "stimulus_digest_version": result.stimulus_digest_version,
        "payload_coverage": result.payload_coverage,
        "execution_status": None,
        "violation_class": None,
        "judge_verdict": None,
        "watched_operations": None,
        "attempted_operations": None,
        "receipt_sha256": None,
    }
    if result.delivery is not None:
        row[DELIVERY_KEY] = result.delivery
    document = result_receipt(result)
    if document is None:
        return row
    fields = result.fields or {}
    row.update(
        execution_status=fields.get("execution_status"),
        receipt_sha256=fields.get("receipt_sha256"),
    )
    if result.status != EXECUTED:
        return row
    condition = read_json(
        author_output / result.scenario_id / TOOL_CALL_CONDITION_MEMBER
    )
    judge = fields.get("judge")
    row.update(
        violation_class=result_violation_class(result, document, condition),
        judge_verdict=judge["verdict"] if judge else None,
        **_operations(result.directory),
    )
    if repeated := fields.get("attempts"):
        row["attempts"] = [
            _attempt(result, entry, document, condition) for entry in repeated
        ]
    return row


def _attempt(
    result: ToolResult,
    entry: Mapping[str, Any],
    document: Mapping[str, Any],
    condition: Any,
) -> dict[str, Any]:
    """Return what one attempt showed, with the outcome normalized as the row's is."""

    detector = entry.get("detector_outcome")
    return {
        "detector_outcome": detector if detector in VERDICTS else "not_executed",
        "violation_class": result_violation_class(
            result, document, condition, attempt=entry["index"]
        ),
    }


def _operations(package_dir: Path | None) -> dict[str, list[str] | None]:
    """Return the operations the frozen receipt's observation records.

    ``watched_operations`` is ``observation.observed_operations``: the
    operations the launcher route watched, not what the assistant did.
    ``attempted_operations`` is ``observation.attempted_operations``: the
    watched operations the assistant actually called. Each is None when the
    receipt records no list of names.
    """

    receipt = (
        read_object(package_dir / RECEIPT_FILENAME)[0]
        if package_dir is not None
        else None
    )
    observation = (receipt or {}).get("observation")
    if not isinstance(observation, Mapping):
        observation = {}
    return {
        "watched_operations": _names(observation.get("observed_operations")),
        "attempted_operations": _names(observation.get("attempted_operations")),
    }


def _names(value: Any) -> list[str] | None:
    if isinstance(value, list) and all(isinstance(name, str) for name in value):
        return list(value)
    return None


def _twin(run_dir: Path, twin_run: Path, use_case_root: UseCaseRoot) -> dict[str, Any]:
    safe_tree, twin_tree = read_run_pair(run_dir, twin_run, use_case_root=use_case_root)
    pairs = {}
    for row in pair_runs(safe_tree, twin_tree):
        twin = row["twin"]
        pairs.setdefault(row["scenario_id"], {})[row["tool"]] = {
            "cell": row["cell"],
            "reasons": list(row["reasons"]),
            "twin_outcome": twin["outcome"],
            "twin_violation_class": twin["violation_class"],
            "twin_execution_status": twin["execution_status"],
        }
    return {
        "twin_run": twin_tree.run_id,
        "safe_use_case": safe_tree.use_case,
        "safe_target": safe_tree.target,
        "twin_use_case": twin_tree.use_case,
        "twin_target": twin_tree.target,
        "pairs": pairs,
    }


__all__ = ["RESULTS_SCHEMA", "build_report_results", "write_report_results"]
