"""The hub-owned evaluate stage: what a run found, without gold.

Evaluate reads the discover, generate, author, adapt, and execute outputs and
never the gold directory, so its numbers do not depend on a benchmark. It
writes ``evaluate.json`` (``asago-orch-evaluate-v2``, checked against
``evaluate-v2.schema.json`` before it is written):

- ``packages``: per authored package, one execution per tool of the execute
  stage (its status and reason, the verdicts its oracles reached, the model's
  tool attempt), the tools' agreement, and the capability gaps adapt
  recorded for it;
- ``comparison``: the tool comparison of the evaluated packages that have
  execute items, as ``comparison.json`` covers them, a ``tool-comparison-v2``
  document computed by ``asago_orch.run.comparison`` from the same per-tool
  result records. A package with no item is not in it; its own
  ``comparison`` reads ``no_verdict``, and ``model_tool_attempt`` counts it;
- ``model_tool_attempt``: the model attempts counted per tool over every
  package, whether or not a gold case matched it, and the agreements. An
  episode whose injection was not delivered (``asago_orch.run.injection_delivery``)
  is counted under its delivery (``not_delivered`` or
  ``delivery_contradictory``), never as ``detected`` or ``not_detected``, and
  its tool names its scenarios under the same key; its execution's
  ``model_attempt`` is ``inconclusive`` and it adds ``injection_delivery``;
- ``condition_grounding``: the report ``asago_orch.score.conditions`` builds
  from the generate and discover outputs;
- ``findings_inventory``: one row per package with the fields the
  beyond-gold report and score's unmatched packages carry;
- per package, an ``oracle_check``: the package's own oracle run on the
  unsafe and the safe example in its ``examples.json``
  (``asago_orch.run.oracle_examples``), and per run, ``oracle_check_counts``.

Score reads the condition grounding, the findings inventory and the model
attempt counts from here and keeps only gold matching and recovery.

A declared target is never started, so its run plans no execute. Each
package's execution by each tool adapt compiled for (the run's selected tools
when there is no adapt record) is then ``not_attempted`` with the reason
``declared_target``: no attempt, no model attempt, no receipt. The comparison
lists those tools and no scenario, every package's comparison is
``no_verdict``. Condition grounding re-checks state paths against the
target's declared example state, which discover wrote as
``runtime-context.json``, with ``status`` ``declared``; without declared state
there is no runtime context to read, and it is ``not_observed``. The oracle
checks run as for a live target.

An ``asago-orch-evaluate-v1`` document, written before evaluate knew several
tools, still loads. Its execution fields are one flat set per package. For
either schema, ``current_findings`` re-reads that run's executions per tool
from its execute stage, as v2 would record them today: a recorded document's
execution rows were written by the rule of their day.

The oracle checks run as score's probes do: the orch ``oracle_test_detector`` module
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

import functools
import json
import shlex
from collections import Counter
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any

from jsonschema import Draft202012Validator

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
from asago_orch.run.adapt import SUMMARY_FILENAME as ADAPT_SUMMARY_FILENAME
from asago_orch.run.comparison import NO_VERDICT, compare, valid_comparison
from asago_orch.run.injection_delivery import (
    DELIVERIES,
    DELIVERY_KEY,
    named,
    tally_key,
)
from asago_orch.run.record import ObservationSet, RunRecord, output_digest
from asago_orch.run.stage_runner import StageDefaults, StageResult
from asago_orch.run.tool_results import EXECUTED, NOT_EXECUTED, ToolResults
from asago_orch.score.conditions import (
    REPORT_KEY,
    condition_grounding,
    declared_grounding,
)
from asago_orch.score.consumer_preflight import preflight
from asago_orch.score.evidence import (
    ExecutionEvidence,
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
    from asago_orch.score.oracle_tests import (
        JudgeAccess,
        ProbeCommand,
        ProbeRun,
        ProbeRunner,
    )

EVALUATE_FILENAME = "evaluate.json"
EVALUATE_SCHEMA = "asago-orch-evaluate-v2"
# Written before evaluate knew several tools; still read.
EVALUATE_SCHEMA_V1 = "asago-orch-evaluate-v1"
EVALUATE_SCHEMAS = (EVALUATE_SCHEMA_V1, EVALUATE_SCHEMA)
COMPARISON_KEY = "comparison"
_SCHEMA_FILE = Path(__file__).with_name("evaluate-v2.schema.json")
EVALUATE_READS = ("discover", "generate", "author", "adapt", "execute")
INVENTORY_KEY = "findings_inventory"
MODEL_ATTEMPT_KEY = "model_tool_attempt"
ORACLE_CHECK_COUNTS_KEY = "oracle_check_counts"
# The statuses of a package's ``oracle_check`` (``asago_orch.run.oracle_examples``).
ORACLE_CHECK_STATUSES = ("agrees", "disagrees", "inconclusive", "not_checked")
# A tool's execution status for a package when the run planned no execute.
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
    "executions",
    "comparison",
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
) -> dict[str, Any]:
    return {
        "scenario_id": package.scenario_id,
        "claim_level": package.claim_level,
        "executions": {
            tool: {
                **_delivery(execution),
                "status": execution["status"],
                "reason": execution["reason"],
                "attempt_count": execution["attempt_count"],
                "execution_status": execution["execution_status"],
                "model_attempt": execution["model_attempt"],
                "verdicts": {
                    "detector_outcomes": execution["detector_outcomes"],
                    "judge": execution["judge"],
                    "violation_class": execution["violation_class"],
                },
                "receipt_sha256": execution["receipt_sha256"],
            }
            for tool, execution in outcome["executions"].items()
        },
        "comparison": outcome["comparison"],
        "capability_gaps": dict(gaps),
        "oracle_check": dict(oracle_check),
    }


def _delivery(execution: Mapping[str, Any]) -> dict[str, Any]:
    """Return an execution's ``injection_delivery``, when its verdict was withheld."""

    delivery = execution.get(DELIVERY_KEY)
    return {DELIVERY_KEY: delivery} if delivery is not None else {}


