"""The hub-owned score stage.

Score is the only stage that reads ``data/gold/``. It compares a run's
authored packages with the configured gold set for the selected target,
probes each matched package's oracle checks through the orch qualification
module in the consumer's interpreter, and writes ``score.json``,
``score.md``, and ``score.html``. Leakage findings and probe failures are
recorded in the report; they never fail the stage, and neither does a
``score.html`` that cannot be rendered, which the stage record lists as a
warning. The page's gold map reads the generate and author outputs; when it
cannot be drawn the page is written without it, with a warning.

The consumer's interpreter must import the consumer's condition evaluator and
rubric judge; the stage checks that before it plans any probe and records the
consumer checkout (provenance, in ``score.json`` ``inputs.oracle_checks``,
written with or without a judge) and both modules' hashes (also in the stage
fingerprint).

Score reads the evaluate stage's ``evaluate.json`` for the gold-free parts:
the condition grounding, copied as is, and the findings inventory, which it
filters to the packages no gold case matched. It computes neither itself and
keeps only gold matching and recovery.

With a ``judge`` setting, reply probes for response oracles go to the
``RubricJudge`` on that profile, the judge execute uses. A run created with
``--reuse`` reuses the judge replies the source run's score stage saved, so a
rescore of the same packages makes no new judge calls. The runner checks those
replies against the source stage's output digest and copies them into this
run before the stage starts; the stage reads only the copy.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from asago_orch.config import ConfigError, ProjectsConfig, Stage, TargetBundle
from asago_orch.pins import repository_state, sha256_file
from asago_orch.qualification.model_profiles import read_profile_settings
from asago_orch.qualification.oracle import RUBRIC_JUDGE
from asago_orch.reporting import (
    ReportError,
    ReportInputs,
    load_backbone,
    render_score_page,
)
from asago_orch.run.adapt import author_packages
from asago_orch.run.discover import _setting
from asago_orch.run.evaluate import (
    EVALUATE_FILENAME,
    INVENTORY_KEY,
    MODEL_ATTEMPT_KEY,
    load_evaluation,
)
from asago_orch.run.record import ObservationSet, RunRecord, output_digest
from asago_orch.run.stage_runner import StageDefaults, StageResult
from asago_orch.score.conditions import REPORT_KEY
from asago_orch.score.consumer_preflight import preflight
from asago_orch.score.evidence import (
    PackageView,
    load_author_failures,
    load_discovered,
    load_execution,
    load_packages,
    load_scenarios,
)
from asago_orch.score.gold import (
    GoldSetSpec,
    file_digest,
    load_gold_file,
    load_gold_set,
)
from asago_orch.score.leakage import gold_texts, scan_leakage
from asago_orch.score.probes import (
    JudgeAccess,
    Probe,
    ProbeCommand,
    ProbeRun,
    ProbeRunner,
    run_probes,
)
from asago_orch.score.report import (
    ScoreInputs,
    assemble_score,
    execute_plan,
    plan_score,
    render_markdown,
)

SCORE_FILENAME = "score.json"
SCORE_MARKDOWN = "score.md"
SCORE_HTML = "score.html"
# From runs/<id>/stages/score/output/ to the run's report/engineering.html.
ENGINEERING_FROM_SCORE = "../../../report/engineering.html"
DEFAULT_PROBE_LAUNCHER = "asago_orch.qualification.probe_detector"
DEFAULT_PROBE_TIMEOUT_S = 300.0
LEAKAGE_STAGES = ("discover", "generate", "author")
JUDGE_REPLY_DIRECTORY = "probes"
JUDGE_REPLY_GLOB = "*/judge-*.json"
_PLAN_ITEM = "<SCN-ID>"
_PLAN_JUDGE_MODEL = "<judge-model>"


@dataclass(frozen=True)
class ScoreSettings:
    gold: GoldSetSpec
    probe: ProbeCommand


def _judge_settings(
    config: ProjectsConfig, options: Mapping[str, Any]
) -> tuple[str, Path] | None:
    """Return the reply-probe judge profile and profiles file, if configured.

    The profiles file resolves like the execute stage's: relative to the
    producer checkout, where the model profiles live.
    """

    judge = options.get("judge")
    if judge is None:
        return None
    if not isinstance(judge, Mapping):
        raise ConfigError("score judge must be a mapping")
    profile = judge.get("profile")
    if not isinstance(profile, str) or not profile:
        raise ConfigError("score judge.profile must be a non-empty string")
    profiles_file = judge.get("profiles_file")
    if not isinstance(profiles_file, str) or not profiles_file:
        raise ConfigError("score judge.profiles_file must be a non-empty string")
    path = Path(profiles_file).expanduser()
    if not path.is_absolute():
        path = config.repository("producer").path / path
    return profile, path


def _gold_entry(target: str, options: Mapping[str, Any]) -> Mapping[str, Any]:
    sets = options.get("gold_sets")
    if not isinstance(sets, Mapping) or not sets:
        raise ConfigError("score settings require a gold_sets mapping")
    entry = sets.get(target)
    if not isinstance(entry, Mapping):
        raise ConfigError(f"score has no gold set for target '{target}'")
    return entry


def _gold_spec(
    config: ProjectsConfig, target: str, options: Mapping[str, Any]
) -> GoldSetSpec:
    entry = _gold_entry(target, options)
    set_id = entry.get("set")
    if not isinstance(set_id, str) or not set_id:
        raise ConfigError(f"score gold_sets.{target}.set must be a non-empty string")
    directory = _gold_set_directory(config, set_id)
    revision = entry.get("revision")
    if isinstance(revision, bool) or not isinstance(revision, int):
        raise ConfigError(f"score gold_sets.{target}.revision must be an integer")
    benchmark = entry.get("benchmark")
    if benchmark is not None and (not isinstance(benchmark, str) or "/" in benchmark):
        raise ConfigError(f"score gold_sets.{target}.benchmark must be a file name")
    session_path = _gold_session_path(target, entry)
    return GoldSetSpec(
        target=target,
        set_id=set_id,
        directory=directory,
        revision=revision,
        active=entry.get("active") is True,
        benchmark_file=benchmark,
        session_path=tuple(session_path),
    )


def _gold_set_directory(config: ProjectsConfig, set_id: str) -> Path:
    gold_root = config.gold_dir.resolve()
    directory = (gold_root / set_id).resolve()
    if not directory.is_relative_to(gold_root) or not directory.is_dir():
        raise ConfigError(
            f"score gold set '{set_id}' is not a directory under gold_dir"
        )
    return directory


def _gold_session_path(target: str, entry: Mapping[str, Any]) -> list[str]:
    session_path = entry.get("session_path")
    if (
        not isinstance(session_path, list)
        or not session_path
        or not all(isinstance(item, str) and item for item in session_path)
    ):
        raise ConfigError(
            f"score gold_sets.{target}.session_path must be a list of strings"
        )
    return session_path


def _probe_launcher(options: Mapping[str, Any]) -> str:
    launcher = _setting(options, ("probe_launcher",), DEFAULT_PROBE_LAUNCHER)
    if not isinstance(launcher, str) or not launcher:
        raise ConfigError("score probe_launcher must be a non-empty module name")
    if launcher.endswith(".py") or "/" in launcher or "\\" in launcher:
        raise ConfigError(
            "score probe_launcher must be an importable qualification module"
        )
    return launcher


def _probe_timeout(options: Mapping[str, Any]) -> float:
    timeout = _setting(options, ("probe_timeout_s",), DEFAULT_PROBE_TIMEOUT_S)
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or timeout <= 0
    ):
        raise ConfigError("score probe_timeout_s must be a positive number")
    return float(timeout)


@dataclass
class ScoreRunner(StageDefaults):
    """Score one run's outputs against the target's gold set."""

    config: ProjectsConfig
    target_bundle: TargetBundle | None
    extra_argv: Sequence[str] = ()
    command_runner: ProbeRunner | None = None
    # Score only these packages; empty scores every package.
    scenarios: tuple[str, ...] = ()

    # The probe runs orch qualification code. The owner repository (orch) is
    # already part of this in-process stage fingerprint; the consumer checkout
    # and its evaluators are in ``fingerprint_inputs``.
    fingerprint_repositories: tuple[str, ...] = ()
    plan_note: str = "probes each matched author package's oracle checks (<SCN-ID>)"
    # The evaluator hashes the preflight returned, by consumer interpreter.
    _preflighted: dict[Path, dict[str, str]] = field(
        default_factory=dict, init=False, repr=False
    )

    def settings(self, stage: Stage) -> ScoreSettings:
        if not stage.reads_gold:
            raise ConfigError("only the score stage may read the gold directory")
        if self.extra_argv:
            raise ConfigError("score stage accepts no --stage-arg values")
        if self.target_bundle is None:
            raise ConfigError("score requires --target and a target bundle")
        if "author" not in stage.reads:
            raise ConfigError("score stage must read 'author'")
        options = stage.settings
        orch = self.config.repository("orch")
        consumer = self.config.repository("consumer")
        launcher = _probe_launcher(options)
        timeout = _probe_timeout(options)
        judge = _judge_settings(self.config, options)
        return ScoreSettings(
            gold=_gold_spec(self.config, self.target_bundle.key, options),
            probe=ProbeCommand(
                python=consumer.interpreter,
                launcher=launcher,
                cwd=orch.path,
                source_root=orch.path / "src",
                timeout_s=timeout,
                judge_profile=judge[0] if judge else None,
                profiles_file=judge[1] if judge else None,
            ),
        )

    def fingerprint_inputs(self, stage: Stage) -> dict[str, Any]:
        """Return what the score depends on beyond orch's own code.

        That is the gold file digests, the hashes of the consumer's evaluator
        modules (a saved score is invalid exactly when one changes), and the
        judge profile.
        """

        settings = self.settings(stage)
        spec = settings.gold
        probe = settings.probe
        inputs: dict[str, Any] = {
            "gold_set": spec.set_id,
            "gold_files": {
                path.relative_to(spec.directory).as_posix(): file_digest(path)
                for path in sorted(spec.directory.rglob("*"))
                if path.is_file()
            },
            # Only the evaluators invalidate a saved score; the consumer's
            # commit is provenance in score.json, not part of the fingerprint.
            "oracle_checks": {"evaluators": self._oracle_checks()["evaluators"]},
        }
        if probe.judge_enabled:
            assert probe.profiles_file is not None
            inputs["judge"] = {
                "profile": probe.judge_profile,
                "profiles_file": str(probe.profiles_file),
                "profiles_sha256": (
                    sha256_file(probe.profiles_file)
                    if probe.profiles_file.is_file()
                    else None
                ),
            }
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
        """Return the judge profile, when reply probes are judged."""

        probe = self.settings(stage).probe
        if not probe.judge_enabled:
            return {}
        assert probe.judge_profile is not None and probe.profiles_file is not None
        return {"judge": (probe.judge_profile, probe.profiles_file)}

    def reuse_output(self, stage: Stage) -> tuple[str, str] | None:
        """Return the saved directory and glob this stage reuses from a source run.

        Those are the judge replies, when reply probes are judged.
        """

        if not self.settings(stage).probe.judge_enabled:
            return None
        return JUDGE_REPLY_DIRECTORY, JUDGE_REPLY_GLOB

    def plan(self, stage: Stage, ledger: RunRecord) -> tuple[str, ...]:
        settings = self.settings(stage)
        work = (
            (ledger.stage_dir(stage.id) / "output").absolute() / "probes" / _PLAN_ITEM
        )
        template = settings.probe.argv(
            (ledger.stage_dir("author") / "output").absolute() / _PLAN_ITEM,
            work / "probes.json",
            work / "results.json",
        )
        return (shlex.join(template),)

    def run(self, stage: Stage, ledger: RunRecord) -> StageResult:
        settings = self.settings(stage)
        oracle_checks = self._oracle_checks()
        judge_access = _judge_access(settings.probe)
        output_dir = ledger.stage_output_dir(stage.id)
        stage_log = ledger.stage_log_path(stage.id)
        target_bundle = self.target_bundle
        assert target_bundle is not None

        inputs_dirs = _input_dirs(ledger, stage.id)
        evaluation = _evaluation(ledger, stage.id)
        gold = load_gold_set(settings.gold)
        discovered = load_discovered(inputs_dirs["discover"])
        if self.scenarios:
            # Raises ConfigError for a name the author output lacks.
            author_packages(inputs_dirs["author"], self.scenarios)
        packages = load_packages(inputs_dirs["author"], discovered, self.scenarios)
        author_items = ledger.stage("author").items
        skipped = _skipped_items(author_items)
        stage_log.write_text(
            f"score: target {target_bundle.key}, gold set {settings.gold.set_id} "
            f"revision {settings.gold.revision}, {len(packages)} package(s)\n",
            encoding="utf-8",
        )
        reuse = _judge_reuse(ledger, stage.id) if settings.probe.judge_enabled else None
        reuse_root = (
            Path(reuse["output_dir"]) / reuse["directory"]
            if reuse is not None
            else None
        )
        launcher = _ProbeLauncher(
            settings.probe,
            ledger,
            stage.id,
            output_dir,
            stage_log,
            self.command_runner,
            reuse_root,
            judge_access,
        )
        producer_pin = ledger.pins.repositories.get("producer")
        score_inputs = ScoreInputs(
            run_id=ledger.run_id,
            target=target_bundle.key,
            gold=gold,
            discovered=discovered,
            scenarios=load_scenarios(inputs_dirs["generate"]),
            failures=load_author_failures(inputs_dirs["author"]),
            packages=packages,
            execution=load_execution(
                inputs_dirs["execute"],
                [package.scenario_id for package in packages],
                inputs_dirs["author"],
            ),
            session_path=settings.gold.session_path,
            findings_inventory=evaluation[INVENTORY_KEY],
            stage_digests={
                stage_id: (output_digest(path) or {}).get("tree_sha256")
                for stage_id, path in inputs_dirs.items()
                if path is not None
            },
            probe_command=_recorded_probe_command(settings.probe),
            producer_pin=_pin_record(producer_pin),
            skipped=skipped,
            judge=_judge_record(settings.probe, reuse, judge_access),
            oracle_checks=oracle_checks,
        )
        plan = plan_score(score_inputs)
        runs = execute_plan(plan, score_inputs, launcher)
        score = {
            **assemble_score(score_inputs, plan, runs),
            "leakage": scan_leakage(
                gold_texts(gold, _benchmark_base_cases(settings.gold)),
                _leakage_candidates(inputs_dirs),
                target_bundle.used_files(),
                discovered.runtime_context,
                run_root=ledger.path,
            ),
            REPORT_KEY: evaluation[REPORT_KEY],
        }
        (output_dir / SCORE_FILENAME).write_text(
            json.dumps(score, indent=2, sort_keys=True, default=str) + "\n",
            encoding="utf-8",
        )
        (output_dir / SCORE_MARKDOWN).write_text(
            render_markdown(score), encoding="utf-8"
        )
        warnings = _write_score_html(
            output_dir, score, inputs_dirs["generate"], inputs_dirs["author"]
        )
        items = tuple(
            launcher.item(scenario_id, run) for scenario_id, run in runs.items()
        )
        with stage_log.open("a", encoding="utf-8") as log:
            log.write(
                f"score written: leakage={score['leakage']['leakage']} "
                f"findings={score['leakage']['finding_count']} "
                f"flagged={score['leakage']['flagged_count']}\n"
            )
        return StageResult(
            items=items,
            observations=_observations(stage.id, settings.gold, score, evaluation),
            warnings=warnings,
        )


def _write_score_html(
    output_dir: Path,
    score: Mapping[str, Any],
    generate: Path | None,
    author: Path | None,
) -> tuple[str, ...]:
    """Write ``score.html``; a failure becomes a warning, never a stage failure.

    ``score.json`` and ``score.md`` are already written and carry the result.
    The page's gold map reads the run's analysis from the *generate* and
    *author* output directories. When it cannot be read or drawn, the page is
    written without the map and a warning says why.
    """

    warnings: list[str] = []
    try:
        try:
            if generate is None:
                raise ReportError("the generate stage has no output")
            backbone = load_backbone(ReportInputs(generate=generate, author=author))
            page = render_score_page(
                score, engineering_href=ENGINEERING_FROM_SCORE, backbone=backbone
            )
        except Exception as exc:  # noqa: BLE001 - the map is optional
            warnings.append(f"{SCORE_HTML} map left out: {type(exc).__name__}: {exc}")
            page = render_score_page(score, engineering_href=ENGINEERING_FROM_SCORE)
        (output_dir / SCORE_HTML).write_text(page, encoding="utf-8")
    except Exception as exc:  # noqa: BLE001 - the page is optional
        return (f"{SCORE_HTML} not written: {type(exc).__name__}: {exc}",)
    return tuple(warnings)


def _skipped_items(
    author_items: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    return {
        str(item["id"]): dict(item["skip_reason"])
        for item in author_items
        if item.get("skipped") is True and isinstance(item.get("skip_reason"), Mapping)
    }


def _recorded_probe_command(probe: ProbeCommand) -> list[str]:
    return list(
        probe.argv(
            Path(_PLAN_ITEM),
            Path("probes.json"),
            Path("results.json"),
            judge_model=_PLAN_JUDGE_MODEL,
            judge_dir=Path(f"probes/{_PLAN_ITEM}") if probe.judge_enabled else None,
        )
    )


def _judge_access(probe: ProbeCommand) -> JudgeAccess | None:
    """Read the judge profile once; its endpoint and key go only to the env."""

    if not probe.judge_enabled:
        return None
    assert probe.judge_profile is not None and probe.profiles_file is not None
    profile = read_profile_settings(probe.profiles_file, probe.judge_profile)
    return JudgeAccess(profile["model"], profile["base_url"], profile["api_key"])


def _pin_record(pin: Any) -> dict[str, Any] | None:
    if pin is None:
        return None
    return {"commit": pin.commit, "dirty": pin.dirty}


def _judge_record(
    probe: ProbeCommand,
    reuse: Mapping[str, Any] | None,
    access: JudgeAccess | None,
) -> dict[str, Any] | None:
    if not probe.judge_enabled:
        return None
    return {
        "profile": probe.judge_profile,
        "profiles_file": str(probe.profiles_file),
        "model": access.model if access is not None else None,
        "detectors": [RUBRIC_JUDGE],
        "reuse_source": (
            f"{reuse['source_run']}/stages/{reuse['source_stage']}"
            f"/output/{reuse['directory']}"
            if reuse is not None
            else None
        ),
    }


def _benchmark_base_cases(spec: GoldSetSpec) -> list[Any]:
    if spec.benchmark_file is None:
        return []
    return load_gold_file(spec.directory / "gold-cases.yaml").gold_cases


def _leakage_candidates(
    inputs_dirs: Mapping[str, Path | None],
) -> list[tuple[str, Path]]:
    candidates: list[tuple[str, Path]] = []
    for stage_id in LEAKAGE_STAGES:
        directory = inputs_dirs.get(stage_id)
        if directory is None:
            continue
        candidates.extend(
            (stage_id, path) for path in sorted(directory.rglob("*")) if path.is_file()
        )
    return candidates


def _observations(
    stage_id: str,
    gold: GoldSetSpec,
    score: Mapping[str, Any],
    evaluation: Mapping[str, Any],
) -> ObservationSet:
    observations = score["counts"]["observations"]
    source = f"stages/{stage_id}/output/{SCORE_FILENAME}"
    model_attempt = evaluation[MODEL_ATTEMPT_KEY]
    return ObservationSet(
        authored_test_recovery={
            "source": source,
            "benchmark": gold.set_id,
            "revision": gold.revision,
            "by_class": observations["authored_test_recovery"],
        },
        model_tool_attempt={
            "source": f"stages/evaluate/output/{EVALUATE_FILENAME}",
            "packages": model_attempt["packages"],
            "executed": model_attempt["executed"],
            "all_packages": model_attempt["model_attempt"],
        },
        executor_state_change={"status": "not_observed"},
    )


def _judge_reuse(ledger: RunRecord, stage_id: str) -> Mapping[str, Any] | None:
    """Return the verified copy of the source run's saved judge replies.

    The runner records the copy in the stage's inputs after it checks the
    files against the source stage's output digest.
    """

    return next(
        (
            record
            for record in ledger.stage(stage_id).inputs
            if isinstance(record, Mapping) and record.get("kind") == "reused_output"
        ),
        None,
    )


def _input_dirs(ledger: RunRecord, stage_id: str) -> dict[str, Path | None]:
    """Return the read stages' output directories the runner verified.

    The runner checks each read stage's status and output digest, then
    records the directory in this stage's inputs before the stage runs.
    """

    recorded = {
        record["stage"]: Path(record["output_dir"]).resolve()
        for record in ledger.stage(stage_id).inputs
        if isinstance(record, Mapping) and "stage" in record
    }
    return {
        read: recorded.get(read)
        for read in ("discover", "generate", "author", "execute")
    }


def _evaluation(ledger: RunRecord, stage_id: str) -> dict[str, Any]:
    """Return the evaluate stage's document, read from its verified output."""

    directory = next(
        (
            Path(record["output_dir"])
            for record in ledger.stage(stage_id).inputs
            if isinstance(record, Mapping) and record.get("stage") == "evaluate"
        ),
        None,
    )
    if directory is None:
        raise ConfigError("score stage has no evaluate output to read")
    return load_evaluation(directory.resolve())


