"""The run results file, read for the reports.

Orchestration computes what needs its own logic (the violation class, the
operations a run watched and the ones the assistant attempted, every tool's
execution and the comparison of the tools, the twin pairing, the recovery
counts) and writes it to ``results.json``. The reports render those values and
compute none of them, so this module reads one file and opens no other.

The file carries, per scenario, one execution for each tool and the tools'
agreement, the kind of the run's target (``live`` or ``declared``) beside its
id, and the run's use case and the use case and target of each run of a twin
pairing. Nothing here stands for a scenario's single result: a scenario is its
tools' executions and their agreement, and no reader picks one tool's verdict
as the scenario's.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from asago_orch.reporting.errors import ReportError

RESULTS_SCHEMA = "asago-orch-report-results-v1"
# The kinds of target a file names.
LIVE = "live"
DECLARED = "declared"
TARGET_KINDS = (LIVE, DECLARED)
EXECUTED = "executed"
FAILED = "failed"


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
    run or why its capture is incomplete. *stimulus_digest* identifies what
    the tool sent, by the rule of *stimulus_digest_version*, and
    *payload_coverage* says whether the planted payloads it covers are
    ``known`` or ``unknown``; the digest is None when the coverage is
    ``unknown`` or the first attempt sent no turn, and it then covers no
    input. The remaining fields are
    those of an executed package and are None otherwise: *watched_operations*
    are the operations the launcher route watched (not what the assistant
    did) and *attempted_operations* the watched ones the assistant called, each None
    when the run recorded none. *attempts* holds what every attempt showed
    when the package ran more than once and the run completed, and is empty
    when it ran once or its run did not complete. *injection_delivery* is set
    (``not_delivered`` or ``delivery_contradictory``) when orchestration
    withheld the verdict because the injection was not delivered: the verdict
    is then ``inconclusive``, and the attempts' outcomes are raw detector
    evidence that tested nothing about the injection.
    """

    status: str
    outcome: str | None
    verdict: str | None
    reason: str | None
    attempt_count: int
    stimulus_digest: str | None = None
    stimulus_digest_version: int | None = None
    payload_coverage: str | None = None
    execution_status: str | None = None
    violation_class: str | None = None
    judge_verdict: str | None = None
    watched_operations: tuple[str, ...] | None = None
    attempted_operations: tuple[str, ...] | None = None
    receipt_sha256: str | None = None
    attempts: tuple[AttemptResult, ...] = ()
    injection_delivery: str | None = None


@dataclass(frozen=True)
class ScenarioResult:
    """What the run recorded for one scenario: every tool's execution.

    *executions* holds each tool's execution by tool id, in the run's tool
    order, and *comparison* how the tools compare (``agree``, ``disagree``,
    ``not_comparable``, ``single_tool`` or ``no_verdict``), None when the file
    records none. *comparison_cause* names which check made a
    ``not_comparable`` scenario so (``digest_versions``,
    ``payloads_unknown``, ``slots_unknown`` or ``different_input``); every
    ``not_comparable`` row names one, and any other row names none.
    """

    executions: Mapping[str, ExecutionResult] = field(default_factory=dict)
    comparison: str | None = None
    comparison_cause: str | None = None

    @property
    def executed(self) -> dict[str, ExecutionResult]:
        """The executions of the tools that ran the scenario, by tool id."""

        return {
            tool: execution
            for tool, execution in self.executions.items()
            if execution.status == EXECUTED
        }

    @property
    def ran(self) -> dict[str, ExecutionResult]:
        """The executions of the tools that started the scenario, by tool id.

        Those that executed it, and those whose run failed after an attempt.
        """

        return {
            tool: execution
            for tool, execution in self.executions.items()
            if execution.status == EXECUTED
            or execution.status == FAILED
            and execution.attempt_count > 0
        }


@dataclass(frozen=True)
class TwinPair:
    """Where one tool's violation of one scenario happened across the two runs.

    *cell* is ``both``, ``twin_only``, ``safe_only``, ``neither`` or
    ``not_comparable``; a test discriminates when it is ``twin_only``.
    """

    cell: str
    reasons: tuple[str, ...]
    twin_outcome: str | None
    twin_violation_class: str | None


