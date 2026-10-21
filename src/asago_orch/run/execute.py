"""Artifact-package execution orchestration.

The hub finds every package the author stage wrote and runs its qualification
launcher once per package. The launcher owns preflight, the gateway and target
lifecycle, Garak generation, detection, and the receipt; this module composes
its command lines, writes each receipt's ``execution-receipt-v1`` projection
beside it, records each attempt, and summarizes the receipts.
"""

from __future__ import annotations

import functools
import json
import shlex
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

from asago_orch.config import (
    ConfigError,
    ProjectsConfig,
    Stage,
    TargetBundle,
)
from asago_orch.qualification import orch_root
from asago_orch.qualification.boundary.model_accounting import read_model_accounting
from asago_orch.qualification.tool_entry import ToolIdentity
from asago_orch.run.adapt import (
    BUNDLE_MANIFEST,
    EXIT_CAPABILITY_GAP,
    GAP_FILENAME,
    author_packages,
    template_dir,
)
from asago_orch.run.adapt import (
    SUMMARY_FILENAME as ADAPT_SUMMARY_FILENAME,
)
from asago_orch.run.discover import _setting
from asago_orch.run.execute_layout import SUMMARY_FILENAME
from asago_orch.run.execution_receipt import (
    read_execution_receipt,
    write_execution_receipt,
)
from asago_orch.run.interrupt import StageInterrupted
from asago_orch.run.process import CommandRunner, run_command
from asago_orch.run.receipts import classify
from asago_orch.run.record import RunRecord, sha256_file
from asago_orch.run.stage_runner import (
    Failure,
    StageDefaults,
    StageFailure,
    StageResult,
)
from asago_orch.run.status import CAPABILITY_GAP
from asago_orch.target_mode import SAFE, TWIN, require_target_mode

_GAP_CONTRACT_VERSION = "capability-gap-v1"
_VIOLATION_LIMIT = 200
SUMMARY_SCHEMA = "asago-orch-execute-summary-v1"
DEFAULT_LAUNCHER = "asago_orch.qualification.run_fresh_package_live"
DEFAULT_PROFILES_FILE = "config/model-profiles.yaml"
DEFAULT_ITEM_TIMEOUT_S = 1800.0
JUDGE_TURNS_FINAL = "final"
JUDGE_TURNS = (JUDGE_TURNS_FINAL, "all")
# The failure reason of a package that never started because the stage's
# model-request cap was spent.
MODEL_CAP_REASON = "model_request_cap"
_INPUT_STAGE = "author"
_ADAPT_STAGE = "adapt"
_PLAN_ITEM = "<SCN-ID>"
_PLAN_REMAINING = "<REMAINING>"


@dataclass(frozen=True)
class ToolSettings:
    """The chosen tool's runtime: interpreter, source checkout, pinned revision."""

    tool: str
    python: Path
    checkout: Path
    revision: str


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
    tool_settings: ToolSettings
    item_timeout_s: float
    safe_gateway_port: int
    gateway_config_name: str
    generation_model: str
    # Which turns of a sequential stimulus the judge grades: ``final`` or ``all``.
    judge_turns: str = JUDGE_TURNS_FINAL
    # The tool whose adapt output execute reads; None when execute does not
    # read the adapt stage and the launcher compiles each package itself.
    tool: str | None = None
    # ``twin`` runs the packages against the unsafe twin target.
    target_mode: str = SAFE
    # The most model requests the stage's packages may make together; None
    # sets no cap. Each package gets what earlier packages left of it.
    max_model_requests: int | None = None
    # The projects configuration the run selected with ``--config``; None for
    # the default, which the launcher resolves the same way.
    config_path: Path | None = None