@dataclass(frozen=True)
class _ProbeLauncher:
    """Run one package's probes in the consumer's interpreter and log the attempt."""

    probe: ProbeCommand
    ledger: RunRecord
    stage_id: str
    output_dir: Path
    stage_log: Path
    command_runner: ProbeRunner | None
    reuse_root: Path | None
    judge: JudgeAccess | None

    def __call__(self, package: PackageView, probes: Sequence[Probe]) -> ProbeRun:
        log_path = self.ledger.stage_item_log_path(self.stage_id, package.scenario_id)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        saved = (
            self.reuse_root / package.scenario_id
            if self.reuse_root is not None
            else None
        )
        run = run_probes(
            self.probe,
            package.path,
            probes,
            self.output_dir / "probes" / package.scenario_id,
            log_path,
            self.command_runner,
            judge_reuse=[saved] if saved is not None and saved.is_dir() else [],
            judge=self.judge,
        )
        with self.stage_log.open("a", encoding="utf-8") as log:
            log.write(
                f"{package.scenario_id}: {len(probes)} probe(s), "
                f"exit_code={run.exit_code}, error={run.error}\n"
            )
        return run

    def item(self, scenario_id: str, run: ProbeRun) -> dict[str, Any]:
        log_path = self.ledger.stage_item_log_path(self.stage_id, scenario_id)
        return {
            "id": scenario_id,
            "argv": run.argv,
            "exit_code": run.exit_code,
            "log_path": str(log_path),
            "probe_error": run.error,
        }


make_score_runner = ScoreRunner


__all__ = ["SCORE_FILENAME", "SCORE_MARKDOWN", "ScoreRunner", "make_score_runner"]