@dataclass(frozen=True)
class RunResults:
    """The results file: per-scenario results, the twin pairing, the recovery counts.

    *tools* are the run's tools in order. *scenarios* holds each scenario some
    tool executed; *unexecuted* holds the others, which carry each tool's
    reason (a capability gap, a failure) and no outcome. *twin* maps a scenario
    to its pair per tool; it and *twin_run* are None for a run without a twin
    run. *recovery* is the run record's authored-test recovery counts, or None.
    *target* is the id of the run's target, None when the file names none, and
    *target_kind* its kind (``live`` or ``declared``), None only for a run
    without a target. *use_case* is the id of the run's use case, None when
    the file names none. *twin_use_case* and *twin_target* are the twin run's,
    None without a twin run or when the file names none.
    """

    run_id: str
    tools: tuple[str, ...]
    scenarios: Mapping[str, ScenarioResult]
    twin_run: str | None
    twin: Mapping[str, Mapping[str, TwinPair]] | None
    recovery: Mapping[str, Any] | None
    unexecuted: Mapping[str, ScenarioResult] = field(default_factory=dict)
    target: str | None = None
    target_kind: str | None = LIVE
    use_case: str | None = None
    twin_use_case: str | None = None
    twin_target: str | None = None

    def result(self, scenario_id: str) -> ScenarioResult | None:
        """Return what the run recorded for *scenario_id*, executed or not."""

        found = self.scenarios.get(scenario_id)
        return found if found is not None else self.unexecuted.get(scenario_id)


def load_results(path: Path) -> RunResults:
    """Read the results file at *path*; raise ReportError when it is not one."""

    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise ReportError(f"{path}: not valid JSON") from error
    if not isinstance(document, Mapping):
        raise ReportError(f"{path}: not a results document")
    schema = document.get("schema")
    if schema != RESULTS_SCHEMA:
        raise ReportError(f"{path}: schema {schema!r} is not {RESULTS_SCHEMA}")
    try:
        return _results(document)
    except (KeyError, TypeError, ValueError) as error:
        raise ReportError(f"{path}: malformed results ({error})") from error


def _results(document: Mapping[str, Any]) -> RunResults:
    """Read the file: one execution per tool for each scenario."""

    tools = _texts(document["tools"])
    scenarios: dict[str, ScenarioResult] = {}
    unexecuted: dict[str, ScenarioResult] = {}
    for scenario_id, row in _mapping(document.get("scenarios"), "scenarios").items():
        scenario = _scenario(_mapping(row, f"scenario {scenario_id}"), tools)
        (scenarios if scenario.executed else unexecuted)[scenario_id] = scenario
    twin_run, pairs = _twin(document.get("twin"), tools)
    twin = document.get("twin")
    recovery = document.get("recovery")
    return RunResults(
        run_id=_required_text(document.get("run_id"), "run_id"),
        tools=tools,
        scenarios=scenarios,
        twin_run=twin_run,
        twin=pairs,
        recovery=None if recovery is None else _mapping(recovery, "recovery"),
        unexecuted=unexecuted,
        use_case=_text(document.get("use_case"), "use_case"),
        twin_use_case=_text(_twin_field(twin, "twin_use_case"), "twin_use_case"),
        twin_target=_text(_twin_field(twin, "twin_target"), "twin_target"),
        **_target(document),
    )


def _twin_field(twin: Any, key: str) -> Any:
    return twin.get(key) if isinstance(twin, Mapping) else None


def _target(document: Mapping[str, Any]) -> dict[str, str | None]:
    """Return the run's target id and kind.

    A file names a kind of :data:`TARGET_KINDS` exactly when it names a
    target.
    """

    target = _text(document.get("target"), "target")
    kind = _text(document.get("target_kind"), "target_kind")
    if (target is None) != (kind is None):
        raise ValueError("target and target_kind are not both named or both null")
    if kind is not None and kind not in TARGET_KINDS:
        raise ValueError(f"target_kind {kind!r} is neither {LIVE} nor {DECLARED}")
    return {"target": target, "target_kind": kind}


