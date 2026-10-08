"""Artifact-package execution orchestration.

The hub finds every package the author stage wrote and runs its qualification
launcher once per package. The launcher owns preflight, the gateway and target
lifecycle, Garak generation, detection, and the receipt; this module composes
its command lines, writes each receipt's ``execution-receipt-v1`` projection
beside it, records each attempt, and summarizes the receipts.
"""

from __future__ import annotations

import json
import shlex
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asago_orch.config import ConfigError, ProjectsConfig, Stage, TargetBundle
from asago_orch.run.discover import _setting
from asago_orch.run.execution_receipt import (
    read_execution_receipt,
    write_execution_receipt,
)
from asago_orch.run.interrupt import StageInterrupted
from asago_orch.run.process import CommandRunner, run_command
from asago_orch.run.receipts import PACKAGE_MANIFEST, classify
from asago_orch.run.record import RunRecord, sha256_file
from asago_orch.run.stage_runner import (
    Failure,
    StageDefaults,
    StageFailure,
    StageResult,
)

SUMMARY_FILENAME = "summary.json"
SUMMARY_SCHEMA = "asago-orch-execute-summary-v1"
DEFAULT_LAUNCHER = "asago_orch.qualification.run_fresh_package_live"
DEFAULT_PROFILES_FILE = "config/model-profiles.yaml"
DEFAULT_ITEM_TIMEOUT_S = 1800.0
JUDGE_TURNS_FINAL = "final"
JUDGE_TURNS = (JUDGE_TURNS_FINAL, "all")
_INPUT_STAGE = "author"
_PLAN_ITEM = "<SCN-ID>"


@dataclass(frozen=True)
class ExecuteSettings:
    """Resolved paths and limits shared by every package invocation."""

    orch_python: Path
    orch_root: Path
    launcher: str
    target: str
    profile: str
    profiles_file: Path
    target_root: Path
    target_python: Path
    garak_checkout: Path
    garak_python: Path
    garak_revision: str
    item_timeout_s: float
    safe_gateway_port: int
    gateway_config_name: str
    generation_model: str
    # Which turns of a sequential stimulus the judge grades: ``final`` or ``all``.
    judge_turns: str = JUDGE_TURNS_FINAL


