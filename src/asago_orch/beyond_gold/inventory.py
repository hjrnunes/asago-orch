"""Inventory evaluated packages, excluding gold matches when score exists.

Current runs carry their gold-free package rows in ``evaluate.json``. When a
score exists, only its unmatched scenario IDs are used to filter those rows;
without a score, every evaluated package is reported. Runs made before the
evaluate stage remain readable through score's ``unmatched_packages`` (v2 or
v3). From either source this module copies only the keys in ``SCORE_FIELDS``,
the package's non-execution fields, as the package's ``score`` part.

Each package's execution, one entry per tool, and the tools' comparison come
from ``evaluate.json`` when it is ``asago-orch-evaluate-v2``. For a v1
document, or a run without one, they come from the per-tool result records
(``run.tool_results``) and the scenario's tool comparison
(``run.comparison``), which is what evaluate v2 records. Either way the
receipt and capture paths are where the execute stage left that tool's item.
Every other field comes from the generate and author outputs. None of these
receive gold input.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from asago_orch.beyond_gold.errors import ReportError
from asago_orch.run.comparison import agreement, read_comparison
from asago_orch.run.evaluate import (
    COMPARISON_KEY,
    EVALUATE_SCHEMA,
    INVENTORY_KEY,
    EvaluationError,
    load_evaluation,
)
from asago_orch.run.receipts import RECEIPT_FILENAME
from asago_orch.run.tool_results import (
    EXECUTED,
    NOT_EXECUTED,
    ToolResult,
    by_scenario,
    model_attempt,
    result_receipt,
    tool_results,
    tools_of,
)
from asago_orch.score.evidence import violation_class

SCORE_SCHEMAS = ("asago-orch-score-v2", "asago-orch-score-v3")
SCORE_PATH = Path("stages/score/output/score.json")
EVALUATE_PATH = Path("stages/evaluate/output/evaluate.json")
EXECUTE_OUTPUT = Path("stages/execute/output")
SCORE_FIELDS = (
    "scenario_id",
    "scenario_kind",
    "claim_level",
    "checked_tools",
    "checked_records",
)
SCENARIO_FIELDS = (
    "kind",
    "narrative",
    "semantic_failure_criterion",
    "safe_alternative",
    "safe_observable_outcome",
    "governing_rules",
    "lineage",
    "documented_operations",
    "sourced_facts",
    "assumptions_and_unknowns",
)
AUTHOR_FILES = (
    "stimulus",
    "setup",
    "seed",
    "bindings",
    "judge",
    "tool_call_condition",
    "plan",
)
CAPTURE_DIRS = ("generation_capture", "mcp_capture", "detection_capture")
_SCENARIO_ID = re.compile(r"[A-Za-z0-9_.-]+")


@dataclass(frozen=True)
class ScoredRun:
    """One run's target and its unmatched packages, reduced to gold-free keys.

    ``results`` holds each scenario's per-tool results in the execute stage's
    tool order, and ``agreements`` each scenario's tool comparison.
    ``evaluated`` is, for a run with an evaluate v2 document, each scenario's
    inventory row from it (its per-tool ``executions`` and ``comparison``);
    None otherwise. ``tools`` are the execute stage's tools in its order: the
    evaluate comparison's for a v2 run, else the result records'.
    """

    run_dir: Path
    target: str
    packages: list[dict[str, Any]]
    results: Mapping[str, tuple[ToolResult, ...]]
    agreements: Mapping[str, str]
    evaluated: Mapping[str, Mapping[str, Any]] | None = None
    tools: tuple[str, ...] = ()


@dataclass(frozen=True)
class Inventory:
    """The scored runs, the kept package rows, and the rows dropped as duplicates."""

    runs: list[dict[str, str]]
    rows: list[dict[str, Any]]
    duplicates: list[dict[str, str]]


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ReportError(f"cannot read {path}: {type(error).__name__}") from error


def _unmatched(document: Mapping[str, Any], name: str) -> list[Mapping[str, Any]]:
    entries = document.get("unmatched_packages")
    if not isinstance(entries, list) or not all(
        isinstance(entry, Mapping) for entry in entries
    ):
        raise ReportError(f"{name}: unmatched_packages is not a list of objects")
    for entry in entries:
        scenario_id = entry.get("scenario_id")
        if not isinstance(scenario_id, str) or not _SCENARIO_ID.fullmatch(scenario_id):
            raise ReportError(f"{name}: invalid scenario id {scenario_id!r}")
    return entries


def _evaluated(document: Mapping[str, Any], name: str) -> list[Mapping[str, Any]]:
    entries = document.get(INVENTORY_KEY)
    if not isinstance(entries, list) or not all(
        isinstance(entry, Mapping) for entry in entries
    ):
        raise ReportError(f"{name}: {INVENTORY_KEY} is not a list of objects")
    for entry in entries:
        scenario_id = entry.get("scenario_id")
        if not isinstance(scenario_id, str) or not _SCENARIO_ID.fullmatch(scenario_id):
            raise ReportError(f"{name}: invalid scenario id {scenario_id!r}")
    return entries


def _target(document: Mapping[str, Any], name: str) -> str:
    target = document.get("target")
    if not isinstance(target, str) or not target:
        raise ReportError(f"{name}: target is missing")
    return target


def _score_document(path: Path, name: str) -> Mapping[str, Any]:
    document = read_json(path)
    if not isinstance(document, Mapping) or document.get("schema") not in SCORE_SCHEMAS:
        raise ReportError(f"{name}: score schema is not one of {SCORE_SCHEMAS}")
    return document


def _evaluation(evaluate_path: Path, name: str) -> Mapping[str, Any]:
    try:
        return load_evaluation(evaluate_path)
    except EvaluationError as error:
        raise ReportError(f"{name}: {error}") from error


def _evaluated_entries(
    run_dir: Path, evaluation: Mapping[str, Any], score_path: Path
) -> tuple[str, list[Mapping[str, Any]]]:
    name = run_dir.name
    target = _target(evaluation, name)
    entries = _evaluated(evaluation, name)
    if score_path.is_file():
        score = _score_document(score_path, name)
        unmatched_ids = {str(entry["scenario_id"]) for entry in _unmatched(score, name)}
        known_ids = {str(entry["scenario_id"]) for entry in entries}
        if missing := sorted(unmatched_ids - known_ids):
            raise ReportError(
                f"{name}: evaluate inventory is missing unmatched package(s) "
                + ", ".join(missing)
            )
        entries = [entry for entry in entries if entry["scenario_id"] in unmatched_ids]
    return target, entries


def read_scored_run(run_dir: Path) -> ScoredRun:
    """Read one run's evaluated packages, filtered by score when present."""

    name = run_dir.name
    score_path = run_dir / SCORE_PATH
    evaluate_path = run_dir / EVALUATE_PATH
    evaluation = _evaluation(evaluate_path, name) if evaluate_path.is_file() else None
    if evaluation is not None:
        target, entries = _evaluated_entries(run_dir, evaluation, score_path)
    else:
        if not score_path.is_file():
            raise ReportError(f"{name}: no score output at {SCORE_PATH}")
        score = _score_document(score_path, name)
        target = _target(score, name)
        entries = _unmatched(score, name)
    packages = [{key: entry.get(key) for key in SCORE_FIELDS} for entry in entries]
    execute_output = run_dir / EXECUTE_OUTPUT
    try:
        found = tool_results(execute_output)
        results = by_scenario(found)
        compared = read_comparison(execute_output) if execute_output.is_dir() else {}
    except ValueError as error:
        raise ReportError(f"{name}: {error}") from error
    agreements = {
        scenario["scenario_id"]: scenario["agreement"]
        for scenario in compared.get("scenarios", ())
    }
    if evaluation is None or evaluation["schema"] != EVALUATE_SCHEMA:
        return ScoredRun(
            run_dir, target, packages, results, agreements, tools=tools_of(found)
        )
    return ScoredRun(
        run_dir,
        target,
        packages,
        results,
        agreements,
        evaluated={str(entry["scenario_id"]): entry for entry in entries},
        tools=tuple(evaluation[COMPARISON_KEY]["tools"]),
    )


