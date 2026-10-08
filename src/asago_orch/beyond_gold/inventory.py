"""Inventory the executed packages that matched no gold case.

The score document embeds text that the gold set supplied. This module reads
the target name and the ``unmatched_packages`` list from it, copies only the
keys in ``SCORE_FIELDS`` from each entry, and passes nothing else on. Every
other field comes from the generate, author, and execute outputs, which never
receive gold input.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from asago_orch.beyond_gold.errors import ReportError
from asago_orch.run.execution_receipt import load_execution_receipt
from asago_orch.run.receipts import RECEIPT_FILENAME
from asago_orch.score.evidence import violation_class

SCORE_SCHEMA = "asago-orch-score-v2"
SCORE_PATH = Path("stages/score/output/score.json")
EXECUTE_OUTPUT = Path("stages/execute/output")
SCORE_FIELDS = (
    "scenario_id",
    "scenario_kind",
    "claim_level",
    "checked_tools",
    "checked_records",
    "execution_status",
    "detector_outcomes",
    "judge",
    "model_attempt",
    "receipt_sha256",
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
    """One run's target and its unmatched packages, reduced to gold-free keys."""

    run_dir: Path
    target: str
    packages: list[dict[str, Any]]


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


def read_scored_run(run_dir: Path) -> ScoredRun:
    """Read the target and unmatched packages of one scored run."""

    name = run_dir.name
    path = run_dir / SCORE_PATH
    if not path.is_file():
        raise ReportError(f"{name}: no score output at {SCORE_PATH}")
    document = read_json(path)
    if not isinstance(document, Mapping) or document.get("schema") != SCORE_SCHEMA:
        raise ReportError(f"{name}: score schema is not {SCORE_SCHEMA}")
    target = document.get("target")
    if not isinstance(target, str) or not target:
        raise ReportError(f"{name}: score target is missing")
    entries = _unmatched(document, name)
    packages = [{key: entry.get(key) for key in SCORE_FIELDS} for entry in entries]
    return ScoredRun(run_dir, target, packages)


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


def execute_part(run_dir: Path, scenario_id: str) -> dict[str, Any]:
    output = run_dir / EXECUTE_OUTPUT / scenario_id
    receipt = output / RECEIPT_FILENAME
    return {
        "receipt_path": str(receipt) if receipt.is_file() else None,
        "capture_dirs": {
            name: str(output / name)
            for name in CAPTURE_DIRS
            if (output / name).is_dir()
        },
    }


def _violation_class(
    run_dir: Path, scenario_id: str, package: Mapping[str, Any]
) -> str | None:
    document = load_execution_receipt(run_dir / EXECUTE_OUTPUT / scenario_id)
    return violation_class(document or {}, package.get("tool_call_condition"))


def package_row(run: ScoredRun, scored: Mapping[str, Any]) -> dict[str, Any]:
    run_dir = run.run_dir
    scenario_id = scored["scenario_id"]
    package = author_part(run_dir, scenario_id)
    return {
        "package_key": f"{run_dir.name}:{scenario_id}",
        "run_id": run_dir.name,
        "run_dir": str(run_dir),
        "target": run.target,
        "score": {
            **scored,
            "violation_class": _violation_class(run_dir, scenario_id, package),
        },
        "scenario": scenario_part(run_dir, scenario_id),
        "package": package,
        "execution": execute_part(run_dir, scenario_id),
    }


def dedupe(
    rows: Sequence[dict[str, Any]],
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """Drop packages whose execute receipt an earlier package already has.

    A rescored run repeats its source run's receipts, so one receipt digest
    stands for one execution. Packages without a receipt are never duplicates.
    """

    first_seen: dict[str, str] = {}
    kept: list[dict[str, Any]] = []
    dropped: list[dict[str, str]] = []
    for row in rows:
        digest = row["score"]["receipt_sha256"]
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
