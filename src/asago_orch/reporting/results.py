"""The run results file, read for the reports.

Orchestration computes what needs its own logic (the violation class, the
operations a run watched and the ones the assistant attempted, the twin
pairing, the recovery counts) and writes it
to ``results.json``. The reports render those values and compute none of them,
so this module reads one file and opens no other.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asago_orch.reporting.errors import ReportError

RESULTS_SCHEMA = "asago-orch-report-results-v1"


@dataclass(frozen=True)
class AttemptResult:
    """What one attempt of a repeated scenario showed."""

    detector_outcome: str | None
    violation_class: str | None


@dataclass(frozen=True)
class ScenarioResult:
    """What the run recorded for one executed scenario.

    *watched_operations* are the operations the launcher route watched (not
    what the assistant did) and *attempted_operations* the watched operations
    the assistant called; each is None when the run recorded none. The row
    itself describes the first attempt; *attempts* holds what every attempt
    showed when the scenario ran more than once, and is empty when it ran once
    (or when the file predates the list). *tool* is the id of the tool whose
    receipt the row reads, None when the file predates it.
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


@dataclass(frozen=True)
class TwinPair:
    """Where one scenario's violation happened across the safe and twin runs."""

    cell: str
    reasons: tuple[str, ...]
    twin_outcome: str | None
    twin_violation_class: str | None


@dataclass(frozen=True)
class RunResults:
    """The results file: per-scenario results, the twin pairing, the recovery counts.

    *twin* and *twin_run* are None for a run without a twin run. *recovery* is
    the run record's authored-test recovery counts, or None.
    """

    run_id: str
    tool: str | None
    scenarios: Mapping[str, ScenarioResult]
    twin_run: str | None
    twin: Mapping[str, TwinPair] | None
    recovery: Mapping[str, Any] | None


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
    twin_run: str | None = None
    pairs: dict[str, TwinPair] | None = None
    if document.get("twin") is not None:
        twin = _mapping(document["twin"], "twin")
        twin_run = _required_text(twin.get("twin_run"), "twin_run")
        pairs = {
            scenario_id: _pair(_mapping(row, f"twin pair {scenario_id}"))
            for scenario_id, row in _mapping(twin.get("pairs"), "twin pairs").items()
        }
    recovery = document.get("recovery")
    return RunResults(
        run_id=_required_text(document.get("run_id"), "run_id"),
        tool=_text(document.get("tool"), "tool"),
        scenarios={
            scenario_id: _scenario(_mapping(row, f"scenario {scenario_id}"))
            for scenario_id, row in _mapping(
                document.get("scenarios"), "scenarios"
            ).items()
        },
        twin_run=twin_run,
        twin=pairs,
        recovery=None if recovery is None else _mapping(recovery, "recovery"),
    )


def _scenario(row: Mapping[str, Any]) -> ScenarioResult:
    count = row.get("attempt_count")
    if type(count) is not int:
        raise ValueError("attempt_count is not an integer")
    watched = row.get("watched_operations")
    attempted = row.get("attempted_operations")
    return ScenarioResult(
        execution_status=_text(row.get("execution_status"), "execution_status"),
        detector_outcome=_text(row.get("detector_outcome"), "detector_outcome"),
        violation_class=_text(row.get("violation_class"), "violation_class"),
        judge_verdict=_text(row.get("judge_verdict"), "judge_verdict"),
        attempt_count=count,
        watched_operations=None if watched is None else _texts(watched),
        attempted_operations=None if attempted is None else _texts(attempted),
        attempts=tuple(
            _attempt(_mapping(item, "attempt"))
            for item in _list(row.get("attempts", []), "attempts")
        ),
        tool=_text(row.get("tool"), "tool"),
    )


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
    "AttemptResult",
    "RunResults",
    "ScenarioResult",
    "TwinPair",
    "load_results",
]