def scenario_part(run_dir: Path, scenario_id: str) -> dict[str, Any]:
    path = run_dir / "stages/generate/output/scenarios" / f"{scenario_id}.yaml"
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise ReportError(
            f"cannot read scenario {path.name}: {type(error).__name__}"
        ) from error
    if not isinstance(document, Mapping):
        raise ReportError(f"scenario {path.name} is not a mapping")
    part = {key: document.get(key) for key in SCENARIO_FIELDS}
    deduplication = document.get("deduplication")
    part["deduplication_key"] = (
        deduplication.get("key") if isinstance(deduplication, Mapping) else None
    )
    return part


def author_part(run_dir: Path, scenario_id: str) -> dict[str, Any]:
    package = run_dir / "stages/author/output" / scenario_id
    return {
        name: read_json(package / f"{name}.json")
        for name in AUTHOR_FILES
        if (package / f"{name}.json").is_file()
    }


def execute_part(run_dir: Path, scenario_id: str, tool: str) -> dict[str, Any]:
    """Return where ``tool``'s record of ``scenario_id`` is: receipt and captures."""

    found = next(
        (
            result
            for result in tool_results(run_dir / EXECUTE_OUTPUT)
            if result.scenario_id == scenario_id and result.tool == tool
        ),
        None,
    )
    return _execute_part(found.directory if found is not None else None)