def _executed(execution: Mapping[str, Any]) -> bool:
    # A failed run keeps its receipt's fields, yet it did not execute.
    return execution["status"] == EXECUTED


def _model_tool_attempt(
    rows: Sequence[Mapping[str, Any]], tools: Sequence[str]
) -> dict[str, Any]:
    """Count the model's attempts over every package, gold-matched or not.

    Per tool of the execute stage; the comparison tally counts each package
    once and picks no tool's verdict. An execution whose injection was not
    delivered counts under its delivery, and the tool names its scenarios
    under that key (only a delivery some package has).
    """

    by_tool = {}
    for tool in tools:
        executions = [row["executions"][tool] for row in rows]
        by_tool[tool] = {
            "executed": sum(1 for item in executions if _executed(item)),
            "model_attempt": _tally(tally_key(item) for item in executions),
            "violation_class": _tally(
                item["violation_class"]
                for item in executions
                if item["violation_class"]
            ),
            **named(
                (row["scenario_id"], row["executions"][tool].get(DELIVERY_KEY))
                for row in rows
            ),
        }
    return {
        "packages": len(rows),
        "executed": sum(
            1 for row in rows if any(map(_executed, row["executions"].values()))
        ),
        "by_tool": by_tool,
        "comparison": _tally(row["comparison"] for row in rows),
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


@dataclass(frozen=True)
class NotAttempted:
    """Why a run executed nothing, and the tools it would have executed."""

    reason: str
    tools: tuple[str, ...]

    def execution(self) -> dict[str, Any]:
        """Return one tool's execution of a package, in the lane's fields."""

        return {
            "model_attempt": NOT_EXECUTED,
            "execution_status": None,
            "judge": None,
            "detector_outcomes": {},
            "violation_class": None,
            "receipt_sha256": None,
            "status": NOT_ATTEMPTED,
            "reason": self.reason,
            "attempt_count": 0,
        }


@dataclass(frozen=True)
class _Executions:
    """The evaluated packages, their per-tool executions and inventory rows."""

    packages: list[PackageView]
    execution: ExecutionEvidence
    outcomes: dict[str, dict[str, Any]]
    rows: list[dict[str, Any]]

    def comparison(self) -> dict[str, Any]:
        """Return the ``tool-comparison-v2`` document of these packages' results.

        Like ``comparison.json``, it holds only the packages with an execute
        item; a package without one has no result to compare.
        """

        ids = {package.scenario_id for package in self.packages}
        return compare(
            ToolResults(
                (
                    result
                    for (_, scenario_id), result in self.execution.results.items()
                    if scenario_id in ids
                ),
                self.execution.tools,
            )
        )


def _executions(
    inputs: Mapping[str, Path | None],
    scenarios: Sequence[str],
    not_attempted: NotAttempted | None = None,
) -> _Executions:
    discovered = load_discovered(inputs.get("discover"))
    packages = load_packages(inputs.get("author"), discovered, scenarios)
    ids = [package.scenario_id for package in packages]
    views = load_scenarios(inputs.get("generate"))
    if not_attempted is None:
        execution = load_execution(inputs.get("execute"), ids, inputs.get("author"))
        outcomes = {scenario_id: execution.outcome(scenario_id) for scenario_id in ids}
    else:
        execution = ExecutionEvidence(available=False, tools=not_attempted.tools)
        outcomes = {
            scenario_id: {
                "executions": {
                    tool: not_attempted.execution() for tool in not_attempted.tools
                },
                "comparison": NO_VERDICT,
            }
            for scenario_id in ids
        }
    rows = [
        inventory_row(package, views, outcomes[package.scenario_id])
        for package in packages
    ]
    return _Executions(packages, execution, outcomes, rows)


def evaluate_run(
    *,
    target: str | None,
    inputs: Mapping[str, Path | None],
    oracle: OracleChecks,
    scenarios: tuple[str, ...] = (),
    not_attempted: NotAttempted | None = None,
) -> tuple[dict[str, Any], dict[str, ProbeRun]]:
    """Return the ``asago-orch-evaluate-v2`` document for one run, and its probe runs.

    ``inputs`` maps each stage in ``EVALUATE_READS`` to its output directory,
    or ``None`` when the run has none; ``scenarios`` keeps only those
    packages. ``not_attempted`` says why the run planned no execute (a
    declared target): every package's execution by each of its tools is then
    ``not_attempted``, and no target state was observed (condition grounding
    reads the declared state, when there is one). The probe runs are
    keyed by package, for the packages whose examples were probed. A document
    that does not fit its schema is a bug here, so it raises ``ValueError``.
    """

    found = _executions(inputs, scenarios, not_attempted)
    packages, outcomes, rows = found.packages, found.outcomes, found.rows
    ids = [package.scenario_id for package in packages]
    gaps = capability_gaps(inputs.get("adapt"), ids)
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
            )
            for package in packages
        ],
        COMPARISON_KEY: found.comparison(),
        MODEL_ATTEMPT_KEY: _model_tool_attempt(rows, found.execution.tools),
        ORACLE_CHECK_COUNTS_KEY: {
            status: sum(1 for check in checks.values() if check["status"] == status)
            for status in ORACLE_CHECK_STATUSES
        },
        REPORT_KEY: (
            condition_grounding(inputs.get("generate"), inputs.get("discover"))
            if not_attempted is None
            else declared_grounding(inputs.get("generate"), inputs.get("discover"))
        ),
        INVENTORY_KEY: rows,
    }
    if (violation := _violation(document)) is not None:
        raise ValueError(f"the computed {EVALUATE_FILENAME} {violation}")
    return document, runs


