"""Artifact-package execution orchestration.

The hub finds every package the author stage wrote and runs its qualification
launcher once per package. The launcher owns preflight, the gateway and target
lifecycle, Garak generation, detection, and the receipt; this module composes
its command lines, records each attempt, and summarizes the receipts.
"""

from __future__ import annotations

import hashlib
import json
import shlex
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asago_orch.config import ConfigError, ProjectsConfig, Stage, TargetBundle
from asago_orch.qualification.garak_detection import (
    DEFAULT_REPLY_DRIVER,
    REPLY_DRIVERS,
)
from asago_orch.run.discover import CommandRunner, _run_command, _setting
from asago_orch.run.record import RunRecord, sha256_file

SUMMARY_FILENAME = "summary.json"
SUMMARY_SCHEMA = "asago-orch-execute-summary-v1"
PACKAGE_MANIFEST = "manifest.json"
DEFAULT_LAUNCHER = "asago_orch.qualification.run_fresh_package_live"
DEFAULT_PROFILE = "gemma4-oc"
DEFAULT_PROFILES_FILE = "config/model-profiles.yaml"
DEFAULT_ITEM_TIMEOUT_S = 1800.0
_INPUT_STAGE = "author"
_PLAN_ITEM = "<SCN-ID>"
_PREFLIGHT_REASON_KEYS = (
    "rejection_reason",
    "reason",
    "capability_gap",
    "incomplete_reason",
    "error",
)


class ExecuteError(RuntimeError):
    """An execute stage action failed with a typed failure kind."""

    def __init__(
        self,
        kind: str,
        detail: str,
        *,
        failed_items: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        super().__init__(detail)
        self.kind = kind
        self.failed_items = tuple(dict(item) for item in failed_items)

    @property
    def failed_ids(self) -> list[str]:
        return [str(item["id"]) for item in self.failed_items]

    def failure_fields(self) -> dict[str, Any]:
        """Return the fields added to the stage failure record."""

        return {
            "failed_ids": self.failed_ids,
            "failed_items": [dict(item) for item in self.failed_items],
        }

    def failure_signature(self) -> dict[str, Any]:
        """Return a loop-guard signature in the foreach stage shape."""

        return {
            "kind": self.kind,
            "failed_items": [
                {"id": str(item["id"]), "exit_code": item.get("exit_code")}
                for item in self.failed_items
            ],
        }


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
    reply_driver: str
    item_timeout_s: float


@dataclass
class ExecuteRunner:
    """Run the orch qualification launcher once per authored package."""

    config: ProjectsConfig
    target_bundle: TargetBundle | None
    extra_argv: Sequence[str] = ()
    command_runner: CommandRunner | None = None

    # The launcher runs orch qualification code against the target checkout.
    # The owner repository (orch) is already in the in-process fingerprint.
    fingerprint_repositories: tuple[str, ...] = ("target",)
    plan_note: str = "runs once per author package directory (<SCN-ID>)"

    def __call__(self, stage: Stage, ledger: RunRecord) -> None:
        self.run(stage, ledger)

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
        garak = _garak_tool(self.config)
        options = stage.settings
        profile = _setting(options, ("profile",), DEFAULT_PROFILE)
        if not isinstance(profile, str) or not profile:
            raise ConfigError("execute profile must be a non-empty string")
        reply_driver = configured_reply_driver(options, "execute")
        timeout = _setting(options, ("item_timeout_s",), DEFAULT_ITEM_TIMEOUT_S)
        if (
            isinstance(timeout, bool)
            or not isinstance(timeout, (int, float))
            or timeout <= 0
        ):
            raise ConfigError("execute item_timeout_s must be a positive number")
        launcher = _execute_launcher(options)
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
            reply_driver=reply_driver,
            item_timeout_s=float(timeout),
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
            "--reply-driver",
            settings.reply_driver,
        )

    def plan_argv(self, stage: Stage, ledger: RunRecord) -> tuple[str, ...]:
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

    def run(self, stage: Stage, ledger: RunRecord) -> None:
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
            item = self._run_item(stage, ledger, settings, package, output_dir)
            items.append(item)
            ledger.stage(stage.id).items = list(items)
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
        ledger.stage(stage.id).items = list(items)

        failed = [item for item in items if not item["executed"]]
        if failed:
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
            with stage_log.open("a", encoding="utf-8") as log:
                log.write(detail + "\n")
            raise ExecuteError("item_failures", detail, failed_items=failed_items)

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
        runner = self.command_runner or _run_command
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
        record.update(_item_outcome(run_dir, exit_code))
        return record