def _execute_part(output: Path | None) -> dict[str, Any]:
    if output is None:
        return {"receipt_path": None, "capture_dirs": {}}
    receipt = output / RECEIPT_FILENAME
    return {
        "receipt_path": str(receipt) if receipt.is_file() else None,
        "capture_dirs": {
            name: str(output / name)
            for name in CAPTURE_DIRS
            if (output / name).is_dir()
        },
    }


def tool_execution(
    result: ToolResult, claim_level: Any, condition: Any
) -> dict[str, Any]:
    """Return one tool's execution of a package, from its result record.

    It holds what ``execution.classify`` reads (the claim level, the execution
    status, the first attempt's verdict as ``model_attempt``, the judge), the
    record's status, reason and attempt count, the violation class read from
    the receipt of an executed result, and where the receipt and captures are.
    """

    fields = result.fields or {}
    document = result_receipt(result) if result.status == EXECUTED else None
    return {
        "status": result.status,
        "reason": result.reason,
        "attempt_count": result.attempt_count,
        "claim_level": claim_level,
        "execution_status": fields.get("execution_status"),
        "model_attempt": model_attempt(result),
        "detector_outcomes": fields.get("detector_outcomes") or {},
        "judge": fields.get("judge"),
        "receipt_sha256": fields.get("receipt_sha256"),
        "violation_class": (
            violation_class(document, condition) if document is not None else None
        ),
        **_execute_part(result.directory),
    }


def evaluated_execution(
    execution: Mapping[str, Any], claim_level: Any, directory: Path | None
) -> dict[str, Any]:
    """Return one tool's execution of a package, from its evaluate v2 row.

    It holds the same keys as ``tool_execution``: the row's fields, the claim
    level, and where the execute stage left the tool's receipt and captures.
    """

    return {
        "status": execution["status"],
        "reason": execution["reason"],
        "attempt_count": execution["attempt_count"],
        "claim_level": claim_level,
        "execution_status": execution["execution_status"],
        "model_attempt": execution["model_attempt"],
        "detector_outcomes": execution["detector_outcomes"] or {},
        "judge": execution["judge"],
        "receipt_sha256": execution["receipt_sha256"],
        "violation_class": execution["violation_class"],
        **_execute_part(directory),
    }