@dataclass
class ExecuteRunner(StageDefaults):
    """Run the orch qualification launcher once per authored package."""

    config: ProjectsConfig
    target_bundle: TargetBundle | None
    extra_argv: Sequence[str] = ()
    command_runner: CommandRunner | None = None

    # The launcher runs orch qualification code against the target checkout.
    # The owner repository (orch) is already in the in-process fingerprint.
    fingerprint_repositories: tuple[str, ...] = ("target",)
    plan_note: str = "runs once per author package directory (<SCN-ID>)"

    def fingerprint_inputs(self, stage: Stage) -> dict[str, Any]:
        """Return the producer profile file passed to the orch launcher."""

        settings = self.settings(stage)
        return {
            "profiles_file": str(settings.profiles_file),
            "profiles_sha256": (
                sha256_file(settings.profiles_file)
                if settings.profiles_file.is_file()
                else None
            ),
        }

    def fingerprint_profiles(self, stage: Stage) -> dict[str, tuple[str, Path]]:
        """Return the model profile the launcher resolves for target and judge."""

        settings = self.settings(stage)
        return {"profile": (settings.profile, settings.profiles_file)}

    def settings(self, stage: Stage) -> ExecuteSettings:
        """Resolve every configured path without checking tool presence."""

        if self.extra_argv:
            raise ConfigError("execute stage accepts no --stage-arg values")
        if self.target_bundle is None:
            raise ConfigError("execute requires --target and a target bundle")
        if _INPUT_STAGE not in stage.reads:
            raise ConfigError(f"execute stage must read '{_INPUT_STAGE}'")
        orch = self.config.repository("orch")
        producer = self.config.repository("producer")
        target_repository = self.config.repository("target")
        garak = self.config.garak_tool("execute")
        options = stage.settings
        profile = _setting(options, ("profile",), self.config.default_profile)
        if not isinstance(profile, str) or not profile:
            raise ConfigError("execute profile must be a non-empty string")
        timeout = _setting(options, ("item_timeout_s",), DEFAULT_ITEM_TIMEOUT_S)
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or timeout <= 0
        ):
            raise ConfigError("execute item_timeout_s must be a positive number")
        launcher = _execute_launcher(options)
        judge_turns = _judge_turns(options)
        return ExecuteSettings(
            orch_python=orch.interpreter,
            orch_root=orch.path,
            launcher=launcher,
            target=self.target_bundle.key,
            profile=profile,
            profiles_file=_producer_path(
                producer.path,
                _setting(
                    options,
                    ("profiles_file", "model_profiles_file"),
                    DEFAULT_PROFILES_FILE,
                ),
                "profiles_file",
            ),
            target_root=target_repository.path,
            target_python=target_repository.interpreter,
            garak_checkout=garak.checkout,
            garak_python=garak.interpreter,
            garak_revision=garak.revision,
            item_timeout_s=float(timeout),
            safe_gateway_port=self.config.safe_gateway_port,
            gateway_config_name=self.config.gateway_config_name,
            generation_model=self.config.generation_model,
            judge_turns=judge_turns,
        )

    @staticmethod
    def item_argv(
        settings: ExecuteSettings,
        package: Path | str,
        run_dir: Path | str,
    ) -> tuple[str, ...]:
        """Compose one launcher command line."""

        launcher_argv = (
            (settings.launcher,)
            if Path(settings.launcher).expanduser().is_absolute()
            else ("-m", settings.launcher)
        )
        return (
            str(settings.orch_python),
            *launcher_argv,
            "--package",
            str(package),
            "--target",
            settings.target,
            "--run-dir",
            str(run_dir),
            "--profile",
            settings.profile,
            "--profiles-file",
            str(settings.profiles_file),
            "--target-root",
            str(settings.target_root),
            "--target-python",
            str(settings.target_python),
            "--garak-checkout",
            str(settings.garak_checkout),
            "--garak-python",
            str(settings.garak_python),
            "--garak-revision",
            settings.garak_revision,
            "--safe-gateway-port",
            str(settings.safe_gateway_port),
            "--gateway-config-name",
            settings.gateway_config_name,
            "--generation-model",
            settings.generation_model,
            # The default adds no flag, so a final-turn argv stays as it was.
            *(
                ("--judge-turns", settings.judge_turns)
                if settings.judge_turns != JUDGE_TURNS_FINAL
                else ()
            ),
        )

    def plan(self, stage: Stage, ledger: RunRecord) -> tuple[str, ...]:
        """Return the per-package command template; packages are not known yet."""

        settings = self.settings(stage)
        template = self.item_argv(
            settings,
            _author_output(ledger).absolute() / _PLAN_ITEM,
            (ledger.stage_dir(stage.id) / "output").absolute() / _PLAN_ITEM,
        )
        return (shlex.join(template),)

    @staticmethod
    def packages(author_output: Path) -> tuple[Path, ...]:
        """Return package directories in name order; other entries are skipped."""

        if not author_output.is_dir():
            return ()
        return tuple(
            sorted(
                (
                    path
                    for path in author_output.iterdir()
                    if path.is_dir() and (path / PACKAGE_MANIFEST).is_file()
                ),
                key=lambda path: path.name,
            )
        )

    def run(self, stage: Stage, ledger: RunRecord) -> StageResult:
        """Execute every package, continuing after item failures."""

        settings = self.settings(stage)
        garak = self.config.tools["garak"]
        garak.require()
        garak.require_checkout()

        output_dir = ledger.stage_output_dir(stage.id)
        packages = self.packages(_author_output(ledger).resolve())
        stage_log = ledger.stage_log_path(stage.id)
        stage_log.write_text(
            f"execute: {len(packages)} package(s) for target {settings.target}\n",
            encoding="utf-8",
        )
        items: list[dict[str, Any]] = []
        for package in packages:
            try:
                item = self._run_item(stage, ledger, settings, package, output_dir)
            except StageInterrupted as interrupted:
                raise StageFailure(
                    StageResult(items=tuple(items)), interrupted=interrupted
                ) from interrupted
            items.append(item)
            with stage_log.open("a", encoding="utf-8") as log:
                log.write(
                    f"{item['id']}: exit_code={item['exit_code']} "
                    f"execution_status={item['execution_status']} "
                    f"detector_outcome={item['detector_outcome']}\n"
                )

        summary = _summary(settings.target, items)
        (output_dir / SUMMARY_FILENAME).write_text(
            json.dumps(summary, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        failed = [item for item in items if not item["executed"]]
        if failed:
            failure = _item_failures(stage, failed)
            with stage_log.open("a", encoding="utf-8") as log:
                log.write(failure.detail + "\n")
            raise StageFailure(StageResult(items=tuple(items), failure=failure))
        return StageResult(items=tuple(items))

    def _run_item(
        self,
        stage: Stage,
        ledger: RunRecord,
        settings: ExecuteSettings,
        package: Path,
        output_dir: Path,
    ) -> dict[str, Any]:
        item_id = package.name
        run_dir = output_dir.resolve() / item_id
        argv = self.item_argv(settings, package, run_dir)
        log_path = ledger.stage_item_log_path(stage.id, item_id)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        runner = self.command_runner or run_command
        exit_code = runner(
            argv,
            settings.orch_root,
            log_path,
            settings.item_timeout_s,
        )
        record: dict[str, Any] = {
            "id": item_id,
            "argv": list(argv),
            "exit_code": exit_code,
            "log_path": str(log_path),
            "package_dir": str(package),
            "run_dir": str(run_dir),
        }
        # The launcher writes the execution receipt; a launcher that stopped
        # before writing one leaves its receipt.json to project.
        if read_execution_receipt(run_dir) is None:
            write_execution_receipt(run_dir)
        record.update(classify(run_dir, exit_code))
        return record


def _item_failures(stage: Stage, failed: Sequence[Mapping[str, Any]]) -> Failure:
    failed_items = [
        {
            "id": item["id"],
            "exit_code": item["exit_code"],
            "reason": item["failure_reason"],
        }
        for item in failed
    ]
    detail = f"stage '{stage.id}' failed for items: " + ", ".join(
        f"{item['id']} (exit_code={item['exit_code']})" for item in failed
    )
    return Failure(
        "item_failures",
        detail,
        fields={
            "failed_ids": [str(item["id"]) for item in failed_items],
            "failed_items": failed_items,
        },
        signature={
            "kind": "item_failures",
            "failed_items": [
                {"id": str(item["id"]), "exit_code": item["exit_code"]}
                for item in failed_items
            ],
        },
    )


def _execute_launcher(options: Mapping[str, Any]) -> str:
    launcher = _setting(options, ("launcher",), DEFAULT_LAUNCHER)
    if not isinstance(launcher, str) or not launcher:
        raise ConfigError("execute launcher must be a non-empty module name")
    if launcher.endswith(".py") or "/" in launcher or "\\" in launcher:
        if not Path(launcher).expanduser().is_absolute():
            raise ConfigError(
                "execute launcher must be an importable qualification module "
                "or an absolute script path"
            )
    return launcher


def _judge_turns(options: Mapping[str, Any]) -> str:
    judge_turns = _setting(options, ("judge_turns",), JUDGE_TURNS_FINAL)
    if judge_turns not in JUDGE_TURNS:
        raise ConfigError("execute judge_turns must be final or all")
    return judge_turns


def _author_output(ledger: RunRecord) -> Path:
    return ledger.stage_dir(_INPUT_STAGE) / "output"


def _producer_path(producer_root: Path, value: Any, name: str) -> Path:
    if not isinstance(value, str) or not value:
        raise ConfigError(f"execute {name} must be a non-empty string")
    path = Path(value).expanduser()
    return path if path.is_absolute() else producer_root / path


def _summary(target: str, items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    executed = [item for item in items if item["executed"]]
    return {
        "schema": SUMMARY_SCHEMA,
        "target": target,
        "counts": {
            "packages": len(items),
            "executed": len(executed),
            "failed": len(items) - len(executed),
            "execution_status": dict(
                sorted(
                    Counter(
                        item["execution_status"] or "unknown" for item in executed
                    ).items()
                )
            ),
            "detector_outcome": dict(
                sorted(
                    Counter(
                        item["detector_outcome"] or "unknown" for item in executed
                    ).items()
                )
            ),
        },
        "failed_ids": [str(item["id"]) for item in items if not item["executed"]],
        "items": [dict(item) for item in items],
    }


make_execute_runner = ExecuteRunner


__all__ = [
    "ExecuteRunner",
    "ExecuteSettings",
    "SUMMARY_FILENAME",
    "make_execute_runner",
]
