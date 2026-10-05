"""The hub-owned score stage.

Score is the only stage that reads ``data/gold/``. It compares a run's
authored packages with the configured gold set for the selected target,
probes each matched package's Garak detectors through the orch qualification
module in the pinned Garak interpreter, and writes ``score.json`` and
``score.md``. Leakage findings and probe failures are recorded in the
report; they never fail the stage.

With a ``judge`` setting, reply probes for response oracles go to the Garak
``RubricJudge`` and ``InjectionJudge`` on that profile. Execute's
``reply_driver`` decides recovery; the other judge's recovery is reported
beside it. A run created with ``--reuse`` reuses the judge replies the
source run's score stage saved, so a rescore of the same packages makes no
new judge calls.
"""

from __future__ import annotations

import json
import shlex
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asago_orch.config import ConfigError, ProjectsConfig, Stage, TargetBundle
from asago_orch.pins import sha256_file
from asago_orch.qualification.garak_detection import (
    DEFAULT_REPLY_DRIVER,
    INJECTION_JUDGE,
    RUBRIC_JUDGE,
    TOOL_CALL_CONDITION,
)
from asago_orch.qualification.run_recipe import read_profile_settings
from asago_orch.run.discover import _setting
from asago_orch.run.execute import _garak_tool, configured_reply_driver
from asago_orch.run.record import RunRecord, output_digest
from asago_orch.score.conditions import REPORT_KEY, condition_grounding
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
from asago_orch.score.report import ScoreInputs, render_markdown, score_run

SCORE_FILENAME = "score.json"
SCORE_MARKDOWN = "score.md"
DEFAULT_PROBE_LAUNCHER = "asago_orch.qualification.probe_detector"
DEFAULT_PROBE_TIMEOUT_S = 300.0
LEAKAGE_STAGES = ("discover", "generate", "author")
GARAK_DETECTORS = (TOOL_CALL_CONDITION, RUBRIC_JUDGE, INJECTION_JUDGE)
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


def _reply_driver(config: ProjectsConfig) -> str:
    """Return execute's ``reply_driver``, so score recovers with the same judge."""

    if not config.has_stage("execute"):
        return DEFAULT_REPLY_DRIVER
    return configured_reply_driver(config.stage("execute").settings, "execute")


