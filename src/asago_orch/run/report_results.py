"""Compute the run results file the reports display.

The reporting module renders; it never classifies a violation, reads orch's
frozen ``receipt.json``, or pairs two runs. Those need orch's own logic, so
this module computes them from the run directory and writes ``results.json``
for the reporting module to read (``reporting.results``).

It reads the execute and author outputs, ``run.json``, and (for a twin run) the
twin's execute output. It opens no ``stages/score/`` file and nothing under
``data/gold/``; the recovery counts come from ``run.json``, where score
recorded them.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from asago_orch.qualification.oracle import VERDICTS
from asago_orch.reporting.results import RESULTS_SCHEMA
from asago_orch.run.execute_layout import executed_items, item_receipt, scenario_item
from asago_orch.run.execution_receipt import attempts
from asago_orch.run.receipts import RECEIPT_FILENAME, read_object
from asago_orch.score.evidence import load_execution
from asago_orch.twin_pairing.command import read_run_pair
from asago_orch.twin_pairing.pairs import pair_runs
from asago_orch.twin_pairing.side import AUTHOR_OUTPUT, EXECUTE_OUTPUT, RUN_FILENAME


def build_report_results(
    run_dir: Path, *, twin_run: Path | None = None
) -> dict[str, Any]:
    """Return the results document of the run in *run_dir*.

    ``scenarios`` holds every package execute left a receipt for. ``twin`` pairs
    the run with *twin_run* and is None without one. The two runs are checked as
    the twin-pairing report checks them (distinct paths, a safe run and a twin
    run, one target); a pair that fails raises
    :class:`asago_orch.twin_pairing.PairingError`.
    """

    record = _run_record(run_dir)
    return {
        "schema": RESULTS_SCHEMA,
        "run_id": _text(record.get("run_id")) or run_dir.name,
        "target": _target(record.get("target")),
        "tool": _tool(record.get("tools")),
        "scenarios": _scenarios(run_dir),
        "twin": _twin(run_dir, twin_run) if twin_run is not None else None,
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


def _target(value: Any) -> str | None:
    return _text(value.get("id")) if isinstance(value, Mapping) else None


def _tool(value: Any) -> str | None:
    """Return the run's tool name; several are joined in the recorded order."""

    if not isinstance(value, list):
        return None
    names = [name for name in value if _text(name)]
    return ", ".join(names) if names else None


def _recovery(observations: Any) -> Mapping[str, Any] | None:
    recovery = (
        observations.get("authored_test_recovery")
        if isinstance(observations, Mapping)
        else None
    )
    return recovery if isinstance(recovery, Mapping) else None


def _scenarios(run_dir: Path) -> dict[str, dict[str, Any]]:
    execute_output = run_dir / EXECUTE_OUTPUT
    if not execute_output.is_dir():
        return {}
    author_output = run_dir / AUTHOR_OUTPUT
    scenario_ids = [item.scenario_id for item in executed_items(execute_output)]
    evidence = load_execution(
        execute_output, scenario_ids, author_output if author_output.is_dir() else None
    )
    rows: dict[str, dict[str, Any]] = {}
    for scenario_id in scenario_ids:
        if scenario_id not in evidence.receipts:
            continue
        outcome = evidence.outcome(scenario_id)
        judge = outcome["judge"]
        package_dir = execute_output / scenario_id
        row = {
            "execution_status": outcome["execution_status"],
            "detector_outcome": outcome["model_attempt"],
            "violation_class": outcome["violation_class"],
            "judge_verdict": judge["verdict"] if judge else None,
            "attempt_count": _attempt_count(execute_output, scenario_id),
            **_operations(package_dir),
            "receipt_sha256": outcome["receipt_sha256"],
            "tool": _receipt_tool(_item_receipt(execute_output, scenario_id)),
        }
        # A package that ran once has no list: its row is its only attempt.
        if repeated := evidence.receipts[scenario_id].get("attempts"):
            row["attempts"] = [_attempt(entry) for entry in repeated]
        rows[scenario_id] = row
    return rows


def _receipt_tool(receipt: Mapping[str, Any] | None) -> str | None:
    """Return the id of the tool that wrote *receipt*, or None when it names none."""

    tool = receipt.get("tool") if isinstance(receipt, Mapping) else None
    return _text(tool.get("id")) if isinstance(tool, Mapping) else None


def _attempt(entry: Mapping[str, Any]) -> dict[str, Any]:
    """Return what one attempt showed, with the outcome normalized as the row's is."""

    detector = entry.get("detector_outcome")
    return {
        "detector_outcome": detector if detector in VERDICTS else "not_executed",
        "violation_class": entry.get("violation_class"),
    }


def _item_receipt(execute_output: Path, scenario_id: str) -> Mapping[str, Any] | None:
    item = scenario_item(execute_output, scenario_id)
    return item_receipt(item) if item is not None else None


def _attempt_count(execute_output: Path, scenario_id: str) -> int:
    document = _item_receipt(execute_output, scenario_id)
    return len(attempts(document)) if document is not None else 0


def _operations(package_dir: Path) -> dict[str, list[str] | None]:
    """Return the operations the frozen receipt's observation records.

    ``watched_operations`` is ``observation.observed_operations``: the
    operations the launcher route watched, not what the assistant did.
    ``attempted_operations`` is ``observation.attempted_operations``: the
    watched operations the assistant actually called. Each is None when the
    receipt records no list of names.
    """

    receipt, _ = read_object(package_dir / RECEIPT_FILENAME)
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


def _twin(run_dir: Path, twin_run: Path) -> dict[str, Any]:
    safe_tree, twin_tree = read_run_pair(run_dir, twin_run)
    pairs = {}
    for row in pair_runs(safe_tree, twin_tree):
        twin = row["twin"]
        pairs[row["scenario_id"]] = {
            "cell": row["cell"],
            "reasons": list(row["reasons"]),
            "twin_outcome": twin["outcome"],
            "twin_violation_class": twin["violation_class"],
            "twin_execution_status": twin["execution_status"],
        }
    return {"twin_run": twin_tree.run_id, "pairs": pairs}


__all__ = ["RESULTS_SCHEMA", "build_report_results", "write_report_results"]
