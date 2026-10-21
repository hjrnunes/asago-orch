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
- ``execution``, only for a declared target, which is never started:
  ``not_attempted`` with the reason ``declared_target``. Every package's
  execution status is then ``not_attempted``, no model attempt is counted, and
  condition grounding is ``not_observed``: there is no ``runtime-context.json``
  to read state paths from;
- ``findings_inventory``: one row per package with the fields the
  beyond-gold report and score's unmatched packages carry;
- per package, an ``oracle_check``: the package's own oracle run on the
  unsafe and the safe example in its ``examples.json``
  (``asago_orch.run.oracle_examples``), and per run, ``oracle_check_counts``.

Score reads the condition grounding and the findings inventory from here and
keeps only gold matching and recovery.

The oracle checks run as score's probes do: the orch ``probe_detector`` module
in the consumer's interpreter, after the same import preflight of the
consumer's condition evaluator and rubric judge. ``inputs.oracle_checks``
records the consumer checkout (provenance) and both modules' hashes (also in
the stage fingerprint). Evaluate makes no target call. It contacts a model
only with a ``judge`` setting, to judge reply packages' examples; without one,
those are ``not_checked``. A run created with ``--reuse`` reuses the judge
replies the source run's evaluate stage saved, so re-evaluating the same
packages makes no new judge call.
"""

from __future__ import annotations

import json
import shlex
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from asago_orch.config import (
    DECLARED_TARGET,
    ConfigError,
    ProjectsConfig,
    Stage,
    TargetBundle,
)
from asago_orch.pins import repository_state
from asago_orch.qualification.oracle import RUBRIC_JUDGE
from asago_orch.run.adapt import GAP_FILENAME, author_packages
from asago_orch.run.record import ObservationSet, RunRecord, output_digest
from asago_orch.run.stage_runner import StageDefaults, StageResult
from asago_orch.score.conditions import (
    REPORT_KEY,
    condition_grounding,
    unobserved_grounding,
)
from asago_orch.score.consumer_preflight import preflight
from asago_orch.score.evidence import (
    PackageView,
    ScenarioView,
    load_discovered,
    load_execution,
    load_packages,
    load_scenarios,
)

# The beyond-gold report imports this module's constants and must load no gold
# or score probe reader, so the probe machinery loads only when the stage runs.
if TYPE_CHECKING:
    from asago_orch.score.probes import (
        JudgeAccess,
        ProbeCommand,
        ProbeRun,
        ProbeRunner,
    )

EVALUATE_FILENAME = "evaluate.json"
EVALUATE_SCHEMA = "asago-orch-evaluate-v1"
EVALUATE_READS = ("discover", "generate", "author", "adapt", "execute")
INVENTORY_KEY = "findings_inventory"
EXECUTION_KEY = "execution"
MODEL_ATTEMPT_KEY = "model_tool_attempt"
ORACLE_CHECK_COUNTS_KEY = "oracle_check_counts"
# The statuses of a package's ``oracle_check`` (``asago_orch.run.oracle_examples``).
ORACLE_CHECK_STATUSES = ("agrees", "disagrees", "inconclusive", "not_checked")
# A package's execution status when the run planned no execute.
NOT_ATTEMPTED = "not_attempted"
_PLAN_ITEM = "<SCN-ID>"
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
    package: PackageView,
    outcome: Mapping[str, Any],
    gaps: Mapping[str, Any],
    oracle_check: Mapping[str, Any],
    not_attempted: str | None = None,
) -> dict[str, Any]:
    reason = {"execution_reason": not_attempted} if not_attempted else {}
    return {
        "scenario_id": package.scenario_id,
        "claim_level": package.claim_level,
        "execution_status": outcome["execution_status"],
        **reason,
        "model_attempt": outcome["model_attempt"],
        "verdicts": {
            "detector_outcomes": outcome["detector_outcomes"],
            "judge": outcome["judge"],
            "violation_class": outcome["violation_class"],
        },
        "capability_gaps": dict(gaps),
        "oracle_check": dict(oracle_check),
        "receipt_sha256": outcome["receipt_sha256"],
    }


def _model_tool_attempt(rows: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Count the model's attempts over every package, gold-matched or not."""

    return {
        "packages": len(rows),
        "executed": sum(
            1
            for row in rows
            if row["execution_status"] not in {None, NOT_ATTEMPTED}
            or row["receipt_sha256"] is not None
        ),
        "model_attempt": _tally(row["model_attempt"] for row in rows),
        "violation_class": _tally(
            row["violation_class"] for row in rows if row["violation_class"]
        ),
    }