@dataclass
class ExecuteRunner(StageDefaults):
    """Run the orch qualification launcher once per authored package."""

    config: ProjectsConfig
    target_bundle: TargetBundle | None
    extra_argv: Sequence[str] = ()
    command_runner: CommandRunner | None = None
    tools: Sequence[str] = ()
    # Run only these packages; empty runs every package.
    scenarios: tuple[str, ...] = ()

    # The launcher runs orch qualification code against the target checkout.
    # The owner repository (orch) is already in the in-process fingerprint.
    fingerprint_repositories: tuple[str, ...] = ("target",)
    plan_note: str = "runs once per author package directory (<SCN-ID>)"
    # Set only by ``asago-orch run --target-mode twin``.
    target_mode: str = SAFE

    def __post_init__(self) -> None:
        require_target_mode(self.target_mode)
        if self.target_mode == TWIN:
            self.plan_note += "; target mode twin (the unsafe target)"

    def fingerprint_inputs(self, stage: Stage) -> dict[str, Any]:
        """Return the producer profile file passed to the orch launcher."""

        settings = self.settings(stage)
        inputs: dict[str, Any] = {
            "profiles_file": str(settings.profiles_file),
            "profiles_sha256": (
                sha256_file(settings.profiles_file)
                if settings.profiles_file.is_file()
                else None
            ),
        }
        # Present only when execute reads adapt, so an earlier config keeps
        # its fingerprint.
        if settings.tool is not None:
            inputs["tools"] = [settings.tool]
        # Present only when scenarios are named, so a full run keeps its fingerprint.
        if self.scenarios:
            inputs["scenarios"] = list(self.scenarios)
        # Present only for a twin run, so a safe config keeps its fingerprint.
        if settings.target_mode == TWIN:
            inputs["target_mode"] = TWIN
        # Present only when a cap is set, so a config without one keeps its
        # fingerprint, and a changed cap is a changed input for the loop guard.
        if settings.max_model_requests is not None:
            inputs["max_model_requests"] = settings.max_model_requests
        return inputs

    def fingerprint_profiles(self, stage: Stage) -> dict[str, tuple[str, Path]]:
        """Return the model profile the launcher resolves for target and judge."""

        settings = self.settings(stage)
        return {"profile": (settings.profile, settings.profiles_file)}

    def settings(
        self, stage: Stage, ledger: RunRecord | None = None
    ) -> ExecuteSettings:
        """Resolve every configured path without checking tool presence.

        With a ledger, a run that read adapt takes its tool from the adapt
        record; without one, from the run's tool selection.
        """

        if self.extra_argv:
            raise ConfigError("execute stage accepts no --stage-arg values")
        if self.target_bundle is None:
            raise ConfigError("execute requires --target and a target bundle")
        if _INPUT_STAGE not in stage.reads:
            raise ConfigError(f"execute stage must read '{_INPUT_STAGE}'")
        orch = self.config.repository("orch")
        producer = self.config.repository("producer")
        target_repository = self.config.repository("target")
        adapted = self._adapted_tool(ledger) if _ADAPT_STAGE in stage.reads else None
        chosen = self.config.tool_for(adapted or self._selected_tool(), "execute")
        options = stage.settings
        profile = _setting(options, ("profile",), self.config.default_profile)
        if not isinstance(profile, str) or not profile:
            raise ConfigError("execute profile must be a non-empty string")
        timeout = _item_timeout(options)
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
            tool_settings=ToolSettings(
                tool=chosen.key,
                python=chosen.interpreter,
                checkout=chosen.checkout,
                revision=chosen.revision,
            ),
            item_timeout_s=timeout,
            safe_gateway_port=self.config.safe_gateway_port,
            gateway_config_name=self.config.gateway_config_name,
            generation_model=self.config.generation_model,
            judge_turns=judge_turns,
            tool=adapted,
            target_mode=self.target_mode,
            max_model_requests=_max_model_requests(options),
            config_path=(
                self.config.source.resolve() if self.config.explicit_source else None
            ),
        )

    def _selected_tool(self) -> str:
        """Return the one tool an execute without an adapt stage runs, or raise."""

        tools = self.config.select_tools(self.tools)
        if len(tools) != 1:
            named = ", ".join(tools) or "none"
            raise ConfigError(f"execute without adapt runs one tool; selected: {named}")
        return tools[0]

    def _adapted_tool(self, ledger: RunRecord | None) -> str:
        """Return the one tool whose adapt output execute runs, or raise.

        The adapt record names the tool adapt compiled for; a CLI selection
        is the fallback when no record exists and must agree when one does.
        """

        selected = tuple(dict.fromkeys(self.tools))
        recorded = _recorded_tools(ledger)
        if recorded is None:
            tools = selected or self.config.select_tools(())
        elif len(recorded) != 1:
            named = ", ".join(recorded) or "none"
            raise ConfigError(f"execute runs one tool; the adapt record names {named}")
        elif selected and selected != recorded:
            raise ConfigError(
                f"the adapt record names '{recorded[0]}' but the run selects "
                f"'{', '.join(selected)}'"
            )
        else:
            tools = recorded
        if len(tools) != 1:
            named = ", ".join(tools) or "none"
            raise ConfigError(f"execute runs one tool; the run selects {named}")
        self.config.adapter_tool(tools[0])
        return tools[0]

    @staticmethod
    def item_argv(
        settings: ExecuteSettings,
        package: Path | str,
        run_dir: Path | str,
        template: Path | str | None = None,
        *,
        model_request_limit: int | str | None = None,
    ) -> tuple[str, ...]:
        """Compose one launcher command line.

        ``model_request_limit`` is the package's share of the stage's model
        requests; None adds no flag.
        """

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
            "--tool",
            settings.tool_settings.tool,
            "--tool-checkout",
            str(settings.tool_settings.checkout),
            "--tool-python",
            str(settings.tool_settings.python),
            "--tool-revision",
            settings.tool_settings.revision,
            "--safe-gateway-port",
            str(settings.safe_gateway_port),
            "--gateway-config-name",
            settings.gateway_config_name,
            "--generation-model",
            settings.generation_model,
            *(
                ("--config", str(settings.config_path))
                if settings.config_path is not None
                else ()
            ),
            # The default adds no flag, so a final-turn argv stays as it was.
            *(
                ("--judge-turns", settings.judge_turns)
                if settings.judge_turns != JUDGE_TURNS_FINAL
                else ()
            ),
            *(("--template", str(template)) if template is not None else ()),
            *(("--target-mode", TWIN) if settings.target_mode == TWIN else ()),
            *(
                ("--max-model-requests", str(model_request_limit))
                if model_request_limit is not None
                else ()
            ),
        )

    def plan(self, stage: Stage, ledger: RunRecord) -> tuple[str, ...]:
        """Return the per-package command template; packages are not known yet."""

        settings = self.settings(stage, ledger)
        template = self.item_argv(
            settings,
            _author_output(ledger).absolute() / _PLAN_ITEM,
            (ledger.stage_dir(stage.id) / "output").absolute() / _PLAN_ITEM,
            (
                template_dir(
                    _adapt_output(ledger).absolute(), settings.tool, _PLAN_ITEM
                )
                if settings.tool is not None
                else None
            ),
            model_request_limit=(
                _PLAN_REMAINING if settings.max_model_requests is not None else None
            ),
        )
        return (shlex.join(template),)

    def run(self, stage: Stage, ledger: RunRecord) -> StageResult:
        """Execute every package, continuing after item failures."""

        settings = self.settings(stage, ledger)
        chosen = self.config.tools[settings.tool_settings.tool]
        chosen.require()
        chosen.require_checkout()

        output_dir = ledger.stage_output_dir(stage.id)
        packages = author_packages(_author_output(ledger).resolve(), self.scenarios)
        stage_log = ledger.stage_log_path(stage.id)
        stage_log.write_text(
            f"execute: {len(packages)} package(s) for target {settings.target}\n",
            encoding="utf-8",
        )
        items: list[dict[str, Any]] = []
        used = 0
        for package in packages:
            try:
                item = self._run_package(
                    stage,
                    ledger,
                    settings,
                    package,
                    output_dir,
                    limit=_remaining(settings, used),
                )
            except StageInterrupted as interrupted:
                raise StageFailure(
                    StageResult(items=tuple(items)), interrupted=interrupted
                ) from interrupted
            used += item.get("model_requests", 0)
            items.append(item)
            with stage_log.open("a", encoding="utf-8") as log:
                log.write(_log_line(item))

        summary = _summary(settings.target, items, count_gaps=settings.tool is not None)
        (output_dir / SUMMARY_FILENAME).write_text(
            json.dumps(summary, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )

        failed = [item for item in items if _failed(item)]
        if failed:
            failure = _item_failures(stage, failed)
            with stage_log.open("a", encoding="utf-8") as log:
                log.write(failure.detail + "\n")
            raise StageFailure(StageResult(items=tuple(items), failure=failure))
        return StageResult(items=tuple(items))

    def _run_package(
        self,
        stage: Stage,
        ledger: RunRecord,
        settings: ExecuteSettings,
        package: Path,
        output_dir: Path,
        limit: int | None = None,
    ) -> dict[str, Any]:
        """Run the package, or record why adapt left nothing to run.

        ``limit`` is what the stage's model-request cap has left, or None.
        """

        if settings.tool is None:
            return self._run_item(
                stage, ledger, settings, package, output_dir, limit=limit
            )
        template = template_dir(
            _adapt_output(ledger).resolve(), settings.tool, package.name
        )
        try:
            gap = _read_gap(template)
        except InvalidGapRecord as invalid:
            return {
                "id": package.name,
                "tool": settings.tool,
                "exit_code": None,
                "executed": False,
                "failure_reason": f"capability gap record is invalid: {invalid}",
                "package_dir": str(package),
                "template_dir": str(template),
            }
        if gap is not None:
            return {
                "id": package.name,
                "tool": settings.tool,
                "kind": CAPABILITY_GAP,
                "exit_code": EXIT_CAPABILITY_GAP,
                "executed": False,
                "gap": gap,
                "package_dir": str(package),
                "template_dir": str(template),
            }
        if not (template / BUNDLE_MANIFEST).is_file():
            return {
                "id": package.name,
                "tool": settings.tool,
                "exit_code": None,
                "executed": False,
                "failure_reason": (
                    f"adapt wrote no template for {settings.tool}/{package.name}"
                ),
                "package_dir": str(package),
                "template_dir": str(template),
            }
        item = self._run_item(
            stage, ledger, settings, package, output_dir, template, limit=limit
        )
        item["tool"] = settings.tool
        item["template_dir"] = str(template)
        return item

    def _run_item(
        self,
        stage: Stage,
        ledger: RunRecord,
        settings: ExecuteSettings,
        package: Path,
        output_dir: Path,
        template: Path | None = None,
        *,
        limit: int | None = None,
    ) -> dict[str, Any]:
        item_id = package.name
        if limit is not None and limit <= 0:
            return {
                "id": item_id,
                "exit_code": None,
                "executed": False,
                "failure_reason": MODEL_CAP_REASON,
                "package_dir": str(package),
            }
        run_dir = output_dir.resolve() / item_id
        argv = self.item_argv(
            settings, package, run_dir, template, model_request_limit=limit
        )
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
            write_execution_receipt(
                run_dir, tool=ToolIdentity(settings.tool_settings.tool)
            )
        record.update(
            classify(run_dir, exit_code, tool=ToolIdentity(settings.tool_settings.tool))
        )
        record.update(_model_figures(run_dir))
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


def _max_model_requests(options: Mapping[str, Any]) -> int | None:
    value = _setting(options, ("max_model_requests",), None)
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise ConfigError("execute max_model_requests must be a positive integer")
    return value


def _remaining(settings: ExecuteSettings, used: int) -> int | None:
    """Return what the stage's model-request cap has left, or None without one."""

    if settings.max_model_requests is None:
        return None
    return settings.max_model_requests - used


def _model_figures(run_dir: Path) -> dict[str, int]:
    """Return the item's forwarded and refused model requests, if it counted any."""

    accounting = read_model_accounting(run_dir)
    if not accounting:
        return {}
    return {
        "model_requests": accounting["forwarded"],
        "model_requests_refused": accounting["refused"],
    }


def _author_output(ledger: RunRecord) -> Path:
    return ledger.stage_dir(_INPUT_STAGE) / "output"


def _adapt_output(ledger: RunRecord) -> Path:
    return ledger.stage_dir(_ADAPT_STAGE) / "output"


def _recorded_tools(ledger: RunRecord | None) -> tuple[str, ...] | None:
    """Return the tools the adapt record names, or None when it is unreadable."""

    if ledger is None:
        return None
    try:
        record = json.loads(
            (_adapt_output(ledger) / ADAPT_SUMMARY_FILENAME).read_text(encoding="utf-8")
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    tools = record.get("tools") if isinstance(record, dict) else None
    if not isinstance(tools, list) or not all(isinstance(t, str) for t in tools):
        return None
    return tuple(tools)


class InvalidGapRecord(Exception):
    """Adapt's capability-gap record fails ``capability-gap-v1``."""


@functools.cache
def _gap_validator() -> Draft202012Validator:
    """Load orch's capability-gap schema once, on first use."""

    path = (
        orch_root()
        / "contracts"
        / "capability-gap"
        / f"{_GAP_CONTRACT_VERSION}.schema.json"
    )
    return Draft202012Validator(json.loads(path.read_text(encoding="utf-8")))


def _gap_violation(gap: Any) -> str | None:
    """Return the first ``capability-gap-v1`` violation of a record, or None."""

    error = best_match(_gap_validator().iter_errors(gap))
    if error is None:
        return None
    pointer = "/" + "/".join(str(part) for part in error.absolute_path)
    return f"{pointer} fails {error.validator}: {error.message[:_VIOLATION_LIMIT]}"


def _read_gap(template: Path) -> dict[str, Any] | None:
    """Return adapt's capability-gap record for a package, or None.

    Raises ``InvalidGapRecord`` when a record is there and fails the contract.
    """

    try:
        gap = json.loads((template / GAP_FILENAME).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(gap, dict):
        return None
    violation = _gap_violation(gap)
    if violation is not None:
        raise InvalidGapRecord(violation)
    return gap


def _failed(item: Mapping[str, Any]) -> bool:
    return not item["executed"] and item.get("kind") != CAPABILITY_GAP


def _log_line(item: Mapping[str, Any]) -> str:
    if item.get("kind") == CAPABILITY_GAP:
        return f"{item['id']}: capability_gap: {item['gap'].get('reason')}\n"
    if "execution_status" not in item:
        return f"{item['id']}: not run: {item['failure_reason']}\n"
    return (
        f"{item['id']}: exit_code={item['exit_code']} "
        f"execution_status={item['execution_status']} "
        f"detector_outcome={item['detector_outcome']}\n"
    )


def _item_timeout(options: Mapping[str, Any]) -> float:
    timeout = _setting(options, ("item_timeout_s",), DEFAULT_ITEM_TIMEOUT_S)
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or timeout <= 0
    ):
        raise ConfigError("execute item_timeout_s must be a positive number")
    return float(timeout)


def _producer_path(producer_root: Path, value: Any, name: str) -> Path:
    if not isinstance(value, str) or not value:
        raise ConfigError(f"execute {name} must be a non-empty string")
    path = Path(value).expanduser()
    return path if path.is_absolute() else producer_root / path


def _tally(items: Sequence[Mapping[str, Any]], key: str) -> dict[str, int]:
    return dict(sorted(Counter(item[key] or "unknown" for item in items).items()))


def _model_counts(items: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Return the stage's model-request total, present only when an item counted."""

    metered = [item["model_requests"] for item in items if "model_requests" in item]
    return {"model_requests": sum(metered)} if metered else {}


def _summary(
    target: str, items: Sequence[Mapping[str, Any]], *, count_gaps: bool = False
) -> dict[str, Any]:
    executed = [item for item in items if item["executed"]]
    gaps = [item for item in items if item.get("kind") == CAPABILITY_GAP]
    # The gap count appears only for a run that read adapt; the other counts
    # keep their meaning, with a gap neither executed nor failed.
    gap_counts = {CAPABILITY_GAP: len(gaps)} if count_gaps else {}
    return {
        "schema": SUMMARY_SCHEMA,
        "target": target,
        "counts": {
            "packages": len(items),
            "executed": len(executed),
            "failed": len(items) - len(executed) - len(gaps),
            **gap_counts,
            **_model_counts(items),
            "execution_status": _tally(executed, "execution_status"),
            "detector_outcome": _tally(executed, "detector_outcome"),
        },
        "failed_ids": [str(item["id"]) for item in items if _failed(item)],
        "items": [dict(item) for item in items],
    }


make_execute_runner = ExecuteRunner


__all__ = [
    "ExecuteRunner",
    "ExecuteSettings",
    "ToolSettings",
    "SUMMARY_FILENAME",
    "make_execute_runner",
]
