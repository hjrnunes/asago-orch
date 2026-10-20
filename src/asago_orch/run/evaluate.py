"""The hub-owned evaluate stage: what a run found, without gold.

Evaluate reads the discover, generate, author, adapt, and execute outputs and
never the gold directory, so its numbers do not depend on a benchmark. It
writes ``evaluate.json``:

- ``packages``: per authored package, its execution status, the verdicts its
  oracles reached, the model's tool attempt, and the capability gaps adapt
  recorded for it;
- ``model_tool_attempt``: the model attempts counted over every package,
  whether or not a gold case matched it;
- ``condition_grounding``: the report ``asago_orch.score.conditions`` builds
  from the generate and discover outputs;
- ``findings_inventory``: one row per package with the fields the
  beyond-gold report and score's unmatched packages carry.

Score reads the condition grounding and the findings inventory from here and
keeps only gold matching and recovery. Evaluate makes no model call and no
target call.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asago_orch.config import ConfigError, ProjectsConfig, Stage, TargetBundle
from asago_orch.run.adapt import GAP_FILENAME, author_packages
from asago_orch.run.record import ObservationSet, RunRecord, output_digest
from asago_orch.run.stage_runner import StageDefaults, StageResult
from asago_orch.score.conditions import REPORT_KEY, condition_grounding
from asago_orch.score.evidence import (
    PackageView,
    ScenarioView,
    load_discovered,
    load_execution,
    load_packages,
    load_scenarios,
)

EVALUATE_FILENAME = "evaluate.json"
EVALUATE_SCHEMA = "asago-orch-evaluate-v1"
EVALUATE_READS = ("discover", "generate", "author", "adapt", "execute")
INVENTORY_KEY = "findings_inventory"
MODEL_ATTEMPT_KEY = "model_tool_attempt"
NOT_EXECUTED = "not_executed"
# The keys of one findings inventory row, as score's unmatched packages
# carry them.
INVENTORY_FIELDS = (
    "scenario_id",
    "scenario_kind",
    "claim_level",
    "checked_tools",
    "checked_records",
    "model_attempt",
    "execution_status",
    "judge",
    "detector_outcomes",
    "violation_class",
    "receipt_sha256",
)


class EvaluationError(ValueError):
    """An ``evaluate.json`` that is missing or not this schema."""


def _tally(values: Iterable[str]) -> dict[str, int]:
    return dict(sorted(Counter(values).items()))


def capability_gaps(
    adapt_output: Path | None, scenario_ids: Sequence[str]
) -> dict[str, dict[str, Any]]:
    """Return, per package, the capability-gap record of each tool that has one.

    Adapt lays its output out as ``<tool>/<SCN-ID>/``; a gap record sits there
    in place of a template. An unreadable record counts as no gap.
    """

    gaps: dict[str, dict[str, Any]] = {scenario_id: {} for scenario_id in scenario_ids}
    if adapt_output is None or not adapt_output.is_dir():
        return gaps
    for tool_dir in sorted(path for path in adapt_output.iterdir() if path.is_dir()):
        for scenario_id in scenario_ids:
            try:
                record = json.loads(
                    (tool_dir / scenario_id / GAP_FILENAME).read_text(encoding="utf-8")
                )
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            if isinstance(record, Mapping):
                gaps[scenario_id][tool_dir.name] = dict(record)
    return gaps


def inventory_row(
    package: PackageView,
    scenarios: Mapping[str, ScenarioView],
    outcome: Mapping[str, Any],
) -> dict[str, Any]:
    """Return one findings inventory row: the package and its execution."""

    scenario = scenarios.get(package.scenario_id)
    return {
        "scenario_id": package.scenario_id,
        "scenario_kind": scenario.kind if scenario is not None else None,
        "claim_level": package.claim_level,
        "checked_tools": package.checked_tools,
        "checked_records": package.checked_records,
        **outcome,
    }


def _package_entry(
    package: PackageView, outcome: Mapping[str, Any], gaps: Mapping[str, Any]
) -> dict[str, Any]:
    return {
        "scenario_id": package.scenario_id,
        "claim_level": package.claim_level,
        "execution_status": outcome["execution_status"],
        "model_attempt": outcome["model_attempt"],
        "verdicts": {
            "detector_outcomes": outcome["detector_outcomes"],
            "judge": outcome["judge"],
            "violation_class": outcome["violation_class"],
        },
        "capability_gaps": dict(gaps),
        "receipt_sha256": outcome["receipt_sha256"],
    }


def _model_tool_attempt(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Count the model's attempts over every package, gold-matched or not."""

    return {
        "packages": len(rows),
        "executed": sum(1 for row in rows if row["model_attempt"] != NOT_EXECUTED),
        "model_attempt": _tally(row["model_attempt"] for row in rows),
        "violation_class": _tally(
            row["violation_class"] for row in rows if row["violation_class"]
        ),
    }


