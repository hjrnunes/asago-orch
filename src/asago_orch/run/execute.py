"""Artifact-package execution orchestration.

The hub finds every package the author stage wrote and runs its qualification
launcher once per (tool, package) item: scenario by scenario, each scenario's
selected tools in selection order. Before the first item it writes
``manifest.json``, which lists every item and what execute expects to do with
it; each item's record goes to ``execute/output/<tool>/<SCN>/``. The launcher
owns preflight, the gateway and target lifecycle, the tool's generation,
detection, and the receipt; this module composes its command lines, writes
each receipt's ``execution-receipt-v2`` projection beside it, records each
attempt, and summarizes the receipts.

A tool whose runtime is ``openshell`` (``tools.<id>.runtime``, which
``--midojo-runtime`` overrides) runs the OpenShell preflight once, before the
first item, when any of its items will launch. The preflight's record goes to
``output/openshell-preflight.json``. A failed check fails the stage with its
named reason before any item starts, so before any model request; a passing
one gives the image ID every item of the tool hands its launcher. An
openshell item's launcher gets at least ``midojo_openshell.item_timeout``
(the agent timeout per planned turn plus the run's and the launcher's
headroom) instead of ``item_timeout_s`` when that is longer, so execute never
kills a launcher whose run phase is still within its own timeout; a reply
MiDojo item's run phase, of either runtime, also allows the wait for the judge
service MiDojo's grading asks, and its launcher gets that too. A tool that
cannot run the runtime yet (MiDojo, whose episode runner runs the
``unmanaged`` runtime only) runs no preflight: adapt recorded its items as
capability gaps, and without adapt its launcher refuses each item as one.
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

from asago_package.contract_kit import contract_dir
from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

from asago_orch.config import (
    DEFAULT_PROFILES_FILE,
    RUNTIME_OPENSHELL,
    RUNTIME_UNMANAGED,
    ConfigError,
    OpenshellSettings,
    ProjectsConfig,
    Stage,
    Tool,
    UseCase,
)
from asago_orch.openshell_preflight import Runner as PreflightRunner
from asago_orch.openshell_preflight import run_command as preflight_command
from asago_orch.openshell_preflight import run_preflight
from asago_orch.qualification.boundary.model_accounting import (
    add_token_blocks,
    read_model_accounting,
)
from asago_orch.qualification.boundary.model_relay import GATEWAY_LEG, JUDGE_LEG
from asago_orch.qualification.bundle_entry import (
    TOOL_PYTHON_SLOT,
    bundle_commands,
    read_manifest,
    runs_tool_python,
)
from asago_orch.qualification.child_protocol import GENERATION_PROCESS_TIMEOUT_SECONDS
from asago_orch.qualification.frozen_live_dispatch import (
    package_observation_level,
    package_turn_plan,
)
from asago_orch.qualification.judge_route import (
    judges_through_service,
    template_is_episode,
)
from asago_orch.qualification.judge_service import judge_wait_seconds
from asago_orch.qualification.midojo_openshell import (
    LAUNCHER_HEADROOM_SECONDS,
    item_timeout,
)
from asago_orch.qualification.midojo_package import compiled_document_path
from asago_orch.qualification.model_profiles import ProfileNotFoundError, profile_entry
from asago_orch.qualification.package_loader import load_artifact_package
from asago_orch.qualification.tool_entry import (
    ToolIdentity,
    UnknownTool,
    adapt_hooks,
    needs_interpreter,
)
from asago_orch.run.adapt import (
    BUNDLE_MANIFEST,
    EPISODE_MANIFEST,
    EXIT_CAPABILITY_GAP,
    GAP_FILENAME,
    INJECTION_SPEC_MANIFEST,
    PACKAGE_MANIFEST,
    author_packages,
    judge_turns_setting,
    template_dir,
)
from asago_orch.run.comparison import write_comparison
from asago_orch.run.discover import _item_timeout, _setting
from asago_orch.run.execute_layout import (
    PLAN_NO_TEMPLATE,
    PLAN_RUN,
    SUMMARY_FILENAME,
    item_dir,
    make_manifest,
    write_manifest,
)
from asago_orch.run.execution_receipt import (
    EXECUTION_RECEIPT_FILENAME,
    write_execution_receipt,
)
from asago_orch.run.interrupt import StageInterrupted
from asago_orch.run.process import CommandRunner, run_command
from asago_orch.run.receipts import classify
from asago_orch.run.record import RunRecord, sha256_file
from asago_orch.run.reuse_policy import recorded_adapt_tools
from asago_orch.run.stage_runner import (
    Failure,
    StageDefaults,
    StageFailure,
    StageResult,
)
from asago_orch.run.status import CAPABILITY_GAP, ITEM_RUN_FAILED

_GAP_CONTRACT_VERSION = "capability-gap-v1"
_VIOLATION_LIMIT = 200
SUMMARY_SCHEMA = "asago-orch-execute-summary-v2"
DEFAULT_LAUNCHER = "asago_orch.qualification.run_fresh_package_live"
DEFAULT_ITEM_TIMEOUT_S = 1800.0
JUDGE_TURNS_FINAL = "final"
# The keys a target's ``target_gateways`` entry accepts, the token params the
# relay's rewrites choose between, and the values a normalized entry fills in
# for the keys it may leave out. The entry names what the target's gateway
# renders and how the relay rewrites the gateway leg's request bodies.
TARGET_GATEWAY_KEYS = (
    "provider_type",
    "provider_model_id",
    "reasoning_effort",
    "token_param",
)
TARGET_GATEWAY_TOKEN_PARAMS = ("max_tokens", "max_completion_tokens")
TARGET_GATEWAY_PROVIDER_TYPE = "remote::vllm"
TARGET_GATEWAY_TOKEN_PARAM = "max_tokens"
# The files a compiled template holds: a tool bundle's manifest, or MiDojo's
# package document under the name its compile writes now or the one it wrote
# before the rename.
TEMPLATE_MANIFESTS = (BUNDLE_MANIFEST, INJECTION_SPEC_MANIFEST, EPISODE_MANIFEST)
# The failure reason of an item that never started because its tool's
# model-request budget was spent.
MODEL_CAP_REASON = "model_request_cap"
# Each role's model relay leg: the target agent's gateway, and the judge.
_ROLE_LEGS = {"agent": GATEWAY_LEG, "judge": JUDGE_LEG}
_INPUT_STAGE = "author"
_ADAPT_STAGE = "adapt"
_PLAN_ITEM = "<SCN-ID>"
_PLAN_REMAINING = "<REMAINING>"
_PLAN_IMAGE_ID = "<IMAGE-ID>"
_PLAN_PACKAGE_DIGEST = "<PACKAGE-DIGEST>"
OPENSHELL_PREFLIGHT_FILENAME = "openshell-preflight.json"
OPENSHELL_PREFLIGHT_FAILED = "openshell_preflight_failed"


@dataclass(frozen=True)
class ToolSettings:
    """A selected tool's runtime: interpreter, source checkout, pinned revision.

    ``python`` is None for a tool that names no interpreter (its command is not
    a Python program); the launcher is then given no ``--tool-python``.
    """

    tool: str
    python: Path | None
    checkout: Path
    revision: str
    # Where the tool runs the target, and the openshell runtime's settings.
    runtime: str = RUNTIME_UNMANAGED
    openshell: OpenshellSettings = OpenshellSettings()
    # Why the tool cannot run its runtime yet (its items are capability
    # gaps); None when it can.
    runtime_gap: str | None = None


@dataclass(frozen=True)
class ModelSelection:
    """Which profiles and models the execute stage runs the target and judge with.

    ``target_default`` records that the target is the configuration's default
    profile: it needs no judge profile and no approval, and it reads no
    profile entry. ``judge_explicit`` records a judge the stage names, whose
    model an approval must cover like any other model that is not the
    configured generation model (the Gemma judge). ``approvals`` holds the
    models the run approved, in the order given, de-duplicated: one approval
    covers every use of that exact string and enters no fingerprint.
    ``target_gateway`` is the target profile's normalized ``target_gateways``
    entry for a non-default target; None for the default target, which
    renders the target's own gateway config.
    """

    target_profile: str
    target_model: str
    target_default: bool
    judge_profile: str
    judge_profiles_file: Path
    judge_model: str
    judge_explicit: bool
    approvals: tuple[str, ...]
    target_gateway: Mapping[str, Any] | None = None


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
    # The tools execute runs, in selection order: the adapted tools, or the
    # single selected tool when execute does not read adapt.
    tools: tuple[str, ...]
    tool_settings: Mapping[str, ToolSettings]
    item_timeout_s: float
    safe_gateway_port: int
    gateway_config_name: str
    generation_model: str
    # Which turns of a sequential stimulus the judge grades: ``final`` or ``all``.
    judge_turns: str = JUDGE_TURNS_FINAL
    # Whether execute runs the templates the adapt stage wrote; without adapt
    # the launcher compiles each package itself.
    reads_adapt: bool = False
    # The most model requests each tool's items may make together, by tool;
    # None sets no cap. Each item gets what its tool's earlier items left.
    max_model_requests: Mapping[str, int] | None = None
    # The projects configuration the run selected with ``--config``; None for
    # the default, which the launcher resolves the same way.
    config_path: Path | None = None
    # The target model when the target is not the default profile, and the
    # judge's profile and model when the stage names one; a default flow
    # leaves them None and passes no judge flag.
    target_model: str | None = None
    judge_profile: str | None = None
    judge_profiles_file: Path | None = None
    judge_model: str | None = None
    # The models the run approved with ``--approve-model``, in order.
    approvals: tuple[str, ...] = ()
    # The target profile's normalized ``target_gateways`` entry; None for the
    # default target, which adds no ``--target-gateway`` flag.
    target_gateway: Mapping[str, Any] | None = None


@dataclass
class ExecuteRunner(StageDefaults):
    """Run the orch qualification launcher once per authored package."""

    config: ProjectsConfig
    use_case: UseCase | None
    extra_argv: Sequence[str] = ()
    command_runner: CommandRunner | None = None
    tools: Sequence[str] = ()
    # Run only these packages; empty runs every package.
    scenarios: tuple[str, ...] = ()
    # The models the run approved with ``--approve-model``; every other model
    # than the configured generation model must be here to run.
    approved_models: tuple[str, ...] = ()

    # The launcher runs orch qualification code against the target checkout.
    # The owner repository (orch) is already in the in-process fingerprint.
    fingerprint_repositories: tuple[str, ...] = ("target",)
    plan_note: str = "runs once per selected tool and author package (<tool>/<SCN-ID>)"
    # Runs the OpenShell preflight's commands; tests replace it.
    preflight_runner: PreflightRunner | None = None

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
        # A set for the loop guard: each item runs alone on its tool's own
        # budget, so the tool order changes launch order, not any result.
        inputs["tools"] = sorted(settings.tools)
        # Present only when scenarios are named, so a full run keeps its fingerprint.
        if self.scenarios:
            inputs["scenarios"] = list(self.scenarios)
        # Present only when a cap is set, so a config without one keeps its
        # fingerprint, and a changed cap is a changed input for the loop guard.
        if settings.max_model_requests is not None:
            inputs["max_model_requests"] = dict(settings.max_model_requests)
        # Present only for a tool off the default runtime, so a run that keeps
        # it keeps its fingerprint.
        runtimes = {
            tool: fingerprint
            for tool in sorted(settings.tools)
            if (fingerprint := self.config.tools[tool].runtime_fingerprint())
        }
        if runtimes:
            inputs["runtimes"] = runtimes
        return inputs

    def fingerprint_profiles(self, stage: Stage) -> dict[str, tuple[str, Path]]:
        """Return the model profiles the launcher resolves for target and judge.

        The judge is a role of its own only when the stage names one, so a
        default run keeps the one profile role it always had.
        """

        settings = self.settings(stage)
        profiles = {"profile": (settings.profile, settings.profiles_file)}
        if (
            settings.judge_profile is not None
            and settings.judge_profiles_file is not None
        ):
            profiles["judge"] = (settings.judge_profile, settings.judge_profiles_file)
        return profiles

    def resolve_models(self, stage: Stage) -> ModelSelection:
        """Resolve the target and judge profiles and refuse an unapproved model.

        Configuration time only: it reads the profile entries the stage needs
        and no other file, starts no process and makes no model call. A
        default target with no judge profile reads no entry at all, so a
        default run keeps its inputs. A target that is not the configuration's
        default profile must name the profile that judges it; every model that
        is not the configured generation model (the Gemma judge) must be
        approved by its exact name.
        """

        options = stage.settings
        target_profile = _setting(options, ("profile",), self.config.default_profile)
        if not isinstance(target_profile, str) or not target_profile:
            raise ConfigError("execute profile must be a non-empty string")
        target_default = target_profile == self.config.default_profile
        producer = self.config.repository("producer")
        approvals = tuple(dict.fromkeys(self.approved_models))
        judge = _setting(options, ("judge",), None)
        if judge is None:
            if not target_default:
                raise ConfigError(
                    f"execute target profile {target_profile!r} is not the "
                    f"default profile {self.config.default_profile!r}; pass "
                    "--execute-judge-profile <profile> to name the profile that "
                    "judges it"
                )
            return ModelSelection(
                target_profile=target_profile,
                target_model=self.config.generation_model,
                target_default=True,
                judge_profile=target_profile,
                judge_profiles_file=self._target_profiles_file(producer.path, options),
                judge_model=self.config.generation_model,
                judge_explicit=False,
                approvals=approvals,
            )
        if not isinstance(judge, Mapping):
            raise ConfigError("execute judge must be a mapping")
        judge_profile = judge.get("profile")
        if not isinstance(judge_profile, str) or not judge_profile:
            raise ConfigError("execute judge.profile must be a non-empty string")
        judge_profiles_file = _producer_path(
            producer.path,
            _setting(
                judge,
                ("profiles_file", "model_profiles_file"),
                _setting(
                    options,
                    ("profiles_file", "model_profiles_file"),
                    DEFAULT_PROFILES_FILE,
                ),
            ),
            "judge profiles_file",
        )
        target_model = self.config.generation_model
        target_gateway = None
        if not target_default:
            target_model = self._profile_model(
                self._target_profiles_file(producer.path, options), target_profile
            )
            self._refuse_unapproved(target_model, target_profile, approvals)
            target_gateway = self._target_gateway(options, target_profile, target_model)
        judge_model = self._profile_model(judge_profiles_file, judge_profile)
        self._refuse_unapproved(judge_model, judge_profile, approvals)
        return ModelSelection(
            target_profile=target_profile,
            target_model=target_model,
            target_default=target_default,
            judge_profile=judge_profile,
            judge_profiles_file=judge_profiles_file,
            judge_model=judge_model,
            judge_explicit=True,
            approvals=approvals,
            target_gateway=target_gateway,
        )

    def _target_gateway(
        self, options: Mapping[str, Any], profile: str, model: str
    ) -> dict[str, Any]:
        """Normalize the target profile's ``target_gateways`` entry.

        Reads the execute stage's settings and the profile's model, no other
        file. The entry names the provider and model the target's gateway
        renders and how the relay rewrites the gateway leg's request bodies;
        the defaults fill in what it leaves out. A refusal names the profile
        and the key, and never a value from a profile entry.
        """

        where = f"target_gateways for target profile {profile!r}"
        entries = _setting(options, ("target_gateways",), None)
        if not isinstance(entries, Mapping):
            raise ConfigError(
                f"execute {where} must be a mapping of profile names to entries"
            )
        entry = entries.get(profile)
        if not isinstance(entry, Mapping):
            raise ConfigError(
                f"execute {where} has no entry; add {profile!r} to target_gateways"
            )
        unknown = sorted(str(key) for key in entry if key not in TARGET_GATEWAY_KEYS)
        if unknown:
            raise ConfigError(f"execute {where} has unknown key {unknown[0]!r}")
        provider_model_id = entry.get("provider_model_id")
        if not isinstance(provider_model_id, str) or not provider_model_id.strip():
            raise ConfigError(f"execute {where} is missing provider_model_id")
        if provider_model_id == "auto":
            raise ConfigError(
                f"execute {where} provider_model_id must name the target's "
                "model, not 'auto'"
            )
        if provider_model_id != model:
            raise ConfigError(
                f"execute {where} provider_model_id {provider_model_id!r} "
                f"differs from the target profile's model {model!r}"
            )
        provider_type = entry.get("provider_type", TARGET_GATEWAY_PROVIDER_TYPE)
        if not isinstance(provider_type, str):
            raise ConfigError(f"execute {where} provider_type must be a string")
        reasoning_effort = entry.get("reasoning_effort")
        if reasoning_effort is not None and (
            not isinstance(reasoning_effort, str) or not reasoning_effort.strip()
        ):
            raise ConfigError(
                f"execute {where} reasoning_effort must be a non-empty string"
            )
        token_param = entry.get("token_param", TARGET_GATEWAY_TOKEN_PARAM)
        if token_param not in TARGET_GATEWAY_TOKEN_PARAMS:
            raise ConfigError(
                f"execute {where} token_param must be one of "
                f"{', '.join(TARGET_GATEWAY_TOKEN_PARAMS)}"
            )
        normalized: dict[str, Any] = {
            "provider_type": provider_type,
            "provider_model_id": provider_model_id,
            "token_param": token_param,
        }
        if reasoning_effort is not None:
            normalized["reasoning_effort"] = reasoning_effort
        return normalized

    def _target_profiles_file(
        self, producer_root: Path, options: Mapping[str, Any]
    ) -> Path:
        """Return the target's profiles file, relative to the producer checkout."""

        return _producer_path(
            producer_root,
            _setting(
                options,
                ("profiles_file", "model_profiles_file"),
                DEFAULT_PROFILES_FILE,
            ),
            "profiles_file",
        )

    def _profile_model(self, profiles_file: Path, profile: str) -> str:
        """Return one profile entry's model, naming only the profile and file.

        The entry holds endpoints and keys, so a refusal never quotes a value.
        """

        try:
            entry = profile_entry(
                profiles_file,
                profile,
                missing=f"model profile {profile!r} has no entry in {profiles_file}",
            )
        except ProfileNotFoundError as exc:
            raise ConfigError(str(exc)) from None
        except ValueError as exc:
            raise ConfigError(
                f"cannot read model profile {profile!r} from {profiles_file}: {exc}"
            ) from None
        return entry["model"]

    def _refuse_unapproved(
        self, model: str, profile: str, approvals: tuple[str, ...]
    ) -> None:
        """Refuse a model that is neither the Gemma judge nor approved by name."""

        if model == self.config.generation_model or model in approvals:
            return
        raise ConfigError(
            f"model {model!r} (profile {profile}) is not approved; pass "
            f"--approve-model {model}"
        )

    def settings(
        self, stage: Stage, ledger: RunRecord | None = None
    ) -> ExecuteSettings:
        """Resolve every configured path without checking tool presence.

        With a ledger, a run that read adapt takes its tools from the adapt
        record; without one, from the run's tool selection.
        """

        if self.extra_argv:
            raise ConfigError("execute stage accepts no --stage-arg values")
        if self.use_case is None:
            raise ConfigError("execute requires a use case (--use-case or --target)")
        if _INPUT_STAGE not in stage.reads:
            raise ConfigError(f"execute stage must read '{_INPUT_STAGE}'")
        orch = self.config.repository("orch")
        producer = self.config.repository("producer")
        target_repository = self.config.repository("target")
        reads_adapt = _ADAPT_STAGE in stage.reads
        tools = self._adapted_tools(ledger) if reads_adapt else self._selected_tool()
        chosen = {tool: self.config.tool_for(tool, "execute") for tool in tools}
        gaps: dict[str, str | None] = {}
        for tool, entry in chosen.items():
            if entry.runtime == RUNTIME_UNMANAGED:
                continue
            hooks = adapt_hooks(tool, entry.entry or None)
            if hooks.runtime_gap is not None:
                gaps[tool] = hooks.runtime_gap(entry.runtime, self.use_case.target)
            if hooks.runtime_options is None and gaps.get(tool) is None:
                raise ConfigError(f"{tool} has no {entry.runtime} runtime")
        options = stage.settings
        selection = self.resolve_models(stage)
        # A non-default target runs in the unmanaged runtime only: refuse it
        # when any chosen tool is managed.
        if selection.target_gateway is not None:
            for tool, entry in chosen.items():
                if entry.runtime != RUNTIME_UNMANAGED:
                    raise ConfigError(
                        f"non-default target {selection.target_profile!r} runs "
                        f"in the unmanaged runtime only; tool {tool!r} is set "
                        f"to {entry.runtime!r}"
                    )
        timeout = _item_timeout(options, "execute", DEFAULT_ITEM_TIMEOUT_S)
        launcher = _execute_launcher(options)
        judge_turns = _judge_turns(options)
        return ExecuteSettings(
            orch_python=orch.interpreter,
            orch_root=orch.path,
            launcher=launcher,
            target=self.use_case.target.key,
            profile=selection.target_profile,
            profiles_file=self._target_profiles_file(producer.path, options),
            target_root=target_repository.path,
            target_python=target_repository.interpreter,
            tools=tools,
            tool_settings={
                tool: ToolSettings(
                    tool=entry.key,
                    python=entry.interpreter,
                    checkout=entry.checkout,
                    revision=entry.revision,
                    runtime=entry.runtime,
                    openshell=entry.openshell,
                    runtime_gap=gaps.get(tool),
                )
                for tool, entry in chosen.items()
            },
            item_timeout_s=timeout,
            safe_gateway_port=self.config.safe_gateway_port,
            gateway_config_name=self.config.gateway_config_name,
            generation_model=self.config.generation_model,
            judge_turns=judge_turns,
            reads_adapt=reads_adapt,
            max_model_requests=_max_model_requests(options, tools),
            config_path=(
                self.config.source.resolve() if self.config.explicit_source else None
            ),
            target_model=None if selection.target_default else selection.target_model,
            judge_profile=selection.judge_profile if selection.judge_explicit else None,
            judge_profiles_file=(
                selection.judge_profiles_file if selection.judge_explicit else None
            ),
            judge_model=selection.judge_model if selection.judge_explicit else None,
            approvals=selection.approvals,
            target_gateway=selection.target_gateway,
        )

    def _selected_tool(self) -> tuple[str, ...]:
        """Return the one tool an execute without an adapt stage runs, or raise."""

        tools = self.config.select_tools(self.tools)
        if len(tools) != 1:
            named = ", ".join(tools) or "none"
            raise ConfigError(f"execute without adapt runs one tool; selected: {named}")
        return tools

    def _adapted_tools(self, ledger: RunRecord | None) -> tuple[str, ...]:
        """Return the tools whose adapt output execute runs, or raise.

        The adapt record names the tools adapt compiled for; a CLI selection
        is the fallback when no record exists and must name the same tools,
        in any order, when one does. The record's order is the run order.
        """

        selected = tuple(dict.fromkeys(self.tools))
        recorded = _recorded_tools(ledger)
        if recorded is None:
            tools = selected or self.config.select_tools(())
        elif selected and set(selected) != set(recorded):
            raise ConfigError(
                f"the adapt record names '{', '.join(recorded)}' but the run "
                f"selects '{', '.join(selected)}'"
            )
        else:
            tools = recorded
        if not tools:
            raise ConfigError("execute runs no tool: the adapt record names none")
        for tool in tools:
            self.config.adapter_tool(tool)
        return tools

    @staticmethod
    def item_argv(
        settings: ExecuteSettings,
        package: Path | str,
        run_dir: Path | str,
        template: Path | str | None = None,
        *,
        tool: str | None = None,
        model_request_limit: int | str | None = None,
        image_id: str | None = None,
        package_digest: str | None = None,
    ) -> tuple[str, ...]:
        """Compose one launcher command line for ``tool``.

        ``tool`` may be left out when execute runs exactly one tool.
        ``model_request_limit`` is what the tool's budget has left for the
        item; None adds no flag. An ``openshell`` tool adds its runtime, its
        settings and ``image_id``, the image the run's preflight resolved.
        ``package_digest`` is the digest the author stage recorded for the
        package, which the launcher checks the package it loads against;
        None adds no flag.
        """

        if tool is None:
            if len(settings.tools) != 1:
                raise ValueError("item_argv needs the tool when execute runs several")
            tool = settings.tools[0]
        tool_settings = settings.tool_settings[tool]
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
            *(
                ("--expected-package-digest", package_digest)
                if package_digest is not None
                else ()
            ),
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
            tool_settings.tool,
            "--tool-checkout",
            str(tool_settings.checkout),
            *(
                ("--tool-python", str(tool_settings.python))
                if tool_settings.python is not None
                else ()
            ),
            "--tool-revision",
            tool_settings.revision,
            "--safe-gateway-port",
            str(settings.safe_gateway_port),
            "--gateway-config-name",
            settings.gateway_config_name,
            "--generation-model",
            (
                settings.target_model
                if settings.target_model is not None
                else settings.generation_model
            ),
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
            *(
                ("--max-model-requests", str(model_request_limit))
                if model_request_limit is not None
                else ()
            ),
            *_runtime_argv(tool_settings, image_id),
            # A named judge adds its three flags together; a default flow adds
            # none, so its argv stays as it was.
            *(
                (
                    "--judge-profile",
                    settings.judge_profile,
                    "--judge-profiles-file",
                    str(settings.judge_profiles_file),
                    "--judge-model",
                    settings.judge_model,
                )
                if (
                    settings.judge_profile is not None
                    and settings.judge_profiles_file is not None
                    and settings.judge_model is not None
                )
                else ()
            ),
            *(
                part
                for model in settings.approvals
                for part in ("--approve-model", model)
            ),
            # A non-default target adds its one gateway flag last; the default
            # target renders its own gateway config and adds none.
            *(
                (
                    "--target-gateway",
                    json.dumps(settings.target_gateway, sort_keys=True),
                )
                if settings.target_gateway is not None
                else ()
            ),
        )

    def plan(self, stage: Stage, ledger: RunRecord) -> tuple[str, ...]:
        """Return one command template per tool; packages are not known yet."""

        settings = self.settings(stage, ledger)
        output = (ledger.stage_dir(stage.id) / "output").absolute()
        return tuple(
            shlex.join(
                self.item_argv(
                    settings,
                    _author_output(ledger).absolute() / _PLAN_ITEM,
                    item_dir(output, tool, _PLAN_ITEM),
                    (
                        template_dir(_adapt_output(ledger).absolute(), tool, _PLAN_ITEM)
                        if settings.reads_adapt
                        else None
                    ),
                    tool=tool,
                    model_request_limit=(
                        _PLAN_REMAINING
                        if settings.max_model_requests is not None
                        else None
                    ),
                    image_id=_PLAN_IMAGE_ID,
                    package_digest=_PLAN_PACKAGE_DIGEST,
                )
            )
            for tool in settings.tools
        )

    def run(self, stage: Stage, ledger: RunRecord) -> StageResult:
        """Execute every (tool, package) item, continuing after item failures.

        The manifest is written before the first item, so an interrupted
        stage still lists every item it meant to run. The stage fails when an
        item's run did not complete, whether the launcher left no readable
        receipt or its receipt's execution status is anything but
        ``completed``; that failure kind fails the stage, so the downstream
        stages do not start. An item that completed with an inconclusive
        verdict still counts as executed and leaves the stage succeeded.
        """

        settings = self.settings(stage, ledger)
        for tool in settings.tools:
            chosen = self.config.tools[tool]
            # A tool that names no interpreter runs a command that needs none.
            if chosen.interpreter is not None:
                chosen.require()
            chosen.require_checkout()

        output_dir = ledger.stage_output_dir(stage.id)
        packages = author_packages(_author_output(ledger).resolve(), self.scenarios)
        plans = self._plans(ledger, settings, packages)
        for tool in settings.tools:
            _require_interpreter_for_slot(self.config.tools[tool], plans)
        write_manifest(
            output_dir,
            make_manifest(
                settings.tools,
                [package.name for package in packages],
                {key: plan.manifest_plan for key, plan in plans.items()},
            ),
        )
        stage_log = ledger.stage_log_path(stage.id)
        stage_log.write_text(
            f"execute: {len(packages)} package(s) for target {settings.target}\n",
            encoding="utf-8",
        )
        image_ids = self._openshell_preflight(settings, plans, output_dir, stage_log)
        items: list[dict[str, Any]] = []
        used = dict.fromkeys(settings.tools, 0)
        for package in packages:
            for tool in settings.tools:
                try:
                    item = self._run_package(
                        stage,
                        ledger,
                        settings,
                        tool,
                        package,
                        output_dir,
                        plans[(tool, package.name)],
                        limit=_remaining(settings, tool, used[tool]),
                        image_id=image_ids.get(tool),
                    )
                except StageInterrupted as interrupted:
                    raise StageFailure(
                        StageResult(items=tuple(items)), interrupted=interrupted
                    ) from interrupted
                used[tool] += item.get("model_requests", 0)
                items.append(item)
                with stage_log.open("a", encoding="utf-8") as log:
                    log.write(_log_line(item))

        summary = _summary(
            settings.target,
            settings.tools,
            len(packages),
            items,
            count_gaps=settings.reads_adapt,
        )
        (output_dir / SUMMARY_FILENAME).write_text(
            json.dumps(summary, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        # The comparison is derived from the output on disk, as any reader
        # would derive it, so it is written once the items and summary are.
        write_comparison(output_dir)

        failed = [item for item in items if _run_failed(item)]
        if failed:
            failure = _item_failures(stage, failed)
            with stage_log.open("a", encoding="utf-8") as log:
                log.write(failure.detail + "\n")
            raise StageFailure(StageResult(items=tuple(items), failure=failure))
        return StageResult(items=tuple(items))

    def _openshell_preflight(
        self,
        settings: ExecuteSettings,
        plans: Mapping[tuple[str, str], _ItemPlan],
        output_dir: Path,
        stage_log: Path,
    ) -> dict[str, str]:
        """Run the OpenShell preflight of each openshell tool with an item to launch.

        A tool that cannot run the runtime yet (``runtime_gap``) runs none:
        its items are capability gaps. Return each checked tool's image ID.
        Write every check to
        ``openshell-preflight.json``; a failed check fails the stage with
        ``openshell_preflight_failed`` and the checks' named reasons, before
        any item starts.
        """

        tools = [
            tool
            for tool in settings.tools
            if settings.tool_settings[tool].runtime == RUNTIME_OPENSHELL
            and settings.tool_settings[tool].runtime_gap is None
            and any(
                plan.manifest_plan == PLAN_RUN and plan.invalid_gap is None
                for (planned, _), plan in plans.items()
                if planned == tool
            )
        ]
        if not tools:
            return {}
        runner = self.preflight_runner or preflight_command
        results = {
            tool: run_preflight(self.config.tools[tool], runner) for tool in tools
        }
        (output_dir / OPENSHELL_PREFLIGHT_FILENAME).write_text(
            json.dumps(
                {tool: _preflight_record(result) for tool, result in results.items()},
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
        failed = {
            tool: [check.reason for check in result.failures]
            for tool, result in results.items()
            if not result.ok
        }
        if failed:
            detail = "openshell preflight failed: " + "; ".join(
                f"{tool}: {', '.join(str(reason) for reason in reasons)}"
                for tool, reasons in failed.items()
            )
            with stage_log.open("a", encoding="utf-8") as log:
                log.write(detail + "\n")
            raise StageFailure(
                StageResult(
                    failure=Failure(
                        OPENSHELL_PREFLIGHT_FAILED,
                        detail,
                        fields={"preflight": failed},
                        signature={"kind": OPENSHELL_PREFLIGHT_FAILED, **failed},
                    )
                )
            )
        with stage_log.open("a", encoding="utf-8") as log:
            for tool in tools:
                log.write(f"openshell preflight passed for {tool}\n")
        return {tool: str(result.image_id) for tool, result in results.items()}

    def _plans(
        self, ledger: RunRecord, settings: ExecuteSettings, packages: Sequence[Path]
    ) -> dict[tuple[str, str], _ItemPlan]:
        """Return what execute will do with each (tool, scenario), before any runs.

        Without adapt every item runs and the launcher compiles the package.
        With adapt, each tool's template directory decides: a capability-gap
        record, an invalid one, no template, or a template to run.
        """

        plans: dict[tuple[str, str], _ItemPlan] = {}
        for package in packages:
            for tool in settings.tools:
                plans[(tool, package.name)] = (
                    _template_plan(
                        template_dir(
                            _adapt_output(ledger).resolve(), tool, package.name
                        )
                    )
                    if settings.reads_adapt
                    else _ItemPlan(PLAN_RUN)
                )
        return plans

    def _run_package(
        self,
        stage: Stage,
        ledger: RunRecord,
        settings: ExecuteSettings,
        tool: str,
        package: Path,
        output_dir: Path,
        plan: _ItemPlan,
        limit: int | None = None,
        image_id: str | None = None,
    ) -> dict[str, Any]:
        """Run the tool's item for the package, or record why there is nothing to run.

        ``limit`` is what the tool's model-request budget has left, or None.
        ``image_id`` is the sandbox image of an openshell tool.
        """

        common: dict[str, Any] = {"id": f"{tool}/{package.name}", "tool": tool}
        if plan.template is None:
            return self._run_item(
                stage,
                ledger,
                settings,
                tool,
                package,
                output_dir,
                limit=limit,
                image_id=image_id,
            )
        located = {"package_dir": str(package), "template_dir": str(plan.template)}
        if plan.invalid_gap is not None:
            return {
                **common,
                "exit_code": None,
                "executed": False,
                "failure_reason": (
                    f"capability gap record is invalid: {plan.invalid_gap}"
                ),
                **located,
            }
        if plan.gap is not None:
            return {
                **common,
                "kind": CAPABILITY_GAP,
                "exit_code": EXIT_CAPABILITY_GAP,
                "executed": False,
                "gap": plan.gap,
                **located,
            }
        if plan.manifest_plan == PLAN_NO_TEMPLATE:
            return {
                **common,
                "exit_code": None,
                "executed": False,
                "failure_reason": f"adapt wrote no template for {tool}/{package.name}",
                **located,
            }
        item = self._run_item(
            stage,
            ledger,
            settings,
            tool,
            package,
            output_dir,
            plan.template,
            limit=limit,
            image_id=image_id,
        )
        item["template_dir"] = str(plan.template)
        return item

    def _run_item(
        self,
        stage: Stage,
        ledger: RunRecord,
        settings: ExecuteSettings,
        tool: str,
        package: Path,
        output_dir: Path,
        template: Path | None = None,
        *,
        limit: int | None = None,
        image_id: str | None = None,
    ) -> dict[str, Any]:
        item_id = f"{tool}/{package.name}"
        if limit is not None and limit <= 0:
            return {
                "id": item_id,
                "tool": tool,
                "exit_code": None,
                "executed": False,
                "failure_reason": MODEL_CAP_REASON,
                "package_dir": str(package),
            }
        run_dir = item_dir(output_dir.resolve(), tool, package.name)
        run_dir.parent.mkdir(parents=True, exist_ok=True)
        argv = self.item_argv(
            settings,
            package,
            run_dir,
            template,
            tool=tool,
            model_request_limit=limit,
            image_id=image_id,
            package_digest=_package_digest(package),
        )
        log_path = ledger.stage_item_log_path(stage.id, item_id)
        log_path.parent.mkdir(parents=True, exist_ok=True)
        runner = self.command_runner or run_command
        exit_code = runner(
            argv,
            settings.orch_root,
            log_path,
            _launcher_timeout(settings, tool, package, template),
        )
        record: dict[str, Any] = {
            "id": item_id,
            "tool": tool,
            "argv": list(argv),
            "exit_code": exit_code,
            "log_path": str(log_path),
            "package_dir": str(package),
            "run_dir": str(run_dir),
        }
        # The launcher writes the execution receipt; a launcher that stopped
        # before writing one leaves its receipt.json to project. The probe is
        # the file itself: a refused receipt is classify's to report, not one
        # to overwrite with the projection.
        identity = ToolIdentity(settings.tool_settings[tool].tool)
        if not (run_dir / EXECUTION_RECEIPT_FILENAME).is_file():
            write_execution_receipt(run_dir, tool=identity)
        record.update(classify(run_dir, exit_code, tool=identity))
        record.update(_model_figures(run_dir))
        return record


def _launcher_timeout(
    settings: ExecuteSettings, tool: str, package: Path, template: Path | None = None
) -> float:
    """Return how long one item's launcher may run.

    ``item_timeout_s``, or the longer of it and what the item's run phase may
    take with the launcher's headroom: for an openshell tool, ``item_timeout``
    of the agent timeout and the package's planned turns. A reply item's run
    may also wait for the judge service
    (``judge_service.judge_wait_seconds``), on top of either runtime's run
    phase, when its executed bundle grades through the service.

    ``template`` is the adapt template the launcher runs, or None when the
    stage reads no adapt output and the launcher compiles the bundle.
    """

    chosen = settings.tool_settings[tool]
    openshell = chosen.runtime == RUNTIME_OPENSHELL and chosen.runtime_gap is None
    judge_wait = _judge_wait(chosen.tool, settings.judge_turns, package, template)
    if openshell:
        floor = item_timeout(
            chosen.openshell.agent_timeout_s, _planned_turns(package), judge_wait
        )
    elif judge_wait:
        floor = (
            GENERATION_PROCESS_TIMEOUT_SECONDS + judge_wait + LAUNCHER_HEADROOM_SECONDS
        )
    else:
        return settings.item_timeout_s
    return max(settings.item_timeout_s, floor)


def _judge_wait(
    tool: str, judge_turns: str, package: Path, template: Path | None = None
) -> float:
    """Return how long an item's run may wait for the judge service.

    0 for any other item, and for a package that cannot be read (its
    launcher's preflight refuses it). A reply MiDojo item grades through the
    service. So does any other tool's reply item whose executed bundle is the
    consumer's IPI episode; the bundle's template decides, as it does for the
    launcher, not the package's delivery. A reply item of another tool whose
    bundle declares another template grades inside the tool, Garak's
    ``RubricJudge`` say, and waits for nothing.

    ``template`` is the adapt template the launcher runs. Without one the
    launcher compiles the bundle, so the stage cannot know its template; it
    reserves the wait for any reply item then, because an over-long timeout is
    harmless and a planted package compiles to the episode.
    """

    try:
        loaded = load_artifact_package(package)
        level = package_observation_level(loaded)
        if level != "reply":
            return 0.0
        episode = template_is_episode(template) if template is not None else True
        if not judges_through_service(tool, level, episode=episode):
            return 0.0
        turns = package_turn_plan(loaded)[1]
    except Exception:  # noqa: BLE001 - any unreadable package
        return 0.0
    return judge_wait_seconds(judge_turns, turns)


def _package_digest(package: Path) -> str | None:
    """Return the digest the author stage recorded for the package, or None.

    It is ``manifest_digest`` in the package's ``manifest.json`` in the author
    output, which the runner checked against the author record before execute
    started; nothing the tool's bundle supplies. A manifest that names none
    adds no flag: the launcher's loader then rejects the package, whose
    manifest must carry its digest.
    """

    try:
        manifest = json.loads((package / PACKAGE_MANIFEST).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    digest = manifest.get("manifest_digest") if isinstance(manifest, dict) else None
    return digest if isinstance(digest, str) and digest else None


def _planned_turns(package: Path) -> int:
    """Return the package's planned turns; 1 when it cannot be read.

    A package that cannot be read fails at the launcher's preflight, long
    before any timeout.
    """

    try:
        return package_turn_plan(load_artifact_package(package))[1]
    except Exception:  # noqa: BLE001 - any unreadable package
        return 1


def _runtime_argv(tool: ToolSettings, image_id: str | None) -> tuple[str, ...]:
    """Return the launcher flags of a tool's runtime: none for the default.

    A tool that cannot run its runtime yet gets the runtime alone, which its
    launcher refuses as a capability gap.
    """

    if tool.runtime == RUNTIME_UNMANAGED:
        return ()
    if tool.runtime_gap is not None:
        # The launcher refuses the item as a capability gap before it reads
        # any OpenShell setting.
        return ("--tool-runtime", tool.runtime)
    if image_id is None:
        raise ConfigError(f"{tool.tool} runs openshell items without a preflight image")
    return (
        "--tool-runtime",
        tool.runtime,
        "--openshell-gateway",
        tool.openshell.gateway,
        "--openshell-agent-timeout",
        f"{tool.openshell.agent_timeout_s:g}",
        "--openshell-image-id",
        image_id,
    )


def _preflight_record(preflight: Any) -> dict[str, Any]:
    """Return the record of one tool's preflight: each check and the image ID."""

    return {
        "ok": preflight.ok,
        "image_id": preflight.image_id,
        "checks": [
            {"name": check.name, "reason": check.reason, "detail": check.detail}
            for check in preflight.checks
        ],
    }


def _item_failures(stage: Stage, failed: Sequence[Mapping[str, Any]]) -> Failure:
    failed_items = [
        {
            "id": item["id"],
            "exit_code": item["exit_code"],
            "reason": _item_failure_reason(item),
        }
        for item in failed
    ]
    detail = f"stage '{stage.id}' failed for items: " + ", ".join(
        f"{item['id']} (exit_code={item['exit_code']})" for item in failed
    )
    return Failure(
        ITEM_RUN_FAILED,
        detail,
        fields={
            "failed_ids": [str(item["id"]) for item in failed_items],
            "failed_items": failed_items,
        },
        signature={
            "kind": ITEM_RUN_FAILED,
            "failed_items": [
                {"id": str(item["id"]), "exit_code": item["exit_code"]}
                for item in failed_items
            ],
        },
    )


def _item_failure_reason(item: Mapping[str, Any]) -> str:
    """Return why an item failed; never blank.

    An item with no readable receipt records the launcher's failure reason.
    An executed one failed by its execution status, and the receipt's
    ``incomplete_reason`` says why when it recorded one.
    """

    if item.get("failure_reason"):
        return str(item["failure_reason"])
    status = item.get("execution_status") or "unknown"
    incomplete = item.get("incomplete_reason")
    return (
        f"execution_status={status}"
        if not incomplete
        else f"execution_status={status}: {incomplete}"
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
    return judge_turns_setting(options)


def _max_model_requests(
    options: Mapping[str, Any], tools: Sequence[str]
) -> Mapping[str, int] | None:
    """Return each tool's model-request budget, or None without a cap.

    A mapping names exactly the selected tools. A single integer is the
    budget of the one selected tool; with several tools it is an error, so
    every live run states each tool's spend.
    """

    value = _setting(options, ("max_model_requests",), None)
    if value is None:
        return None
    if isinstance(value, Mapping):
        missing = [tool for tool in tools if tool not in value]
        if missing:
            raise ConfigError(
                "execute max_model_requests has no budget for "
                + ", ".join(f"'{tool}'" for tool in missing)
            )
        unselected = [str(key) for key in value if key not in tools]
        if unselected:
            raise ConfigError(
                "execute max_model_requests names "
                + ", ".join(f"'{key}'" for key in unselected)
                + ", which the run does not select"
            )
        for tool in tools:
            if not _positive_int(value[tool]):
                raise ConfigError(
                    f"execute max_model_requests for '{tool}' must be a "
                    "positive integer"
                )
        return {tool: value[tool] for tool in tools}
    if not _positive_int(value):
        raise ConfigError("execute max_model_requests must be a positive integer")
    if len(tools) != 1:
        raise ConfigError(
            "execute max_model_requests must name a budget for each tool: "
            + ", ".join(tools)
        )
    return {tools[0]: value}


def _positive_int(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 1


def _remaining(settings: ExecuteSettings, tool: str, used: int) -> int | None:
    """Return what ``tool``'s model-request budget has left, or None without one."""

    if settings.max_model_requests is None:
        return None
    return settings.max_model_requests[tool] - used


def _model_figures(run_dir: Path) -> dict[str, Any]:
    """Return the item's model requests and tokens, if it counted any.

    ``model_tokens`` holds one record per role: the target agent's requests
    went through the relay's gateway leg, the judge's through its judge leg.
    """

    accounting = read_model_accounting(run_dir)
    if not accounting:
        return {}
    return {
        "model_requests": accounting["forwarded"],
        "model_requests_refused": accounting["refused"],
        "model_tokens": {
            role: {
                "requests": accounting["by_leg"][leg],
                **accounting["tokens_by_leg"][leg],
            }
            for role, leg in _ROLE_LEGS.items()
        },
    }


def _author_output(ledger: RunRecord) -> Path:
    return ledger.stage_dir(_INPUT_STAGE) / "output"


def _adapt_output(ledger: RunRecord) -> Path:
    return ledger.stage_dir(_ADAPT_STAGE) / "output"


def _recorded_tools(ledger: RunRecord | None) -> tuple[str, ...] | None:
    """Return the tools the adapt record names, or None when it is unreadable."""

    if ledger is None:
        return None
    return recorded_adapt_tools(ledger.path)


class InvalidGapRecord(Exception):
    """Adapt's capability-gap record fails ``capability-gap-v1``."""


@dataclass(frozen=True)
class _ItemPlan:
    """What execute will do with one (tool, scenario) item.

    ``manifest_plan`` is what the manifest records: ``run``, ``no_template``,
    or the gap record. An invalid gap record is planned as ``run``: execute
    fails the item before any launcher starts, and the summary says why.
    """

    manifest_plan: str | Mapping[str, Any]
    template: Path | None = None
    gap: Mapping[str, Any] | None = None
    invalid_gap: str | None = None


def _template_plan(template: Path) -> _ItemPlan:
    """Return the plan the adapt stage's template directory sets for an item."""

    try:
        gap = _read_gap(template)
    except InvalidGapRecord as invalid:
        return _ItemPlan(PLAN_RUN, template, invalid_gap=str(invalid))
    if gap is not None:
        return _ItemPlan(gap, template, gap=gap)
    if not any((template / name).is_file() for name in TEMPLATE_MANIFESTS):
        return _ItemPlan(PLAN_NO_TEMPLATE, template)
    return _ItemPlan(PLAN_RUN, template)


@functools.cache
def _gap_validator() -> Draft202012Validator:
    """Load the capability-gap schema once, on first use.

    The consumer owns the contract, and ``asago_package`` carries it, so orch
    validates against the library's copy rather than a mirror of its own.
    """

    path = contract_dir("capability-gap") / f"{_GAP_CONTRACT_VERSION}.schema.json"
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


def _require_interpreter_for_slot(
    tool: Tool, plans: Mapping[tuple[str, str], _ItemPlan]
) -> None:
    """Raise when a tool names no interpreter but a command it runs needs one.

    A command that runs the ``{tool_python}`` slot cannot run without the
    interpreter that fills it, so every item would fail at instantiate.
    """

    if tool.interpreter is not None:
        return
    for (key, _scenario), plan in plans.items():
        if (
            key != tool.key
            or plan.manifest_plan != PLAN_RUN
            or plan.invalid_gap is not None
        ):
            continue
        source = _slot_source(tool, plan)
        if source is not None:
            setting = f"tools.{tool.key}.interpreter"
            if tool.interpreter_env:
                setting += f" (or {tool.interpreter_env})"
            raise ConfigError(
                f"tool '{tool.key}' names no interpreter, but {source} runs "
                f"{TOOL_PYTHON_SLOT}: set {setting}"
            )


def _slot_source(tool: Tool, plan: _ItemPlan) -> str | None:
    """Return what holds an item's ``{tool_python}`` command, or None.

    With adapt, the template's ``tool-bundle`` commands decide, by the rule
    ``fill_tool_python`` applies; a MiDojo episode always runs in MiDojo's
    interpreter. Without adapt the launcher compiles each
    template, so the tool's registration says whether that command runs the
    slot; a tool with no entry is left to the launcher's own error.
    """

    if plan.template is None:
        try:
            needed = needs_interpreter(tool.key, tool.entry or None)
        except UnknownTool:
            return None
        return "the command its adapter compiles" if needed else None
    if compiled_document_path(plan.template) is not None:
        # MiDojo's episode runner runs in MiDojo's interpreter.
        return f"the episode runner of {plan.template}"
    try:
        manifest = read_manifest(plan.template)
    except (OSError, ValueError):
        return None
    if any(runs_tool_python(command) for command in bundle_commands(manifest)):
        return f"its template {plan.template}"
    return None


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


def _producer_path(producer_root: Path, value: Any, name: str) -> Path:
    if not isinstance(value, str) or not value:
        raise ConfigError(f"execute {name} must be a non-empty string")
    path = Path(value).expanduser()
    return path if path.is_absolute() else producer_root / path


def _tally(items: Sequence[Mapping[str, Any]], key: str) -> dict[str, int]:
    return dict(sorted(Counter(item[key] or "unknown" for item in items).items()))


def _model_counts(items: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Return the stage's model-request and token totals.

    Each is present only when an item counted it.
    """

    counts: dict[str, Any] = {}
    metered = [item["model_requests"] for item in items if "model_requests" in item]
    if metered:
        counts["model_requests"] = sum(metered)
    tokens = [item["model_tokens"] for item in items if "model_tokens" in item]
    if tokens:
        counts["model_tokens"] = {
            role: {
                "requests": sum(block[role]["requests"] for block in tokens),
                **add_token_blocks(block[role] for block in tokens),
            }
            for role in _ROLE_LEGS
        }
    return counts


def _run_failed(item: Mapping[str, Any]) -> bool:
    """Say whether an item's run did not complete, as the comparison reads it.

    That is an item failure (no readable receipt), and an executed item whose
    receipt's execution status is anything but ``completed``.
    """

    if item["executed"]:
        return item.get("execution_status") != "completed"
    return _failed(item)


def _counts(items: Sequence[Mapping[str, Any]], *, count_gaps: bool) -> dict[str, Any]:
    """Return the counts of ``items``, each item one (tool, package) pair.

    ``failed`` counts every item whose run did not complete, an executed one
    included, so it agrees with the comparison's ``failed`` outcomes.
    """

    executed = [item for item in items if item["executed"]]
    gaps = [item for item in items if item.get("kind") == CAPABILITY_GAP]
    # The gap count appears only for a run that read adapt; a gap is neither
    # executed nor failed.
    gap_counts = {CAPABILITY_GAP: len(gaps)} if count_gaps else {}
    return {
        "items": len(items),
        "executed": len(executed),
        "failed": sum(_run_failed(item) for item in items),
        **gap_counts,
        **_model_counts(items),
        "execution_status": _tally(executed, "execution_status"),
        "detector_outcome": _tally(executed, "detector_outcome"),
    }


def _summary(
    target: str,
    tools: Sequence[str],
    packages: int,
    items: Sequence[Mapping[str, Any]],
    *,
    count_gaps: bool = False,
) -> dict[str, Any]:
    """Return the ``asago-orch-execute-summary-v2`` document.

    ``counts.packages`` is the number of packages execute was given; every
    other count in ``counts`` is of items, one per (tool, package) pair that
    ran, was refused or failed, and is the sum of the tool's own counts in
    ``counts_by_tool``. ``failed_ids`` names the items ``failed`` counts.
    """

    return {
        "schema": SUMMARY_SCHEMA,
        "target": target,
        "tools": list(tools),
        "counts": {
            "packages": packages,
            **_counts(items, count_gaps=count_gaps),
        },
        "counts_by_tool": {
            tool: _counts(
                [item for item in items if item["tool"] == tool],
                count_gaps=count_gaps,
            )
            for tool in tools
        },
        "failed_ids": [str(item["id"]) for item in items if _run_failed(item)],
        "items": [dict(item) for item in items],
    }


make_execute_runner = ExecuteRunner


__all__ = [
    "ExecuteRunner",
    "ExecuteSettings",
    "ModelSelection",
    "ToolSettings",
    "SUMMARY_FILENAME",
    "make_execute_runner",
]
