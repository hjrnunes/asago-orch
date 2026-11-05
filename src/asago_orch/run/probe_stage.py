"""The probe settings and launcher of the stages that probe packages' oracles.

Evaluate runs each package's oracle on the package's own examples; score runs
it on probes built from gold. Both start the orch ``oracle_test_detector`` module in
the consumer's interpreter, read the same ``probe_launcher``,
``probe_timeout_s`` and ``judge`` settings, and save one judge exchange per
judged probe under ``probes/<SCN-ID>/`` in their output. A run created with
``--reuse`` gets a verified copy of the source stage's saved exchanges, so the
same requests make no new judge call.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asago_orch.config import ConfigError, ProjectsConfig
from asago_orch.pins import sha256_file
from asago_orch.qualification.model_profiles import read_profile_settings
from asago_orch.run.discover import _setting
from asago_orch.run.record import RunRecord
from asago_orch.score.evidence import PackageView
from asago_orch.score.oracle_tests import (
    JudgeAccess,
    OracleTest,
    ProbeCommand,
    ProbeRun,
    ProbeRunner,
    run_probes,
)

DEFAULT_PROBE_LAUNCHER = "asago_orch.qualification.oracle_test_detector"
DEFAULT_PROBE_TIMEOUT_S = 300.0
JUDGE_REPLY_DIRECTORY = "probes"
JUDGE_REPLY_GLOB = "*/judge-*.json"


def judge_settings(
    config: ProjectsConfig, options: Mapping[str, Any], stage_id: str
) -> tuple[str, Path] | None:
    """Return the reply-probe judge profile and profiles file, if configured.

    The profiles file resolves like the execute stage's: relative to the
    producer checkout, where the model profiles live.
    """

    judge = options.get("judge")
    if judge is None:
        return None
    if not isinstance(judge, Mapping):
        raise ConfigError(f"{stage_id} judge must be a mapping")
    profile = judge.get("profile")
    if not isinstance(profile, str) or not profile:
        raise ConfigError(f"{stage_id} judge.profile must be a non-empty string")
    profiles_file = judge.get("profiles_file")
    if not isinstance(profiles_file, str) or not profiles_file:
        raise ConfigError(f"{stage_id} judge.profiles_file must be a non-empty string")
    path = Path(profiles_file).expanduser()
    if not path.is_absolute():
        path = config.repository("producer").path / path
    return profile, path


def probe_launcher(options: Mapping[str, Any], stage_id: str) -> str:
    launcher = _setting(options, ("probe_launcher",), DEFAULT_PROBE_LAUNCHER)
    if not isinstance(launcher, str) or not launcher:
        raise ConfigError(f"{stage_id} probe_launcher must be a non-empty module name")
    if launcher.endswith(".py") or "/" in launcher or "\\" in launcher:
        raise ConfigError(
            f"{stage_id} probe_launcher must be an importable qualification module"
        )
    return launcher


def probe_timeout(options: Mapping[str, Any], stage_id: str) -> float:
    timeout = _setting(options, ("probe_timeout_s",), DEFAULT_PROBE_TIMEOUT_S)
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or timeout <= 0
    ):
        raise ConfigError(f"{stage_id} probe_timeout_s must be a positive number")
    return float(timeout)


def probe_command(
    config: ProjectsConfig, options: Mapping[str, Any], stage_id: str
) -> ProbeCommand:
    """Return the probe command: orch's module run by the consumer's interpreter."""

    orch = config.repository("orch")
    launcher = probe_launcher(options, stage_id)
    timeout = probe_timeout(options, stage_id)
    judge = judge_settings(config, options, stage_id)
    return ProbeCommand(
        python=config.repository("consumer").interpreter,
        launcher=launcher,
        cwd=orch.path,
        source_root=orch.path / "src",
        timeout_s=timeout,
        judge_profile=judge[0] if judge else None,
        profiles_file=judge[1] if judge else None,
    )


def judge_fingerprint(probe: ProbeCommand) -> dict[str, Any] | None:
    """Return the judge profile's part of a stage fingerprint, if judged."""

    if not probe.judge_enabled:
        return None
    assert probe.profiles_file is not None
    return {
        "profile": probe.judge_profile,
        "profiles_file": str(probe.profiles_file),
        "profiles_sha256": (
            sha256_file(probe.profiles_file) if probe.profiles_file.is_file() else None
        ),
    }


def judge_access(probe: ProbeCommand) -> JudgeAccess | None:
    """Read the judge profile once; its endpoint and key go only to the env."""

    if not probe.judge_enabled:
        return None
    assert probe.judge_profile is not None and probe.profiles_file is not None
    profile = read_profile_settings(probe.profiles_file, probe.judge_profile)
    return JudgeAccess(profile["model"], profile["base_url"], profile["api_key"])


def judge_reuse(ledger: RunRecord, stage_id: str) -> Mapping[str, Any] | None:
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


@dataclass(frozen=True)
class ProbeLauncher:
    """Run one package's probes in the consumer's interpreter and log the attempt.

    The probe files and judge exchanges go to ``probes/<SCN-ID>/`` under
    ``output_dir``; the saved exchanges under ``reuse_root/<SCN-ID>/``, when
    there are any, replace identical judge requests.
    """

    probe: ProbeCommand
    ledger: RunRecord
    stage_id: str
    output_dir: Path
    stage_log: Path
    command_runner: ProbeRunner | None
    reuse_root: Path | None
    judge: JudgeAccess | None

    def __call__(self, package: PackageView, probes: Sequence[OracleTest]) -> ProbeRun:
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
            self.output_dir / JUDGE_REPLY_DIRECTORY / package.scenario_id,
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


__all__ = [
    "DEFAULT_PROBE_LAUNCHER",
    "DEFAULT_PROBE_TIMEOUT_S",
    "JUDGE_REPLY_DIRECTORY",
    "JUDGE_REPLY_GLOB",
    "ProbeLauncher",
    "judge_access",
    "judge_fingerprint",
    "judge_reuse",
    "judge_settings",
    "probe_command",
    "probe_launcher",
    "probe_timeout",
]