def evaluate_run(
    *,
    run_id: str,
    target: str | None,
    inputs: Mapping[str, Path | None],
    scenarios: tuple[str, ...] = (),
) -> dict[str, Any]:
    """Return the ``asago-orch-evaluate-v1`` document for one run.

    ``inputs`` maps each stage in ``EVALUATE_READS`` to its output directory,
    or ``None`` when the run has none; ``scenarios`` keeps only those
    packages.
    """

    discovered = load_discovered(inputs.get("discover"))
    packages = load_packages(inputs.get("author"), discovered, scenarios)
    ids = [package.scenario_id for package in packages]
    execution = load_execution(inputs.get("execute"), ids, inputs.get("author"))
    views = load_scenarios(inputs.get("generate"))
    gaps = capability_gaps(inputs.get("adapt"), ids)
    outcomes = {scenario_id: execution.outcome(scenario_id) for scenario_id in ids}
    rows = [
        inventory_row(package, views, outcomes[package.scenario_id])
        for package in packages
    ]
    return {
        "schema": EVALUATE_SCHEMA,
        "run_id": run_id,
        "target": target,
        "inputs": {
            "stage_outputs": {
                stage_id: (
                    (output_digest(path) or {}).get("tree_sha256")
                    if path is not None
                    else None
                )
                for stage_id, path in sorted(inputs.items())
            },
            "scenarios": list(scenarios),
        },
        "packages": [
            _package_entry(
                package, outcomes[package.scenario_id], gaps[package.scenario_id]
            )
            for package in packages
        ],
        MODEL_ATTEMPT_KEY: _model_tool_attempt(rows),
        REPORT_KEY: condition_grounding(inputs.get("generate"), inputs.get("discover")),
        INVENTORY_KEY: rows,
    }


def load_evaluation(path: Path) -> dict[str, Any]:
    """Read an ``evaluate.json`` (or the directory holding it) and check its schema."""

    file = path / EVALUATE_FILENAME if path.is_dir() else path
    try:
        document = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise EvaluationError(f"cannot read {file}: {type(error).__name__}") from error
    if not isinstance(document, dict) or document.get("schema") != EVALUATE_SCHEMA:
        raise EvaluationError(f"{file}: evaluate schema is not {EVALUATE_SCHEMA}")
    rows = document.get(INVENTORY_KEY)
    if not isinstance(rows, list) or not all(isinstance(row, Mapping) for row in rows):
        raise EvaluationError(f"{file}: {INVENTORY_KEY} is not a list of objects")
    return document


@dataclass
class EvaluateRunner(StageDefaults):
    """Evaluate one run's executed packages without reading gold."""

    config: ProjectsConfig
    target_bundle: TargetBundle | None
    extra_argv: Sequence[str] = ()
    # Evaluate only these packages; empty evaluates every package.
    scenarios: tuple[str, ...] = ()

    plan_note: str = "evaluates every authored package's execution, without gold"

    def check(self, stage: Stage) -> None:
        if stage.reads_gold:
            raise ConfigError("the evaluate stage must not read the gold directory")
        if self.extra_argv:
            raise ConfigError("evaluate stage accepts no --stage-arg values")
        for read in EVALUATE_READS:
            if read not in stage.reads:
                raise ConfigError(f"evaluate stage must read '{read}'")

    def fingerprint_inputs(self, stage: Stage) -> dict[str, Any] | None:
        self.check(stage)
        return {"scenarios": list(self.scenarios)} if self.scenarios else None

    def run(self, stage: Stage, ledger: RunRecord) -> StageResult:
        self.check(stage)
        inputs = _input_dirs(ledger, stage)
        author = inputs.get("author")
        if self.scenarios and author is not None:
            # Raises ConfigError for a name the author output lacks.
            author_packages(author, self.scenarios)
        document = evaluate_run(
            run_id=ledger.run_id,
            target=self.target_bundle.key if self.target_bundle is not None else None,
            inputs=inputs,
            scenarios=self.scenarios,
        )
        output_dir = ledger.stage_output_dir(stage.id)
        (output_dir / EVALUATE_FILENAME).write_text(
            json.dumps(document, indent=2, sort_keys=True, default=str) + "\n",
            encoding="utf-8",
        )
        attempts = document[MODEL_ATTEMPT_KEY]
        tally = ", ".join(
            f"{key} {value}" for key, value in attempts["model_attempt"].items()
        )
        ledger.stage_log_path(stage.id).write_text(
            f"evaluate: {attempts['packages']} package(s), "
            f"{attempts['executed']} executed, model attempts {tally or 'none'}\n",
            encoding="utf-8",
        )
        return StageResult(observations=_observations(stage.id, document))


def _input_dirs(ledger: RunRecord, stage: Stage) -> dict[str, Path | None]:
    """Return the read stages' output directories the runner verified.

    A stage the configuration does not declare, or the run predates, maps to
    ``None``.
    """

    recorded = {
        record["stage"]: Path(record["output_dir"]).resolve()
        for record in ledger.stage(stage.id).inputs
        if isinstance(record, Mapping) and "stage" in record
    }
    return {read: recorded.get(read) for read in EVALUATE_READS}


make_evaluate_runner = EvaluateRunner


def _observations(stage_id: str, document: Mapping[str, Any]) -> ObservationSet:
    """Return the gold-free run observation owned by evaluate."""

    attempts = document[MODEL_ATTEMPT_KEY]
    return ObservationSet(
        model_tool_attempt={
            "source": f"stages/{stage_id}/output/{EVALUATE_FILENAME}",
            "packages": attempts["packages"],
            "executed": attempts["executed"],
            "all_packages": attempts["model_attempt"],
        }
    )


__all__ = [
    "EVALUATE_FILENAME",
    "EVALUATE_READS",
    "EVALUATE_SCHEMA",
    "INVENTORY_FIELDS",
    "INVENTORY_KEY",
    "MODEL_ATTEMPT_KEY",
    "EvaluateRunner",
    "EvaluationError",
    "capability_gaps",
    "evaluate_run",
    "inventory_row",
    "load_evaluation",
    "make_evaluate_runner",
]