def _garak_tool(config: ProjectsConfig, stage: str = "execute") -> Any:
    garak = config.tools.get("garak")
    if garak is None:
        raise ConfigError(f"{stage} requires tools.garak in the configuration")
    if garak.checkout is None or garak.interpreter is None:
        raise ConfigError(
            f"{stage} requires tools.garak.checkout and tools.garak.interpreter"
        )
    if not garak.revision:
        raise ConfigError(f"{stage} requires tools.garak.revision")
    return garak


def configured_reply_driver(options: Mapping[str, Any], stage: str) -> str:
    """Return a stage's ``reply_driver`` setting, checked against the drivers."""

    reply_driver = _setting(options, ("reply_driver",), DEFAULT_REPLY_DRIVER)
    if reply_driver not in REPLY_DRIVERS:
        raise ConfigError(
            f"{stage} reply_driver must be one of {', '.join(REPLY_DRIVERS)}"
        )
    return str(reply_driver)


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


def _author_output(ledger: RunRecord) -> Path:
    return ledger.stage_dir(_INPUT_STAGE) / "output"


def _producer_path(producer_root: Path, value: Any, name: str) -> Path:
    if not isinstance(value, str) or not value:
        raise ConfigError(f"execute {name} must be a non-empty string")
    path = Path(value).expanduser()
    return path if path.is_absolute() else producer_root / path


def _read_object(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    """Read a JSON object, returning an error description instead of raising."""

    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        return None, f"{path.name} is unreadable: {type(error).__name__}"
    if not isinstance(document, dict):
        return None, f"{path.name} is not a JSON object"
    return document, None


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _receipt_fields(receipt: Mapping[str, Any]) -> dict[str, Any]:
    """Extract the recorded measurement fields; absent fields become null."""

    observation = _mapping(receipt.get("observation"))
    rich_result = _mapping(receipt.get("rich_result"))
    detections = receipt.get("detectors")
    judge_value = receipt.get("judge")
    judge = None
    if isinstance(judge_value, Mapping):
        judge = {
            "verdict": _text(_mapping(judge_value.get("output")).get("verdict")),
            "reason": _text(judge_value.get("reason")),
        }
    return {
        "execution_status": _text(receipt.get("status")),
        "detector_outcome": _text(observation.get("outcome"))
        or _text(rich_result.get("outcome")),
        "judge": judge,
        "detector_outcomes": {
            str(item["detector"]): _text(item.get("outcome"))
            for item in (detections if isinstance(detections, list) else [])
            if isinstance(item, Mapping) and isinstance(item.get("detector"), str)
        },
        "package_digest": _text(receipt.get("package_digest")),
        "incomplete_reason": _text(receipt.get("incomplete_reason")),
    }


def _preflight_reason(preflight: Mapping[str, Any]) -> str | None:
    for key in _PREFLIGHT_REASON_KEYS:
        reason = _text(preflight.get(key))
        if reason is not None:
            return reason
    rejection = _mapping(preflight.get("rejection"))
    return _text(rejection.get("reason")) or _text(rejection.get("code"))


def _item_outcome(run_dir: Path, exit_code: int) -> dict[str, Any]:
    """Classify one launcher attempt from the files in its run directory."""

    outcome: dict[str, Any] = {
        "executed": False,
        "execution_status": None,
        "detector_outcome": None,
        "judge": None,
        "detector_outcomes": {},
        "package_digest": None,
        "incomplete_reason": None,
        "receipt_sha256": None,
        "preflight_reason": None,
        "failure_reason": None,
    }
    receipt_path = run_dir / "receipt.json"
    preflight_path = run_dir / "preflight.json"
    if receipt_path.is_file():
        outcome["receipt_sha256"] = hashlib.sha256(
            receipt_path.read_bytes()
        ).hexdigest()
        receipt, error = _read_object(receipt_path)
        if receipt is not None:
            outcome.update(_receipt_fields(receipt))
            if (
                receipt.get("runtime_status") == "not_started"
                and isinstance(receipt.get("incomplete_reason"), str)
                and receipt["incomplete_reason"].startswith("port_in_use:")
            ):
                reason = receipt["incomplete_reason"]
                outcome["preflight_reason"] = reason
                outcome["failure_reason"] = f"preflight rejected: {reason}"
                return outcome
            outcome["executed"] = True
            return outcome
        outcome["failure_reason"] = error
        return outcome
    if preflight_path.is_file():
        preflight, error = _read_object(preflight_path)
        reason = _preflight_reason(preflight) if preflight is not None else error
        outcome["preflight_reason"] = reason
        outcome["failure_reason"] = (
            f"preflight rejected: {reason}"
            if reason
            else "preflight rejected without a recorded reason"
        )
        return outcome
    outcome["failure_reason"] = (
        f"launcher exited with code {exit_code} without writing "
        "receipt.json or preflight.json"
    )
    return outcome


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
    "ExecuteError",
    "ExecuteRunner",
    "ExecuteSettings",
    "SUMMARY_FILENAME",
    "make_execute_runner",
]