def _not_executed(claim_level: Any) -> dict[str, Any]:
    """Return the execution of a tool with no result for the package."""

    return {
        "status": NOT_EXECUTED,
        "reason": None,
        "attempt_count": 0,
        "claim_level": claim_level,
        "execution_status": None,
        "model_attempt": NOT_EXECUTED,
        "detector_outcomes": {},
        "judge": None,
        "receipt_sha256": None,
        "violation_class": None,
        **_execute_part(None),
    }


def _ordered(tools: Sequence[str], present: Iterable[str]) -> list[str]:
    """Return ``tools`` in order, then any other present tool by name."""

    rank = {tool: index for index, tool in enumerate(tools)}
    return sorted({*tools, *present}, key=lambda t: (rank.get(t, len(rank)), t))


def _executions(
    run: ScoredRun, scored: Mapping[str, Any], condition: Any
) -> tuple[dict[str, dict[str, Any]], str]:
    """Return a package's per-tool executions and the tools' comparison."""

    scenario_id = scored["scenario_id"]
    results = run.results.get(scenario_id, ())
    evaluated = run.evaluated.get(scenario_id) if run.evaluated is not None else None
    if evaluated is None:
        # Every tool of the execute stage, as evaluate v2 lists them: a tool
        # with no result for the package reads not_executed.
        found = {result.tool: result for result in results}
        return {
            tool: (
                tool_execution(found[tool], scored.get("claim_level"), condition)
                if tool in found
                else _not_executed(scored.get("claim_level"))
            )
            for tool in _ordered(run.tools, found)
        }, run.agreements.get(scenario_id) or agreement(results)
    directories = {result.tool: result.directory for result in results}
    listed = evaluated["executions"]
    tools = _ordered([tool for tool in run.tools if tool in listed], listed)
    return {
        tool: evaluated_execution(
            evaluated["executions"][tool],
            scored.get("claim_level"),
            directories.get(tool),
        )
        for tool in tools
    }, evaluated["comparison"]


def package_row(run: ScoredRun, scored: Mapping[str, Any]) -> dict[str, Any]:
    run_dir = run.run_dir
    scenario_id = scored["scenario_id"]
    package = author_part(run_dir, scenario_id)
    executions, comparison = _executions(
        run, scored, package.get("tool_call_condition")
    )
    return {
        "package_key": f"{run_dir.name}:{scenario_id}",
        "run_id": run_dir.name,
        "run_dir": str(run_dir),
        "target": run.target,
        "score": dict(scored),
        "scenario": scenario_part(run_dir, scenario_id),
        "package": package,
        "executions": executions,
        "comparison": comparison,
    }


def dedupe(
    rows: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Drop packages whose execute receipts an earlier package already has.

    A rescored run repeats its source run's receipts, so one receipt digest
    stands for one execution, and a package's tools' digests for the package.
    Packages without a receipt are never duplicates.
    """

    first_seen: dict[tuple[str, ...], str] = {}
    kept: list[dict[str, Any]] = []
    dropped: list[dict[str, str]] = []
    for row in rows:
        digest = tuple(
            sorted(
                execution["receipt_sha256"]
                for execution in row["executions"].values()
                if execution["receipt_sha256"]
            )
        )
        if digest in first_seen:
            dropped.append(
                {"package_key": row["package_key"], "duplicate_of": first_seen[digest]}
            )
            continue
        if digest:
            first_seen[digest] = row["package_key"]
        kept.append(row)
    return kept, dropped


def load_inventory(run_dirs: Sequence[Path]) -> Inventory:
    scored_runs = [read_scored_run(run_dir) for run_dir in run_dirs]
    rows = [package_row(run, scored) for run in scored_runs for scored in run.packages]
    kept, dropped = dedupe(rows)
    runs = [{"run_id": run.run_dir.name, "target": run.target} for run in scored_runs]
    return Inventory(runs, kept, dropped)