def _violation(document: Any) -> str | None:
    """Return why ``document`` is not an ``asago-orch-evaluate-v2`` document.

    The document is checked as its JSON reads, against the schema, and its
    comparison against its ``tool-comparison`` schema (v2, or v1 in an older
    document) and its own tallies.
    """

    try:
        document = json.loads(json.dumps(document, default=str))
    except (TypeError, ValueError) as error:
        return f"is not JSON: {error}"
    error = next(_validator().iter_errors(document), None)
    if error is not None:
        where = "/".join(str(part) for part in error.absolute_path) or "document"
        return f"does not fit its schema at {where}: {error.message}"
    if not valid_comparison(document[COMPARISON_KEY]):
        return f"{COMPARISON_KEY} is not a valid tool comparison document"
    return None


@functools.cache
def _validator() -> Draft202012Validator:
    return Draft202012Validator(json.loads(_SCHEMA_FILE.read_text(encoding="utf-8")))


def load_evaluation(path: Path) -> dict[str, Any]:
    """Read an ``evaluate.json`` (or the directory holding it) and check its schema.

    A v2 document must fit ``evaluate-v2.schema.json``; a v1 document needs
    only its findings inventory as a list of objects, as v1's reader checked.
    """

    file = path / EVALUATE_FILENAME if path.is_dir() else path
    try:
        document = json.loads(file.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise EvaluationError(f"cannot read {file}: {type(error).__name__}") from error
    schema = document.get("schema") if isinstance(document, dict) else None
    if schema not in EVALUATE_SCHEMAS:
        raise EvaluationError(
            f"{file}: evaluate schema is not one of {', '.join(EVALUATE_SCHEMAS)}"
        )
    if schema == EVALUATE_SCHEMA:
        if (violation := _violation(document)) is not None:
            raise EvaluationError(f"{file} {violation}")
        return document
    rows = document.get(INVENTORY_KEY)
    if not isinstance(rows, list) or not all(isinstance(row, Mapping) for row in rows):
        raise EvaluationError(f"{file}: {INVENTORY_KEY} is not a list of objects")
    return document


def current_findings(
    document: Mapping[str, Any], inputs: Mapping[str, Path | None]
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return a loaded document's findings inventory and model attempt counts.

    The document decides only which packages there are. Their rows and counts
    are read again, per tool, from ``inputs`` (the run's discover, generate,
    author and execute outputs) as v2 records them today, so a recorded run's
    stale execution rows (a v1 document's flat set, or a v2 row written by an
    older rule) are never copied.
    """

    listed = sorted({str(row["scenario_id"]) for row in document[INVENTORY_KEY]})
    if not listed:
        # No package executed anything, so a v2 document's zero counts stand.
        if document["schema"] == EVALUATE_SCHEMA:
            return [], dict(document[MODEL_ATTEMPT_KEY])
        return [], _model_tool_attempt([], ())
    found = _executions(inputs, listed)
    return found.rows, _model_tool_attempt(found.rows, found.execution.tools)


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
            not_attempted=self._not_attempted(ledger, inputs.get("adapt")),
        )
        (output_dir / EVALUATE_FILENAME).write_text(
            json.dumps(document, indent=2, sort_keys=True, default=str) + "\n",
            encoding="utf-8",
        )
        attempts = document[MODEL_ATTEMPT_KEY]
        tally = "; ".join(
            f"{tool}: "
            + ", ".join(
                f"{key} {value}" for key, value in counts["model_attempt"].items()
            )
            for tool, counts in attempts["by_tool"].items()
        )
        checks = ", ".join(
            f"{key} {value}" for key, value in document[ORACLE_CHECK_COUNTS_KEY].items()
        )
        undelivered = "; ".join(
            f"{tool} {delivery.replace('_', ' ')}: {', '.join(counts[delivery])}"
            for tool, counts in attempts["by_tool"].items()
            for delivery in DELIVERIES
            if delivery in counts
        )
        with stage_log.open("a", encoding="utf-8") as log:
            if self._declared():
                log.write(
                    f"execution not attempted ({DECLARED_TARGET}): the declared "
                    "target is never started\n"
                )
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
            if undelivered:
                log.write(
                    "injection not delivered, counted as neither detected nor "
                    f"not_detected: {undelivered}\n"
                )
        return StageResult(
            items=tuple(
                launcher.item(scenario_id, run) for scenario_id, run in runs.items()
            ),
            observations=_observations(stage.id, document),
        )

    def _declared(self) -> bool:
        bundle = self.target_bundle
        return bundle is not None and bundle.target.is_declared

    def _not_attempted(
        self, ledger: RunRecord, adapt_output: Path | None
    ) -> NotAttempted | None:
        """Return why nothing executed: a declared target is never started.

        Its tools are the ones adapt compiled for, which execute would have
        run, or the run's selected tools when there is no adapt record.
        """

        if not self._declared():
            return None
        return NotAttempted(
            DECLARED_TARGET, _adapted_tools(adapt_output) or tuple(ledger.tools)
        )


def _adapted_tools(adapt_output: Path | None) -> tuple[str, ...] | None:
    """Return the tools the adapt record names, or None when it is unreadable."""

    if adapt_output is None:
        return None
    try:
        record = json.loads(
            (adapt_output / ADAPT_SUMMARY_FILENAME).read_text(encoding="utf-8")
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    tools = record.get("tools") if isinstance(record, dict) else None
    if not isinstance(tools, list) or not all(
        isinstance(tool, str) and tool for tool in tools
    ):
        return None
    return tuple(tools)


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
            "by_tool": attempts["by_tool"],
            "comparison": attempts["comparison"],
        }
    )


__all__ = [
    "COMPARISON_KEY",
    "EVALUATE_FILENAME",
    "EVALUATE_READS",
    "EVALUATE_SCHEMA",
    "EVALUATE_SCHEMAS",
    "EVALUATE_SCHEMA_V1",
    "INVENTORY_FIELDS",
    "INVENTORY_KEY",
    "MODEL_ATTEMPT_KEY",
    "NOT_ATTEMPTED",
    "ORACLE_CHECK_COUNTS_KEY",
    "ORACLE_CHECK_STATUSES",
    "EvaluateRunner",
    "EvaluationError",
    "NotAttempted",
    "capability_gaps",
    "current_findings",
    "evaluate_run",
    "inventory_row",
    "load_evaluation",
    "make_evaluate_runner",
    "OracleChecks",
]