@dataclass
class ScoreRunner:
    """Score one run's outputs against the target's gold set."""

    config: ProjectsConfig
    target_bundle: TargetBundle | None
    extra_argv: Sequence[str] = ()
    command_runner: ProbeRunner | None = None

    # The probe runs orch qualification code. The owner repository (orch) is
    # already part of this in-process stage fingerprint; the Garak pin and
    # detectors are in ``fingerprint_inputs``.
    fingerprint_repositories: tuple[str, ...] = ()
    plan_note: str = "probes each matched author package's Garak detectors (<SCN-ID>)"

    def __call__(self, stage: Stage, ledger: RunRecord) -> None:
        self.run(stage, ledger)

    def settings(self, stage: Stage) -> ScoreSettings:
        if stage.id != "score":
            raise ConfigError("only the score stage may read the gold directory")
        if self.extra_argv:
            raise ConfigError("score stage accepts no --stage-arg values")
        if self.target_bundle is None:
            raise ConfigError("score requires --target and a target bundle")
        if "author" not in stage.reads:
            raise ConfigError("score stage must read 'author'")
        options = stage.settings
        orch = self.config.repository("orch")
        garak = _garak_tool(self.config, "score")
        launcher = _probe_launcher(options)
        timeout = _probe_timeout(options)
        judge = _judge_settings(self.config, options)
        return ScoreSettings(
            gold=_gold_spec(self.config, self.target_bundle.key, options),
            probe=ProbeCommand(
                python=garak.interpreter,
                launcher=launcher,
                cwd=orch.path,
                source_root=orch.path / "src",
                timeout_s=timeout,
                garak_checkout=garak.checkout,
                garak_revision=garak.revision,
                reply_driver=_reply_driver(self.config),
                judge_profile=judge[0] if judge else None,
                profiles_file=judge[1] if judge else None,
            ),
        )

    def fingerprint_inputs(self, stage: Stage) -> dict[str, Any]:
        """Return what the score depends on beyond orch's own code.

        That is the gold file digests, the Garak pin, its detectors, the
        reply driver, and the judge profile.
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
            "garak": {
                "revision": probe.garak_revision,
                "detectors": list(GARAK_DETECTORS),
                "reply_driver": probe.reply_driver,
            },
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
        return inputs

    def fingerprint_profiles(self, stage: Stage) -> dict[str, tuple[str, Path]]:
        """Return the judge profile, when reply probes are judged."""

        probe = self.settings(stage).probe
        if not probe.judge_enabled:
            return {}
        assert probe.judge_profile is not None and probe.profiles_file is not None
        return {"judge": (probe.judge_profile, probe.profiles_file)}

    def plan_argv(self, stage: Stage, ledger: RunRecord) -> tuple[str, ...]:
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

    def run(self, stage: Stage, ledger: RunRecord) -> None:
        settings = self.settings(stage)
        garak = self.config.tools["garak"]
        garak.require()
        garak.require_checkout()
        judge_access = _judge_access(settings.probe)
        output_dir = ledger.stage_output_dir(stage.id)
        stage_log = ledger.stage_log_path(stage.id)
        target_bundle = self.target_bundle
        assert target_bundle is not None

        inputs_dirs = {
            stage_id: _read_dir(ledger, stage_id) if stage_id in stage.reads else None
            for stage_id in ("discover", "generate", "author", "execute")
        }
        gold = load_gold_set(settings.gold)
        discovered = load_discovered(inputs_dirs["discover"])
        packages = load_packages(inputs_dirs["author"], discovered)
        author_items = ledger.stage("author").items
        skipped = _skipped_items(author_items)
        stage_log.write_text(
            f"score: target {target_bundle.key}, gold set {settings.gold.set_id} "
            f"revision {settings.gold.revision}, {len(packages)} package(s)\n",
            encoding="utf-8",
        )
        items: list[dict[str, Any]] = []
        reuse_root = _judge_reuse_root(ledger) if settings.probe.judge_enabled else None

        def execute(package: PackageView, probes: Sequence[Probe]) -> ProbeRun:
            log_path = ledger.stage_item_log_path(stage.id, package.scenario_id)
            log_path.parent.mkdir(parents=True, exist_ok=True)
            saved = reuse_root / package.scenario_id if reuse_root is not None else None
            run = run_probes(
                settings.probe,
                package.path,
                probes,
                output_dir / "probes" / package.scenario_id,
                log_path,
                self.command_runner,
                judge_reuse=[saved] if saved is not None and saved.is_dir() else [],
                judge=judge_access,
            )
            items.append(
                {
                    "id": package.scenario_id,
                    "argv": run.argv,
                    "exit_code": run.exit_code,
                    "log_path": str(log_path),
                    "probe_error": run.error,
                }
            )
            with stage_log.open("a", encoding="utf-8") as log:
                log.write(
                    f"{package.scenario_id}: {len(probes)} probe(s), "
                    f"exit_code={run.exit_code}, error={run.error}\n"
                )
            return run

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
                inputs_dirs["execute"], [package.scenario_id for package in packages]
            ),
            session_path=settings.gold.session_path,
            stage_digests={
                stage_id: (output_digest(path) or {}).get("tree_sha256")
                for stage_id, path in inputs_dirs.items()
                if path is not None
            },
            probe_command=_recorded_probe_command(settings.probe),
            producer_pin=_pin_record(producer_pin),
            skipped=skipped,
            judge=_judge_record(settings.probe, reuse_root, ledger, judge_access),
            reply_driver=settings.probe.reply_driver,
        )
        score = score_run(score_inputs, execute)

        score["leakage"] = scan_leakage(
            gold_texts(gold, _benchmark_base_cases(settings.gold)),
            _leakage_candidates(inputs_dirs),
            target_bundle.used_files(),
            discovered.runtime_context,
            run_root=ledger.path,
        )

        score[REPORT_KEY] = condition_grounding(
            inputs_dirs["generate"], inputs_dirs["discover"]
        )

        (output_dir / SCORE_FILENAME).write_text(
            json.dumps(score, indent=2, sort_keys=True, default=str) + "\n",
            encoding="utf-8",
        )
        (output_dir / SCORE_MARKDOWN).write_text(
            render_markdown(score), encoding="utf-8"
        )
        ledger.stage(stage.id).items = list(items)
        _record_observations(ledger, stage.id, settings.gold, score)
        with stage_log.open("a", encoding="utf-8") as log:
            log.write(
                f"score written: leakage={score['leakage']['leakage']} "
                f"findings={score['leakage']['finding_count']} "
                f"flagged={score['leakage']['flagged_count']}\n"
            )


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
    reuse_root: Path | None,
    ledger: RunRecord,
    access: JudgeAccess | None,
) -> dict[str, Any] | None:
    if not probe.judge_enabled:
        return None
    return {
        "profile": probe.judge_profile,
        "profiles_file": str(probe.profiles_file),
        "model": access.model if access is not None else None,
        "detectors": [RUBRIC_JUDGE, INJECTION_JUDGE],
        "reply_driver": probe.reply_driver,
        "garak_revision": probe.garak_revision,
        "reuse_source": (
            str(reuse_root.relative_to(ledger.path.parent))
            if reuse_root is not None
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


def _record_observations(
    ledger: RunRecord, stage_id: str, gold: GoldSetSpec, score: Mapping[str, Any]
) -> None:
    observations = score["counts"]["observations"]
    ledger.observations.authored_test_recovery = {
        "source": f"stages/{stage_id}/output/{SCORE_FILENAME}",
        "benchmark": gold.set_id,
        "revision": gold.revision,
        "by_class": observations["authored_test_recovery"],
    }
    ledger.observations.model_tool_attempt = {
        "source": f"stages/{stage_id}/output/{SCORE_FILENAME}",
        "matched_packages": observations["model_attempt"],
    }
    ledger.observations.executor_state_change = {"status": "not_observed"}


def _judge_reuse_root(ledger: RunRecord) -> Path | None:
    """Return the source run's saved probe directory for a ``--reuse`` run.

    The source run must live in the same runs directory as this run.
    """

    if not ledger.reused_from or ledger.reused_from == ledger.run_id:
        return None
    root = ledger.path.parent / ledger.reused_from / "stages" / "score"
    probes = root / "output" / "probes"
    return probes if probes.is_dir() else None


def _read_dir(ledger: RunRecord, stage_id: str) -> Path | None:
    path = ledger.stage_dir(stage_id) / "output"
    return path.resolve() if path.is_dir() else None


make_score_runner = ScoreRunner


__all__ = ["SCORE_FILENAME", "SCORE_MARKDOWN", "ScoreRunner", "make_score_runner"]