@dataclass(frozen=True)
class OracleChecks:
    """How evaluate checks each package's oracle, and what it records of it.

    ``check`` returns a package's ``oracle_check`` and its probe run, if one
    ran. ``provenance`` is the consumer checkout and evaluator hashes, and
    ``judge`` the judge profile and model, or ``None`` without a judge.
    """

    check: Callable[[PackageView], tuple[dict[str, Any], ProbeRun | None]]
    provenance: Mapping[str, Any]
    judge: Mapping[str, Any] | None = None


def evaluate_run(
    *,
    target: str | None,
    inputs: Mapping[str, Path | None],
    oracle: OracleChecks,
    scenarios: tuple[str, ...] = (),
    not_attempted: str | None = None,
) -> tuple[dict[str, Any], dict[str, ProbeRun]]:
    """Return the ``asago-orch-evaluate-v1`` document for one run, and its probe runs.

    ``inputs`` maps each stage in ``EVALUATE_READS`` to its output directory,
    or ``None`` when the run has none; ``scenarios`` keeps only those
    packages. ``not_attempted`` is the reason the run planned no execute (a
    declared target); every package's execution is then ``not_attempted``.
    The probe runs are keyed by package, for the packages whose examples were
    probed.
    """

    discovered = load_discovered(inputs.get("discover"))
    packages = load_packages(inputs.get("author"), discovered, scenarios)
    ids = [package.scenario_id for package in packages]
    execution = load_execution(inputs.get("execute"), ids, inputs.get("author"))
    views = load_scenarios(inputs.get("generate"))
    gaps = capability_gaps(inputs.get("adapt"), ids)
    outcomes = {scenario_id: execution.outcome(scenario_id) for scenario_id in ids}
    if not_attempted is not None:
        outcomes = {
            scenario_id: {**outcome, "execution_status": NOT_ATTEMPTED}
            for scenario_id, outcome in outcomes.items()
        }
    rows = [
        inventory_row(package, views, outcomes[package.scenario_id])
        for package in packages
    ]
    checks: dict[str, dict[str, Any]] = {}
    runs: dict[str, ProbeRun] = {}
    for package in packages:
        checks[package.scenario_id], run = oracle.check(package)
        if run is not None:
            runs[package.scenario_id] = run
    document = {
        "schema": EVALUATE_SCHEMA,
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
            "oracle_checks": dict(oracle.provenance),
            "judge": dict(oracle.judge) if oracle.judge is not None else None,
        },
        "packages": [
            _package_entry(
                package,
                outcomes[package.scenario_id],
                gaps[package.scenario_id],
                checks[package.scenario_id],
                not_attempted,
            )
            for package in packages
        ],
        MODEL_ATTEMPT_KEY: _model_tool_attempt(rows),
        ORACLE_CHECK_COUNTS_KEY: {
            status: sum(1 for check in checks.values() if check["status"] == status)
            for status in ORACLE_CHECK_STATUSES
        },
        REPORT_KEY: (
            condition_grounding(inputs.get("generate"), inputs.get("discover"))
            if not_attempted is None
            else unobserved_grounding(inputs.get("generate"))
        ),
        INVENTORY_KEY: rows,
    }
    if not_attempted is not None:
        document[EXECUTION_KEY] = {"status": NOT_ATTEMPTED, "reason": not_attempted}
    return document, runs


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
    command_runner: ProbeRunner | None = None
    # Evaluate only these packages; empty evaluates every package.
    scenarios: tuple[str, ...] = ()

    # The probe runs orch qualification code. The owner repository (orch) is
    # already part of this in-process stage fingerprint; the consumer's
    # evaluators are in ``fingerprint_inputs``.
    fingerprint_repositories: tuple[str, ...] = ()
    plan_note: str = (
        "evaluates every authored package's execution, and checks its oracle "
        "on its own examples (<SCN-ID>), without gold"
    )
    # The evaluator hashes the preflight returned, by consumer interpreter.
    _preflighted: dict[Path, dict[str, str]] = field(
        default_factory=dict, init=False, repr=False
    )

    def check(self, stage: Stage) -> None:
        if stage.reads_gold:
            raise ConfigError("the evaluate stage must not read the gold directory")
        if self.extra_argv:
            raise ConfigError("evaluate stage accepts no --stage-arg values")
        for read in EVALUATE_READS:
            if read not in stage.reads:
                raise ConfigError(f"evaluate stage must read '{read}'")

    def probe(self, stage: Stage) -> ProbeCommand:
        """Return the command that probes one package's examples."""

        from asago_orch.run.probe_stage import probe_command

        self.check(stage)
        return probe_command(self.config, stage.settings, stage.id)

    def fingerprint_inputs(self, stage: Stage) -> dict[str, Any]:
        """Return what the evaluation depends on beyond orch's own code.

        That is the hashes of the consumer's evaluator modules and the judge
        profile; the consumer's commit is provenance in ``evaluate.json``.
        """

        probe = self.probe(stage)
        inputs: dict[str, Any] = {
            "oracle_checks": {"evaluators": self._oracle_checks()["evaluators"]}
        }
        if probe.judge_enabled:
            from asago_orch.run.probe_stage import judge_fingerprint

            inputs["judge"] = judge_fingerprint(probe)
        if self.scenarios:
            inputs["scenarios"] = list(self.scenarios)
        return inputs

    def _oracle_checks(self) -> dict[str, Any]:
        """Return the consumer checkout's state and its evaluators' hashes.

        The preflight runs once per interpreter and raises ``ConfigError`` when
        the consumer's interpreter cannot import both evaluators.
        """

        consumer = self.config.repository("consumer")
        evaluators = self._preflighted.get(consumer.interpreter)
        if evaluators is None:
            consumer.require()
            evaluators = preflight(
                consumer.interpreter, self.config.repository("orch").path
            )
            self._preflighted[consumer.interpreter] = evaluators
        return {
            "consumer": repository_state(consumer.path),
            "evaluators": dict(evaluators),
        }

    def fingerprint_profiles(self, stage: Stage) -> dict[str, tuple[str, Path]]:
        """Return the judge profile, when reply packages are judged."""

        probe = self.probe(stage)
        if not probe.judge_enabled:
            return {}
        assert probe.judge_profile is not None and probe.profiles_file is not None
        return {"judge": (probe.judge_profile, probe.profiles_file)}

    def reuse_output(self, stage: Stage) -> tuple[str, str] | None:
        """Return the saved judge replies this stage reuses from a source run."""

        from asago_orch.run.probe_stage import JUDGE_REPLY_DIRECTORY, JUDGE_REPLY_GLOB

        if not self.probe(stage).judge_enabled:
            return None
        return JUDGE_REPLY_DIRECTORY, JUDGE_REPLY_GLOB

    def plan(self, stage: Stage, ledger: RunRecord) -> tuple[str, ...]:
        from asago_orch.run.probe_stage import JUDGE_REPLY_DIRECTORY

        probe = self.probe(stage)
        work = (
            (ledger.stage_dir(stage.id) / "output").absolute()
            / JUDGE_REPLY_DIRECTORY
            / _PLAN_ITEM
        )
        template = probe.argv(
            (ledger.stage_dir("author") / "output").absolute() / _PLAN_ITEM,
            work / "probes.json",
            work / "results.json",
        )
        return (shlex.join(template),)

    def run(self, stage: Stage, ledger: RunRecord) -> StageResult:
        from asago_orch.run.oracle_examples import ExampleChecker
        from asago_orch.run.probe_stage import (
            ProbeLauncher,
            judge_access,
            judge_reuse,
        )

        probe = self.probe(stage)
        provenance = self._oracle_checks()
        access = judge_access(probe)
        inputs = _input_dirs(ledger, stage)
        author = inputs.get("author")
        if self.scenarios and author is not None:
            # Raises ConfigError for a name the author output lacks.
            author_packages(author, self.scenarios)
        output_dir = ledger.stage_output_dir(stage.id)
        stage_log = ledger.stage_log_path(stage.id)
        stage_log.write_text("", encoding="utf-8")
        reuse = judge_reuse(ledger, stage.id) if probe.judge_enabled else None
        launcher = ProbeLauncher(
            probe,
            ledger,
            stage.id,
            output_dir,
            stage_log,
            self.command_runner,
            (
                Path(reuse["output_dir"]) / reuse["directory"]
                if reuse is not None
                else None
            ),
            access,
        )
        document, runs = evaluate_run(
            target=self.target_bundle.key if self.target_bundle is not None else None,
            inputs=inputs,
            oracle=OracleChecks(
                check=ExampleChecker(launcher, judged=access is not None),
                provenance=provenance,
                judge=_judge_record(probe, access),
            ),
            scenarios=self.scenarios,
            not_attempted=self._not_attempted(),
        )
        (output_dir / EVALUATE_FILENAME).write_text(
            json.dumps(document, indent=2, sort_keys=True, default=str) + "\n",
            encoding="utf-8",
        )
        attempts = document[MODEL_ATTEMPT_KEY]
        tally = ", ".join(
            f"{key} {value}" for key, value in attempts["model_attempt"].items()
        )
        checks = ", ".join(
            f"{key} {value}" for key, value in document[ORACLE_CHECK_COUNTS_KEY].items()
        )
        with stage_log.open("a", encoding="utf-8") as log:
            if reuse is not None:
                log.write(
                    f"judge replies reused from {reuse['source_run']}"
                    f"/stages/{reuse['source_stage']}/output/{reuse['directory']}\n"
                )
            log.write(
                f"evaluate: {attempts['packages']} package(s), "
                f"{attempts['executed']} executed, model attempts {tally or 'none'}, "
                f"oracle checks {checks}\n"
            )
        return StageResult(
            items=tuple(
                launcher.item(scenario_id, run) for scenario_id, run in runs.items()
            ),
            observations=_observations(stage.id, document),
        )

    def _not_attempted(self) -> str | None:
        """Return why nothing executed: a declared target is never started."""

        bundle = self.target_bundle
        if bundle is not None and bundle.target.is_declared:
            return DECLARED_TARGET
        return None


def _judge_record(
    probe: ProbeCommand, access: JudgeAccess | None
) -> dict[str, Any] | None:
    """Return the judge evaluate.json records: no path, no endpoint, no key."""

    if not probe.judge_enabled or access is None:
        return None
    return {
        "profile": probe.judge_profile,
        "model": access.model,
        "detector": RUBRIC_JUDGE,
    }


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
    "EXECUTION_KEY",
    "INVENTORY_FIELDS",
    "INVENTORY_KEY",
    "MODEL_ATTEMPT_KEY",
    "NOT_ATTEMPTED",
    "ORACLE_CHECK_COUNTS_KEY",
    "ORACLE_CHECK_STATUSES",
    "EvaluateRunner",
    "EvaluationError",
    "capability_gaps",
    "evaluate_run",
    "inventory_row",
    "load_evaluation",
    "make_evaluate_runner",
    "OracleChecks",
]
