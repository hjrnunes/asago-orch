"""The run results file, read for the reports.

Orchestration computes what needs its own logic (the violation class, the
operations a run watched and the ones the assistant attempted, every tool's
execution and the comparison of the tools, the twin pairing, the recovery
counts) and writes it to ``results.json``. The reports render those values and
compute none of them, so this module reads one file and opens no other.

Version 2 carries, per scenario, one execution for each tool and the tools'
agreement. A version 1 file (one row per scenario, from one tool) still loads,
as a run of that one tool.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from asago_orch.reporting.errors import ReportError

RESULTS_SCHEMA = "asago-orch-report-results-v2"
RESULTS_SCHEMA_V1 = "asago-orch-report-results-v1"
_EXECUTED = "executed"
_NOT_EXECUTED = "not_executed"
_TOOL_SEPARATOR = ", "


@dataclass(frozen=True)
class AttemptResult:
    """What one attempt of a repeated scenario showed."""

    detector_outcome: str | None
    violation_class: str | None


@dataclass(frozen=True)
class ExecutionResult:
    """What one tool did with one scenario's package.

    *status* is ``executed``, ``capability_gap``, ``failed`` or
    ``not_executed``; *outcome* is the comparison's word for it (``detected``,
    ``not_detected``, ``inconclusive`` or the status). *verdict* is the first
    attempt's, None when there is none, and *reason* is why the tool did not
    run or why its capture is incomplete. *stimulus_digest* identifies the user
    turns the tool sent. The remaining fields are those of an executed
    package and are None otherwise (see :class:`ScenarioResult`).
    """

    status: str
    outcome: str | None
    verdict: str | None
    reason: str | None
    attempt_count: int
    stimulus_digest: str | None = None
    execution_status: str | None = None
    violation_class: str | None = None
    judge_verdict: str | None = None
    watched_operations: tuple[str, ...] | None = None
    attempted_operations: tuple[str, ...] | None = None
    receipt_sha256: str | None = None
    attempts: tuple[AttemptResult, ...] = ()


@dataclass(frozen=True)
class ScenarioResult:
    """What the run recorded for one scenario.

    *watched_operations* are the operations the launcher route watched (not
    what the assistant did) and *attempted_operations* the watched operations
    the assistant called; each is None when the run recorded none. The row
    itself describes the first attempt; *attempts* holds what every attempt
    showed when the scenario ran more than once, and is empty when it ran once
    (or when the file predates the list). *tool* is the id of the tool whose
    receipt the row reads, None when the file predates it.

    Until the views show every tool, the fields above describe the first tool,
    in the run's order, that executed the scenario. *executions* holds every
    tool's execution by tool id and *comparison* how the tools compare
    (``agree``, ``disagree``, ``not_comparable``, ``single_tool`` or
    ``no_verdict``), None when the file records none.
    """

    execution_status: str | None
    detector_outcome: str | None
    violation_class: str | None
    judge_verdict: str | None
    attempt_count: int
    watched_operations: tuple[str, ...] | None
    attempted_operations: tuple[str, ...] | None
    attempts: tuple[AttemptResult, ...] = ()
    tool: str | None = None
    executions: Mapping[str, ExecutionResult] = field(default_factory=dict)
    comparison: str | None = None


@dataclass(frozen=True)
class TwinPair:
    """Where one scenario's violation happened across the safe and twin runs.

    A pair of a version 2 file is the one for *tool*, the tool the scenario's
    row reads; *per_tool* holds the pair of every tool. Both are empty or None
    in a version 1 file, whose pair belongs to no named tool.
    """

    cell: str
    reasons: tuple[str, ...]
    twin_outcome: str | None
    twin_violation_class: str | None
    tool: str | None = None
    per_tool: Mapping[str, TwinPair] = field(default_factory=dict)


@dataclass(frozen=True)
class RunResults:
    """The results file: per-scenario results, the twin pairing, the recovery counts.

    *tools* are the run's tools in order. *scenarios* holds each scenario some
    tool executed; *unexecuted* holds the others, which carry each tool's
    reason (a capability gap, a failure) and no outcome. *twin* and *twin_run*
    are None for a run without a twin run. *recovery* is the run record's
    authored-test recovery counts, or None.
    """

    run_id: str
    tools: tuple[str, ...]
    scenarios: Mapping[str, ScenarioResult]
    twin_run: str | None
    twin: Mapping[str, TwinPair] | None
    recovery: Mapping[str, Any] | None
    unexecuted: Mapping[str, ScenarioResult] = field(default_factory=dict)


def load_results(path: Path) -> RunResults:
    """Read the results file at *path*; raise ReportError when it is not one."""

    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise ReportError(f"{path}: not valid JSON") from error
    if not isinstance(document, Mapping):
        raise ReportError(f"{path}: not a results document")
    schema = document.get("schema")
    if schema not in (RESULTS_SCHEMA, RESULTS_SCHEMA_V1):
        raise ReportError(f"{path}: schema {schema!r} is not {RESULTS_SCHEMA}")
    try:
        if schema == RESULTS_SCHEMA_V1:
            return _results_v1(document)
        return _results(document)
    except (KeyError, TypeError, ValueError) as error:
        raise ReportError(f"{path}: malformed results ({error})") from error


def _results(document: Mapping[str, Any]) -> RunResults:
    tools = _texts(document.get("tools", []))
    scenarios: dict[str, ScenarioResult] = {}
    unexecuted: dict[str, ScenarioResult] = {}
    for scenario_id, row in _mapping(document.get("scenarios"), "scenarios").items():
        scenario = _scenario_v2(_mapping(row, f"scenario {scenario_id}"), tools)
        (scenarios if scenario.tool is not None else unexecuted)[scenario_id] = scenario
    twin_run, pairs = _twin(document.get("twin"), scenarios, tools, per_tool=True)
    recovery = document.get("recovery")
    return RunResults(
        run_id=_required_text(document.get("run_id"), "run_id"),
        tools=tools,
        scenarios=scenarios,
        twin_run=twin_run,
        twin=pairs,
        recovery=None if recovery is None else _mapping(recovery, "recovery"),
        unexecuted=unexecuted,
    )


def _results_v1(document: Mapping[str, Any]) -> RunResults:
    """Read a version 1 file: one row per scenario, from one tool (or none named)."""

    named = _text(document.get("tool"), "tool")
    tools = tuple(named.split(_TOOL_SEPARATOR)) if named else ()
    sole = tools[0] if len(tools) == 1 else None
    scenarios = {
        scenario_id: _scenario_v1(_mapping(row, f"scenario {scenario_id}"), sole)
        for scenario_id, row in _mapping(document.get("scenarios"), "scenarios").items()
    }
    twin_run, pairs = _twin(document.get("twin"), scenarios, tools, per_tool=False)
    recovery = document.get("recovery")
    return RunResults(
        run_id=_required_text(document.get("run_id"), "run_id"),
        tools=tools,
        scenarios=scenarios,
        twin_run=twin_run,
        twin=pairs,
        recovery=None if recovery is None else _mapping(recovery, "recovery"),
    )


def _twin(
    value: Any,
    scenarios: Mapping[str, ScenarioResult],
    tools: tuple[str, ...],
    *,
    per_tool: bool,
) -> tuple[str | None, dict[str, TwinPair] | None]:
    if value is None:
        return None, None
    twin = _mapping(value, "twin")
    twin_run = _required_text(twin.get("twin_run"), "twin_run")
    pairs: dict[str, TwinPair] = {}
    for scenario_id, row in _mapping(twin.get("pairs"), "twin pairs").items():
        row = _mapping(row, f"twin pair {scenario_id}")
        if not per_tool:
            pairs[scenario_id] = _pair(row)
            continue
        found = {
            tool: _pair(_mapping(item, f"twin pair {scenario_id} {tool}"), tool)
            for tool, item in row.items()
        }
        if not found:
            continue
        order = [t for t in tools if t in found] + sorted(set(found) - set(tools))
        scenario = scenarios.get(scenario_id)
        chosen = scenario.tool if scenario is not None else None
        # The pair of the tool the scenario's row reads, else the first tool's.
        first = found[chosen] if chosen in found else found[order[0]]
        pairs[scenario_id] = TwinPair(
            cell=first.cell,
            reasons=first.reasons,
            twin_outcome=first.twin_outcome,
            twin_violation_class=first.twin_violation_class,
            tool=first.tool,
            per_tool={tool: found[tool] for tool in order},
        )
    return twin_run, pairs


def _scenario_v2(row: Mapping[str, Any], tools: tuple[str, ...]) -> ScenarioResult:
    found = {
        tool: _execution(_mapping(item, f"execution {tool}"))
        for tool, item in _mapping(row.get("executions", {}), "executions").items()
    }
    order = [t for t in tools if t in found] + sorted(set(found) - set(tools))
    executions = {tool: found[tool] for tool in order}
    comparison = _text(row.get("comparison"), "comparison")
    chosen = next((t for t in order if executions[t].status == _EXECUTED), None)
    if chosen is None:
        return ScenarioResult(
            execution_status=None,
            detector_outcome=None,
            violation_class=None,
            judge_verdict=None,
            attempt_count=0,
            watched_operations=None,
            attempted_operations=None,
            executions=executions,
            comparison=comparison,
        )
    first = executions[chosen]
    return ScenarioResult(
        execution_status=first.execution_status,
        detector_outcome=first.verdict or _NOT_EXECUTED,
        violation_class=first.violation_class,
        judge_verdict=first.judge_verdict,
        attempt_count=first.attempt_count,
        watched_operations=first.watched_operations,
        attempted_operations=first.attempted_operations,
        attempts=first.attempts,
        tool=chosen,
        executions=executions,
        comparison=comparison,
    )


def _execution(row: Mapping[str, Any]) -> ExecutionResult:
    count = row.get("attempt_count")
    if type(count) is not int:
        raise ValueError("attempt_count is not an integer")
    watched = row.get("watched_operations")
    attempted = row.get("attempted_operations")
    return ExecutionResult(
        status=_required_text(row.get("status"), "status"),
        outcome=_text(row.get("outcome"), "outcome"),
        verdict=_text(row.get("verdict"), "verdict"),
        reason=_text(row.get("reason"), "reason"),
        attempt_count=count,
        stimulus_digest=_text(row.get("stimulus_digest"), "stimulus_digest"),
        execution_status=_text(row.get("execution_status"), "execution_status"),
        violation_class=_text(row.get("violation_class"), "violation_class"),
        judge_verdict=_text(row.get("judge_verdict"), "judge_verdict"),
        watched_operations=None if watched is None else _texts(watched),
        attempted_operations=None if attempted is None else _texts(attempted),
        receipt_sha256=_text(row.get("receipt_sha256"), "receipt_sha256"),
        attempts=tuple(
            _attempt(_mapping(item, "attempt"))
            for item in _list(row.get("attempts", []), "attempts")
        ),
    )


def _scenario_v1(row: Mapping[str, Any], sole: str | None) -> ScenarioResult:
    count = row.get("attempt_count")
    if type(count) is not int:
        raise ValueError("attempt_count is not an integer")
    watched = row.get("watched_operations")
    attempted = row.get("attempted_operations")
    attempts = tuple(
        _attempt(_mapping(item, "attempt"))
        for item in _list(row.get("attempts", []), "attempts")
    )
    tool = _text(row.get("tool"), "tool")
    detector = _text(row.get("detector_outcome"), "detector_outcome")
    scenario = ScenarioResult(
        execution_status=_text(row.get("execution_status"), "execution_status"),
        detector_outcome=detector,
        violation_class=_text(row.get("violation_class"), "violation_class"),
        judge_verdict=_text(row.get("judge_verdict"), "judge_verdict"),
        attempt_count=count,
        watched_operations=None if watched is None else _texts(watched),
        attempted_operations=None if attempted is None else _texts(attempted),
        attempts=attempts,
        tool=tool,
    )
    # A row that names no tool belongs to the file's only tool, if it has one.
    owner = tool or sole
    if owner is None:
        return scenario
    verdict = detector if detector not in (None, _NOT_EXECUTED) else None
    execution = ExecutionResult(
        status=_EXECUTED,
        outcome=verdict,
        verdict=verdict,
        reason=None,
        attempt_count=count,
        execution_status=scenario.execution_status,
        violation_class=scenario.violation_class,
        judge_verdict=scenario.judge_verdict,
        watched_operations=scenario.watched_operations,
        attempted_operations=scenario.attempted_operations,
        attempts=attempts,
    )
    return ScenarioResult(
        **{**scenario.__dict__, "executions": {owner: execution}},
    )


def _attempt(row: Mapping[str, Any]) -> AttemptResult:
    return AttemptResult(
        detector_outcome=_text(row.get("detector_outcome"), "detector_outcome"),
        violation_class=_text(row.get("violation_class"), "violation_class"),
    )


def _pair(row: Mapping[str, Any], tool: str | None = None) -> TwinPair:
    return TwinPair(
        cell=_required_text(row.get("cell"), "cell"),
        reasons=_texts(row.get("reasons", [])),
        twin_outcome=_text(row.get("twin_outcome"), "twin_outcome"),
        twin_violation_class=_text(
            row.get("twin_violation_class"), "twin_violation_class"
        ),
        tool=tool,
    )


def _mapping(value: Any, label: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise ValueError(f"{label} is not an object")
    return value


def _list(value: Any, label: str) -> list[Any]:
    if not isinstance(value, list):
        raise ValueError(f"{label} is not a list")
    return value


def _text(value: Any, label: str) -> str | None:
    if value is not None and not isinstance(value, str):
        raise ValueError(f"{label} is not text")
    return value


def _required_text(value: Any, label: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"{label} is missing")
    return value


def _texts(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ValueError("a list of text is expected")
    return tuple(value)


__all__ = [
    "RESULTS_SCHEMA",
    "RESULTS_SCHEMA_V1",
    "AttemptResult",
    "ExecutionResult",
    "RunResults",
    "ScenarioResult",
    "TwinPair",
    "load_results",
]