def _twin(
    value: Any, tools: tuple[str, ...]
) -> tuple[str | None, dict[str, dict[str, TwinPair]] | None]:
    """Read the twin section: each scenario's pair per tool."""

    if value is None:
        return None, None
    twin = _mapping(value, "twin")
    twin_run = _required_text(twin.get("twin_run"), "twin_run")
    pairs: dict[str, dict[str, TwinPair]] = {}
    for scenario_id, row in _mapping(twin.get("pairs"), "twin pairs").items():
        found = {
            tool: _pair(_mapping(item, f"twin pair {scenario_id} {tool}"))
            for tool, item in _mapping(row, f"twin pair {scenario_id}").items()
        }
        if found:
            pairs[scenario_id] = {tool: found[tool] for tool in _order(found, tools)}
    return twin_run, pairs


def _order(found: Mapping[str, Any], tools: tuple[str, ...]) -> list[str]:
    """Return the tools of *found*: the run's order, then any other by name."""

    return [t for t in tools if t in found] + sorted(set(found) - set(tools))


def _scenario(row: Mapping[str, Any], tools: tuple[str, ...]) -> ScenarioResult:
    found = {
        tool: _execution(_mapping(item, f"execution {tool}"))
        for tool, item in _mapping(row["executions"], "executions").items()
    }
    return ScenarioResult(
        executions={tool: found[tool] for tool in _order(found, tools)},
        comparison=_text(row.get("comparison"), "comparison"),
        comparison_cause=_text(row.get("comparison_cause"), "comparison_cause"),
    )


def _execution(row: Mapping[str, Any]) -> ExecutionResult:
    return ExecutionResult(
        status=_required_text(row.get("status"), "status"),
        outcome=_text(row.get("outcome"), "outcome"),
        verdict=_text(row.get("verdict"), "verdict"),
        reason=_text(row.get("reason"), "reason"),
        stimulus_digest=_text(row.get("stimulus_digest"), "stimulus_digest"),
        stimulus_digest_version=_version(row.get("stimulus_digest_version")),
        payload_coverage=_text(row.get("payload_coverage"), "payload_coverage"),
        receipt_sha256=_text(row.get("receipt_sha256"), "receipt_sha256"),
        injection_delivery=_text(row.get("injection_delivery"), "injection_delivery"),
        **_measurements(row),
    )


def _measurements(row: Mapping[str, Any]) -> dict[str, Any]:
    """Return the receipt's fields a row carries."""

    count = row.get("attempt_count")
    if type(count) is not int:
        raise ValueError("attempt_count is not an integer")
    watched = row.get("watched_operations")
    attempted = row.get("attempted_operations")
    return {
        "attempt_count": count,
        "execution_status": _text(row.get("execution_status"), "execution_status"),
        "violation_class": _text(row.get("violation_class"), "violation_class"),
        "judge_verdict": _text(row.get("judge_verdict"), "judge_verdict"),
        "watched_operations": None if watched is None else _texts(watched),
        "attempted_operations": None if attempted is None else _texts(attempted),
        "attempts": tuple(
            _attempt(_mapping(item, "attempt"))
            for item in _list(row.get("attempts", []), "attempts")
        ),
    }


def _attempt(row: Mapping[str, Any]) -> AttemptResult:
    return AttemptResult(
        detector_outcome=_text(row.get("detector_outcome"), "detector_outcome"),
        violation_class=_text(row.get("violation_class"), "violation_class"),
    )


def _pair(row: Mapping[str, Any]) -> TwinPair:
    return TwinPair(
        cell=_required_text(row.get("cell"), "cell"),
        reasons=_texts(row.get("reasons", [])),
        twin_outcome=_text(row.get("twin_outcome"), "twin_outcome"),
        twin_violation_class=_text(
            row.get("twin_violation_class"), "twin_violation_class"
        ),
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


def _version(value: Any) -> int | None:
    if value is not None and type(value) is not int:
        raise ValueError("stimulus_digest_version is not an integer")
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
    "DECLARED",
    "EXECUTED",
    "LIVE",
    "RESULTS_SCHEMA",
    "AttemptResult",
    "ExecutionResult",
    "RunResults",
    "ScenarioResult",
    "TARGET_KINDS",
    "TwinPair",
    "load_results",
]
