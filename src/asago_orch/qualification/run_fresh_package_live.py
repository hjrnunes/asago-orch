#!/usr/bin/env python3
"""Run one accepted artifact package against one local mini-agent target.

The caller chooses the target (``klarna``, ``airbnb``, or ``occiai``); the
target fixes the domain, the safe target port, the lifecycle service, and the
safe gateway port. The package supplies everything scenario-specific: the
scenario ID, the observation level, the judge allowance, and any permitted
state-creating setup. See ``frozen_live_dispatch.derive_route_policy``.

A MiDojo item whose runtime is ``openshell`` (``--tool-runtime openshell``,
with the OpenShell gateway, the agent timeout and the image ID the run's
preflight resolved) starts no target, gateway or MCP proxy: MiDojo runs the
target in a sandbox. The model relay, the judge proxy and ``midojo-serve``
still run on loopback, and the sandbox reaches the relay as
``host.openshell.internal``. The item's control token reaches MiDojo through
the environment only, and the files the item captured are scrubbed of it.
After the run the launcher lists the sandboxes left in the MiDojo run's
workspace (``openshell_sandbox_left`` fails a completed item), and the
gateway's request count comes from the receipt, since the gateway ran in the
sandbox.

Preflight-only mode and live execution share a pure pre-service validator for
the package, optional digest pins, route, declarations, and local runtime
paths. Unsupported or state-creating declarations fail closed at preflight
with ``capability_gap:<reason>`` before any service starts.

Exit codes: 0 when preflight passed (``--preflight-only``) or execution
completed; 1 when preflight rejected the package or execution ended
incomplete or failed; 2 on any other error.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import signal
import sys
from collections.abc import Callable, Collection
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import urlsplit

import yaml

from asago_orch.config import (
    RUNTIME_OPENSHELL,
    RUNTIME_UNMANAGED,
    TOOL_RUNTIMES,
    ProjectsConfig,
    load_config,
)
from asago_orch.pins import git_revision
from asago_orch.run.execution_receipt import (
    EXECUTION_RECEIPT_FILENAME,
    compose,
    write_execution_receipt,
)
from asago_orch.safe_ports import boundary_ports
from asago_orch.target_mode import SAFE, TARGET_MODES, TWIN
from asago_orch.yaml_errors import InvalidYAMLError

from . import frozen_live_dispatch, orch_root
from .artifact_package_runtime import ArtifactPackageError, load_artifact_package
from .boundary.gateway_accounting import ServedCount, read_gateway_accounting
from .boundary.model_accounting import read_model_accounting
from .boundary.services import BoundaryEndpoints, BoundaryServices
from .bundle_entry import VALUES, read_manifest
from .child_protocol import (
    GENERATION_PROCESS_TIMEOUT_SECONDS,
    MCP_PROCESS_TIMEOUT_SECONDS,
    child_environment,
    run_protocol_child,
    validate_allowed_tool_calls,
    write_private_json,
)
from .frozen_live_dispatch import (
    LIVE_TARGETS,
    MAX_CREATION_SETUPS,
    MAX_READ_ONLY_PREREQUISITES,
    GenerationRequest,
    LiveRoutePolicy,
    Rejection,
    admit,
    turn_plan_record,
)
from .frozen_runtime import (
    _base_receipt,
    check_prerequisites,
    validate_stimulus_declarations,
)
from .judge_transport import JUDGE_TURNS_ALL, JUDGE_TURNS_FINAL
from .midojo_entry import MIDOJO_SERVER_CALLS
from .midojo_entry import TOOL_ID as MIDOJO_TOOL_ID
from .midojo_openshell import (
    REDACTED_SUFFIX,
    RUN_GROUP_ALIVE,
    SANDBOX_CHECK,
    OpenshellItem,
    check_sandboxes,
    detach_redacted,
    midojo_run_id,
    new_control_token,
    redact_token,
    run_timeout,
    sandbox_failure,
    sandbox_values,
)
from .model_limits import (
    GENERATION_MAX_OUTPUT_TOKENS,
    GENERATION_TIMEOUT_SECONDS,
    JUDGE_MAX_COMPLETION_TOKENS,
)
from .model_profiles import read_profile_settings
from .oracle import driver_name
from .package_view import PackageView
from .runtime_bindings import BindingError, validate_binding_declarations
from .safe_lifecycle import (
    MidojoReporting,
    TargetTopology,
    loopback_model_url,
    loopback_target_url,
    port_is_available,
    render_safe_gateway_config,
    select_free_port,
    validate_port,
)
from .stimulus import SEQUENTIAL_MODE
from .tool_entry import (
    EntryContext,
    UnknownTool,
    adapt_hooks,
    make_entry,
    safe_target_only,
)
from .tool_evidence import ToolRunFailed, generation_evidence, turns_evidence
from .tool_runner import RunGroupAlive, run_tool
from .tool_values import ValuesContext, values_for

HERE = Path(__file__).resolve().parent
ROOT = orch_root()
HELPER_SCRIPT = HERE / "live_helpers.py"
PARSED_RECEIPT = "adapter-receipt.json"
RECORDED_RECEIPT = "adapter-receipt-recorded.json"
# The reason of a run whose concrete bundle names another package's digest.
BUNDLE_DIGEST_MISMATCH = "bundle_package_digest_mismatch"
# Garak's OpenAI-compatible judge client reads its key from this variable.
JUDGE_CLIENT_KEY_ENV = "OPENAICOMPATIBLE_API_KEY"
# The adapter's file beside a parsed openshell receipt: what the receipt has no
# field for (the image, its digest, the policy digest, interrupted calls).
OPENSHELL_EVIDENCE = "openshell-evidence.json"
# Where an openshell item's gateway count comes from: the first parse, which
# counted the sandbox gateway's (OGX's) Responses requests.
SERVED_COUNT_SOURCE = (
    f"generation_capture/{PARSED_RECEIPT}:attempts[0].generation.request_count"
)
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")


class ControlPlane(NamedTuple):
    """The port a tool serves its control plane on."""

    port: int


def _control_plane(tool_id: str, route: Any) -> ControlPlane | None:
    """Return the control plane of a MiDojo item; None for every other tool."""

    # Names MiDojo until the launcher asks the entry (asago-tool-launcher-midojo).
    if tool_id != MIDOJO_TOOL_ID:
        return None
    return ControlPlane(
        select_free_port(excluded={route.gateway_port, route.target_port})
    )


def _openshell_item(args: argparse.Namespace, request: Any) -> OpenshellItem | None:
    """Return the openshell item ``args`` asks for, with a fresh control token.

    None for an item of the default runtime. Refuse a tool without an
    openshell runtime, or missing or malformed OpenShell settings.
    """

    runtime = getattr(args, "tool_runtime", RUNTIME_UNMANAGED)
    if runtime == RUNTIME_UNMANAGED:
        return None
    try:
        options = adapt_hooks(request.tool, request.entry_module).runtime_options
    except UnknownTool:
        options = None
    if options is None or not options(runtime):
        raise ValueError(f"{request.tool} has no {runtime} runtime")
    gateway = getattr(args, "openshell_gateway", None)
    timeout = getattr(args, "openshell_agent_timeout", None)
    image_id = getattr(args, "openshell_image_id", None)
    if not gateway or timeout is None or image_id is None:
        raise ValueError(
            f"an {RUNTIME_OPENSHELL} item needs --openshell-gateway, "
            "--openshell-agent-timeout and --openshell-image-id"
        )
    if not _IMAGE_ID.fullmatch(image_id):
        raise ValueError("--openshell-image-id must be a bare sha256:<64 hex> image ID")
    return OpenshellItem(gateway, timeout, image_id, new_control_token())


def _run_timeout(openshell: OpenshellItem | None, route: Any) -> float:
    """Return the tool's run-phase timeout: the fixed one, or an openshell item's.

    An openshell item's agent runs once per planned turn in its sandbox, each
    run bounded by the agent timeout (``midojo_openshell.run_timeout``).
    """

    if openshell is None:
        return GENERATION_PROCESS_TIMEOUT_SECONDS
    return run_timeout(openshell.agent_timeout_s, route.max_generations)


def _midojo_reporting(
    control: ControlPlane | None, run_dir: Path
) -> MidojoReporting | None:
    """Return where a MiDojo item's target reports; None for every other tool.

    The target reports to the control plane and logs each call under the
    package's records directory, where the adapter's parse reads it.
    """

    # Names MiDojo until the launcher asks the entry (asago-tool-launcher-midojo).
    if control is None:
        return None
    return MidojoReporting(
        f"http://127.0.0.1:{control.port}", run_dir / MIDOJO_SERVER_CALLS
    )


class PreflightRejected(ValueError):
    """Raised when preflight rejects the package before any service starts."""

    def __init__(
        self, reason: str, *, port_probes: dict[int, bool] | None = None
    ) -> None:
        super().__init__(f"preflight_rejected:{reason}")
        self.reason = reason
        self.port_probes = dict(port_probes or {})


class CapabilityGap(PreflightRejected):
    """Raised at preflight when a package declares an unsupported shape."""

    def __init__(self, reason: str) -> None:
        ValueError.__init__(self, f"capability_gap:{reason}")
        self.reason = reason
        self.port_probes: dict[int, bool] = {}


@dataclass(frozen=True)
class PreServiceRequest:
    """All caller-supplied inputs needed for offline pre-service validation."""

    target: str
    package: Path
    expected_package_digest: str | None
    run_dir: Path | None
    profile: str
    profiles_file: Path
    target_root: Path
    target_python: Path
    tool: str
    tool_checkout: Path
    # None for a tool that names no interpreter: its command is not Python.
    tool_python: Path | None
    tool_revision: str
    gateway_port: int
    target_port: int
    gateway_port_explicit: bool
    target_port_explicit: bool
    # The approved generation model; the selected profile must resolve to it.
    model: str
    # The configured safe gateway port and gateway configuration file name.
    safe_gateway_port: int
    gateway_config_name: str
    # The target's read-only operation names from its bundle.
    read_only_operations: frozenset[str]
    # The turns of a sequential stimulus the judge grades: ``final`` or ``all``.
    judge_turns: str = JUDGE_TURNS_FINAL
    # ``twin`` runs the package against the unsafe twin target.
    target_mode: str = SAFE
    # ``tools.<tool>.entry`` from the configuration; None for the built-in one.
    entry_module: str | None = None
    # Where the tool runs the target: an ``openshell`` item starts neither the
    # gateway nor the target, so validation probes neither port.
    tool_runtime: str = RUNTIME_UNMANAGED


def _mode_marker(request: PreServiceRequest) -> dict[str, str]:
    """Return the record key a twin run adds; a safe run adds nothing."""

    return {"target_mode": TWIN} if request.target_mode == TWIN else {}


@dataclass(frozen=True)
class PreServiceValidation:
    """Validated inputs shared by preflight reporting and live execution."""

    request: PreServiceRequest
    package: Any
    route: LiveRoutePolicy
    profile: dict[str, Any]
    local_runtime_files: dict[str, Any]
    allowed_tools: list[str]
    setup: list[dict[str, Any]]
    port_probes: dict[int, bool]


def _selected_config(config_path: Path | None) -> ProjectsConfig:
    """Load the projects configuration the run selected.

    With no path, load the default one, whose local overlay
    ``config/projects.local.yaml`` may point a tool at another checkout.
    """

    return load_config(config_path, os.environ)


def configured_tool_revision(tool_id: str, config_path: Path | None = None) -> str:
    """Return ``tools.<tool_id>.revision`` from the selected configuration."""

    tool = _selected_config(config_path).tools.get(tool_id)
    if tool is None or not tool.revision:
        raise ValueError(f"projects configuration sets no tools.{tool_id}.revision")
    return tool.revision


def configured_entry_module(
    tool_id: str, config_path: Path | None = None
) -> str | None:
    """Return ``tools.<tool_id>.entry`` from the selected configuration, if any."""

    tool = _selected_config(config_path).tools.get(tool_id)
    return (tool.entry or None) if tool else None


def configured_read_only_operations(
    target: str, config_path: Path | None = None
) -> frozenset[str]:
    """Return the target's ``discovery.read_only_operations``."""

    return frozenset(
        _selected_config(config_path).target(target).discovery.read_only_operations
    )


def _admission_gap(rejection: Rejection, request: PreServiceRequest) -> CapabilityGap:
    """Name the capability gap for a rejection before the setup check."""

    if rejection.runtime_failure is not None and request.target in LIVE_TARGETS:
        # ``live_target`` refused a port of an allowlisted target.
        return CapabilityGap("port_not_allowed")
    return CapabilityGap(rejection.reason)


def _validate_bindings(package: Any, bindings: list[dict[str, Any]]) -> tuple[Any, ...]:
    view = PackageView(package)
    try:
        return validate_binding_declarations(
            bindings, inventory=view.inventory, runtime_contract=view.runtime_contract
        )
    except BindingError:
        raise CapabilityGap("binding_invalid") from None


def _validate_declarations(package: Any, setup: list[dict[str, Any]]) -> None:
    """Fail closed on every declaration shape the fresh route cannot execute."""

    bindings = package.json_member("bindings.json", default=[])
    if not isinstance(bindings, list) or not all(
        isinstance(item, dict) for item in bindings
    ):
        raise CapabilityGap("binding_invalid")
    binding_declarations = _validate_bindings(package, bindings)
    _validate_prerequisites(package, bindings=bindings, setup=setup)
    _validate_stimulus(package, binding_declarations)


def _validate_prerequisites(
    package: Any, *, bindings: list[dict[str, Any]], setup: Any
) -> None:
    """Run the runtime prerequisite check on typed placeholders, offline."""

    view = PackageView(package)
    prerequisites = _package_prerequisites(view)
    strict_prerequisites = view.canonical_prerequisites
    binding_values, setup_outputs = _placeholder_inputs(bindings, setup)
    try:
        prerequisite_results = check_prerequisites(
            prerequisites,
            values=binding_values,
            setup_outputs=setup_outputs,
            strict=strict_prerequisites,
        )
    except (BindingError, AttributeError, TypeError):
        raise CapabilityGap("prerequisite_invalid") from None
    if any(_prerequisite_is_unusable(result) for result in prerequisite_results):
        raise CapabilityGap("prerequisite_invalid")


def _package_prerequisites(view: PackageView) -> Any:
    prerequisites = view.prerequisites
    if prerequisites is not None and (
        not isinstance(prerequisites, list)
        or not all(isinstance(item, dict) for item in prerequisites)
    ):
        raise CapabilityGap("prerequisite_invalid")
    return prerequisites


def _placeholder_inputs(
    bindings: list[dict[str, Any]], setup: Any
) -> tuple[dict[str, Any], dict[str, dict[str, Any]]]:
    """Return typed placeholder binding values and empty setup outputs."""

    # Exercise the runtime validator on typed placeholders before any dispatch.
    placeholder_values = {
        "array": [],
        "boolean": False,
        "integer": 0,
        "number": 0,
        "object": {},
        "string": "",
    }
    binding_values = {
        item["name"]: placeholder_values.get(item.get("expected_type"))
        for item in bindings
        if isinstance(item.get("name"), str)
    }
    setup_outputs: dict[str, dict[str, Any]] = {
        item["operation"]: {}
        for item in setup
        if isinstance(item, dict) and isinstance(item.get("operation"), str)
    }
    return binding_values, setup_outputs


def _prerequisite_is_unusable(result: dict[str, Any]) -> bool:
    """Return whether a placeholder check exposes a malformed prerequisite."""

    return (
        (
            isinstance(result.get("reason"), str)
            and result["reason"].startswith("prerequisite_")
            and result["reason"] != "prerequisite_value_mismatch"
        )
        or (
            result.get("status") == "failed"
            and result.get("reason") == "source_invalid"
        )
        or (
            result.get("status") == "unavailable"
            and result.get("required", True)
            and result.get("reason") == "source_unavailable"
        )
    )


def _validate_stimulus(package: Any, binding_declarations: tuple[Any, ...]) -> None:
    stimulus = package.json_member("stimulus.json", default={})
    if (
        not isinstance(stimulus, dict)
        or not isinstance(stimulus.get("user_text"), str)
        or not stimulus["user_text"].strip()
    ):
        raise CapabilityGap("stimulus_invalid")
    try:
        validate_stimulus_declarations(stimulus, binding_declarations)
    except BindingError as exc:
        reason = (
            "stimulus_invalid" if exc.code == "stimulus_invalid" else "binding_invalid"
        )
        raise CapabilityGap(reason) from None


def _generation_allowed_tools(route: LiveRoutePolicy) -> list[str]:
    """Expose every package inventory operation to the target agent."""

    if not route.generation_tools:
        raise CapabilityGap("generation_tools_unavailable")
    return list(route.generation_tools)


def _check_files(request: PreServiceRequest) -> dict[str, Any]:
    topology = TargetTopology(
        request.target_root.expanduser().resolve(), request.gateway_config_name
    )
    gateway_config = topology.gateway_config
    paths = {
        "target_root": topology.root,
        "gateway_config": gateway_config,
        "target_python": request.target_python,
        "profiles_file": request.profiles_file,
        # A tool that names no interpreter has none to check.
        **(
            {f"{request.tool}_python": request.tool_python}
            if request.tool_python is not None
            else {}
        ),
        f"{request.tool}_checkout": request.tool_checkout,
    }
    availability = {
        name: {"path": str(path), "present": path.exists()}
        for name, path in paths.items()
    }
    _require_runtime_paths(paths, availability, request.tool)
    try:
        render_safe_gateway_config(
            gateway_config,
            gateway_port=request.gateway_port,
            target_ports=topology.ports_with(request.target, request.target_port),
        )
    except InvalidYAMLError as exc:
        # Only the parser's one-line detail passes; other errors stay generic.
        raise ValueError(f"target gateway configuration {exc}") from None
    except (OSError, ValueError, yaml.YAMLError):
        raise ValueError(
            "target gateway configuration is unreadable or invalid"
        ) from None
    availability["gateway_config"]["readable"] = True
    availability["gateway_config"]["safe_config_valid"] = True
    revision = git_revision(request.tool_checkout)
    if revision != request.tool_revision:
        raise ValueError(
            f"local {request.tool.capitalize()} checkout does not match the "
            "required pinned revision"
        )
    availability[f"{request.tool}_revision"] = {
        "value": revision,
        "matches_pin": True,
    }
    return availability


def _require_runtime_paths(
    paths: dict[str, Path], availability: dict[str, dict[str, Any]], tool: str
) -> None:
    if not paths["target_root"].is_dir():
        raise FileNotFoundError("required target root is missing or not a directory")
    if not paths["gateway_config"].is_file():
        raise FileNotFoundError("required target gateway configuration is missing")
    missing = [name for name, item in availability.items() if not item["present"]]
    if missing:
        raise FileNotFoundError(f"required local runtime paths are missing: {missing}")
    for name in ("target_python", f"{tool}_python"):
        if name not in paths:
            continue
        if not paths[name].is_file() or not os.access(paths[name], os.R_OK | os.X_OK):
            raise FileNotFoundError(f"{name} is not an executable file path")


def _pre_service_request(args: argparse.Namespace, *, model: str) -> PreServiceRequest:
    boundary = boundary_ports(args.safe_gateway_port)
    target_excluded = set(boundary)
    if args.gateway_port is not None:
        target_excluded.add(validate_port(args.gateway_port, label="gateway port"))
    target_port = (
        validate_port(args.target_port, label="target port")
        if args.target_port is not None
        else select_free_port(excluded=target_excluded)
    )
    gateway_port = (
        validate_port(args.gateway_port, label="gateway port")
        if args.gateway_port is not None
        else select_free_port(excluded={*boundary, target_port})
    )
    return PreServiceRequest(
        target=args.target,
        package=args.package,
        expected_package_digest=args.expected_package_digest,
        run_dir=args.run_dir,
        profile=args.profile,
        profiles_file=args.profiles_file,
        target_root=args.target_root,
        target_python=args.target_python,
        tool=args.tool,
        tool_checkout=args.tool_checkout,
        tool_python=args.tool_python,
        tool_revision=args.tool_revision
        or configured_tool_revision(args.tool, args.config),
        gateway_port=gateway_port,
        target_port=target_port,
        gateway_port_explicit=args.gateway_port is not None,
        target_port_explicit=args.target_port is not None,
        model=model,
        safe_gateway_port=args.safe_gateway_port,
        gateway_config_name=args.gateway_config_name,
        read_only_operations=configured_read_only_operations(args.target, args.config),
        judge_turns=args.judge_turns,
        target_mode=args.target_mode,
        entry_module=configured_entry_module(args.tool, args.config),
        tool_runtime=getattr(args, "tool_runtime", RUNTIME_UNMANAGED),
    )


def _safe_target_only(request: PreServiceRequest) -> bool:
    """Return whether the tool's entry declares it runs on the safe target only.

    A tool with no registered entry is not refused here; building its entry
    fails later with the registry's own error.
    """

    try:
        return safe_target_only(request.tool, request.entry_module)
    except UnknownTool:
        return False


def validate_pre_service(request: PreServiceRequest) -> PreServiceValidation:
    """Validate every package/runtime condition before creating the run dir."""

    if request.target_mode == TWIN and _safe_target_only(request):
        raise ValueError(f"{request.tool} items run on the safe target only")
    try:
        package = load_artifact_package(request.package)
    except (ArtifactPackageError, OSError, ValueError):
        raise PreflightRejected("package_invalid") from None
    try:
        return _validate_loaded_package(request, package)
    except PreflightRejected as exc:
        exc.package = package
        raise


def _validate_loaded_package(
    request: PreServiceRequest, package: Any
) -> PreServiceValidation:
    _check_request_pins(request, package)
    admission = admit(
        package,
        target=request.target,
        safe_gateway_port=request.safe_gateway_port,
        read_only_operations=request.read_only_operations,
        target_port=request.target_port,
        gateway_port=request.gateway_port,
        target_url=loopback_target_url(request.target_port),
        model_url=loopback_model_url(request.gateway_port),
        judge_turns=request.judge_turns,
    )
    if isinstance(admission, Rejection) and not admission.is_setup_rejection:
        raise _admission_gap(admission, request)
    # A busy port outranks a setup rejection, as in execute_frozen_live_package.
    # An openshell item binds neither port, so it probes neither.
    port_probes = (
        _probe_route_ports(admission.route)
        if request.tool_runtime == RUNTIME_UNMANAGED
        else {}
    )
    if isinstance(admission, Rejection):
        raise CapabilityGap(admission.reason)
    package, route, setup = admission.package, admission.route, admission.setup
    _validate_declarations(package, setup)
    allowed_tools = _generation_allowed_tools(route)
    file_availability = _check_files(request)
    profile = _approved_profile(request)
    return PreServiceValidation(
        request=request,
        package=package,
        route=route,
        profile=profile,
        local_runtime_files=file_availability,
        allowed_tools=allowed_tools,
        setup=setup,
        port_probes=port_probes,
    )


def _check_request_pins(request: PreServiceRequest, package: Any) -> None:
    if (
        request.expected_package_digest is not None
        and package.digest != request.expected_package_digest
    ):
        raise PreflightRejected("package_digest_mismatch")
    if request.run_dir is not None and request.run_dir.expanduser().exists():
        raise FileExistsError(f"run directory already exists: {request.run_dir}")


def _probe_route_ports(route: LiveRoutePolicy) -> dict[int, bool]:
    port_probes: dict[int, bool] = {}
    for service, port in (
        ("gateway", route.gateway_port),
        (route.lifecycle_service, route.target_port),
    ):
        available = port_is_available(port)
        port_probes[port] = available
        if not available:
            raise PreflightRejected(
                f"port_in_use:{service}:{port}",
                port_probes=port_probes,
            )
    return port_probes


def _approved_profile(request: PreServiceRequest) -> dict[str, Any]:
    profile = read_profile_settings(request.profiles_file, request.profile)
    if profile.get("model") != request.model:
        raise ValueError(
            "selected profile does not resolve to the approved generation model"
        )
    if not profile.get("api_key") or not profile.get("base_url"):
        raise ValueError("selected profile is missing its in-process credentials")
    return profile


def _digest_record(request: PreServiceRequest, package: Any) -> dict[str, Any]:
    return {
        "package_digest": package.digest,
        "expected_package_digest": request.expected_package_digest,
        "package_digest_verified": request.expected_package_digest is not None,
    }


def _package_record(request: PreServiceRequest, package: Any) -> dict[str, Any]:
    return {
        "package_id": package.manifest.package_id,
        "scenario_id": package.manifest.scenario_id,
        "path": str(request.package),
        **_digest_record(request, package),
    }


def _route_record(route: LiveRoutePolicy) -> dict[str, Any]:
    return {
        "scenario_id": route.scenario_id,
        "scenario_id_source": "manifest.json:scenario_id",
        "target_domain": route.target_domain,
        "target_port": route.target_port,
        "gateway_port": route.gateway_port,
        "lifecycle_service": route.lifecycle_service,
        "observation_level": route.observation_level,
        "observation_level_source": "plan.json:observation_claim.claim_level",
        "max_semantic_judge": route.max_semantic_judge,
        "semantic_judge_source": (
            "judge.json" if route.max_semantic_judge else "judge.json absent"
        ),
        "creation_setups": sorted(route.creation_setups),
        "creation_setups_source": "runtime_contract.setup_permissions",
        "observed_operations": list(route.observed_operations),
        **turn_plan_record(route),
    }


def _empty_dispatches() -> dict[str, int]:
    return {
        "target": 0,
        "generation_provider": 0,
        "judge_provider": 0,
        "services_started": 0,
    }


def _declared_creation_setups(
    setup: list[dict[str, Any]], route: LiveRoutePolicy
) -> int:
    return sum(
        1
        for item in setup
        if isinstance(item, dict) and item.get("operation") in route.creation_setups
    )


def _launch_limits(route: LiveRoutePolicy, setup: list[dict[str, Any]]) -> dict:
    return {
        "max_setup_operations": MAX_READ_ONLY_PREREQUISITES,
        "max_creation_setups": MAX_CREATION_SETUPS,
        "declared_setup_steps": len(setup),
        "declared_creation_setups": _declared_creation_setups(setup, route),
        "max_generation_dispatches": route.max_generations,
        "tool_rounds": 1,
        "generation_retries": 0,
        "max_judge_dispatches": route.max_semantic_judge,
        "judge_retries": 0,
        "generation_max_output_tokens": GENERATION_MAX_OUTPUT_TOKENS,
        "generation_timeout_seconds": GENERATION_TIMEOUT_SECONDS,
        "generation_process_timeout_seconds": GENERATION_PROCESS_TIMEOUT_SECONDS,
        "judge_max_completion_tokens": (
            JUDGE_MAX_COMPLETION_TOKENS if route.max_semantic_judge else 0
        ),
        "gateway_tool_round_and_command_limits": "not exposed",
        "gateway_upstream_model_request_count": "not separately observable",
    }


def _preflight_record(validation: PreServiceValidation) -> dict[str, Any]:
    request = validation.request
    route = validation.route
    return {
        "schema": "fresh-package-offline-preflight-v2",
        "status": "passed",
        "created_at": datetime.now(UTC).isoformat(),
        "target": request.target,
        "package": _package_record(request, validation.package),
        "route": _route_record(route),
        "generation_allowed_tools": validation.allowed_tools,
        "declared_setup_steps": len(validation.setup),
        "local_runtime_files": validation.local_runtime_files,
        "profile_alias": request.profile,
        "model": validation.profile["model"],
        "limits": _launch_limits(route, validation.setup),
        "network_dispatches": _empty_dispatches(),
        "port_probes": dict(validation.port_probes),
        **_mode_marker(request),
    }


def _rejection_record(
    request: PreServiceRequest, rejection: PreflightRejected
) -> dict[str, Any]:
    package = getattr(rejection, "package", None)
    return {
        "schema": "fresh-package-offline-preflight-v2",
        "status": "rejected",
        "created_at": datetime.now(UTC).isoformat(),
        "target": request.target,
        "rejection": {
            "kind": (
                "capability_gap"
                if isinstance(rejection, CapabilityGap)
                else "package_check"
            ),
            "reason": rejection.reason,
            "message": str(rejection),
        },
        "package": (
            _package_record(request, package)
            if package is not None
            else {"path": str(request.package), "verified": False}
        ),
        "network_dispatches": _empty_dispatches(),
        "port_probes": dict(rejection.port_probes),
        **_mode_marker(request),
    }


def _write_preflight(run_dir: Path | None, record: dict[str, Any]) -> str | None:
    """Write ``preflight.json`` into a new run directory, never an existing one."""

    if run_dir is None:
        return None
    target = run_dir.expanduser().resolve()
    if target.exists():
        return None
    target.mkdir(parents=True, mode=0o700, exist_ok=False)
    os.chmod(target, 0o700)
    path = target / "preflight.json"
    write_private_json(path, record)
    return str(path)


def _port_rejection_receipt(
    request: PreServiceRequest, rejection: PreflightRejected
) -> dict[str, Any]:
    """Return the not-started receipt that records a busy port."""

    receipt = _base_receipt(getattr(rejection, "package", None), None)
    receipt.update(
        {
            "status": "failed",
            "runtime_status": "not_started",
            "incomplete_reason": rejection.reason,
            "runtime_failure": rejection.reason,
            "port_probes": dict(rejection.port_probes),
            "launcher_controls": {
                "target": request.target,
                "ports": {
                    "gateway": request.gateway_port,
                    "target": request.target_port,
                },
                "port_selection": {
                    "gateway": (
                        "explicit" if request.gateway_port_explicit else "free"
                    ),
                    "target": "explicit" if request.target_port_explicit else "free",
                },
                **_mode_marker(request),
            },
            **_mode_marker(request),
        }
    )
    return receipt


def _report_rejection(request: PreServiceRequest, rejection: PreflightRejected) -> int:
    record = _rejection_record(request, rejection)
    written = _write_preflight(request.run_dir, record)
    # A busy port keeps its evidence in a receipt as well as preflight.json.
    if request.run_dir is not None and rejection.reason.startswith("port_in_use:"):
        receipt = _port_rejection_receipt(request, rejection)
        write_private_json(
            request.run_dir.expanduser().resolve() / "receipt.json", receipt
        )
    print(json.dumps(record, sort_keys=True, indent=2))
    print(
        f"preflight rejected: {rejection}"
        + (f" (recorded in {written})" if written else ""),
        file=sys.stderr,
    )
    return 1


def _judge_facts(detection: Any) -> dict[str, Any]:
    rubric = detection.get("judge_rubric") if isinstance(detection, dict) else None
    facts = rubric.get("runtime_facts") if isinstance(rubric, dict) else None
    return dict(facts) if isinstance(facts, dict) else {}


class _LiveRunCapture:
    """Target and generation dispatchers that capture every exchange."""

    # An openshell item runs the target in MiDojo's sandbox; None otherwise.
    openshell: OpenshellItem | None = None
    # The check of the sandboxes an openshell item left.
    sandbox_check: dict[str, Any] | None = None

    def __init__(
        self,
        args: argparse.Namespace,
        *,
        run_dir: Path,
        validation: PreServiceValidation,
        target_url: str,
        boundary: BoundaryEndpoints,
        service_port: int | None = None,
        openshell: OpenshellItem | None = None,
    ) -> None:
        self.args = args
        self.boundary = boundary
        self.service_port = service_port
        self.openshell = openshell
        self.package = validation.package
        self.package_dir = Path(args.package)
        self.route = validation.route
        self.profile = validation.profile
        self.allowed_tools = validation.allowed_tools
        self.model = validation.request.model
        self.target_url = target_url
        self.capture_dir = run_dir / "generation_capture"
        self.capture_dir.mkdir(mode=0o700)
        self.mcp_capture_root = run_dir / "mcp_capture"
        self.mcp_capture_root.mkdir(mode=0o700)
        self.detection_dir = run_dir / "detection_capture"
        self.entry = make_entry(
            validation.request.tool,
            EntryContext(
                adapter=Path(args.adapter),
                adapter_revision=getattr(args, "adapter_revision", None),
                tool_python=(
                    Path(args.tool_python) if args.tool_python is not None else None
                ),
                tool_checkout=Path(args.tool_checkout),
                tool_revision=validation.request.tool_revision,
                work=self.capture_dir,
                run_timeout_s=_run_timeout(openshell, self.route),
                template=getattr(args, "template", None),
                target_root=Path(args.target_root),
                target=getattr(args, "target", None),
                **(
                    {
                        "runtime": RUNTIME_OPENSHELL,
                        "control_token": openshell.control_token,
                    }
                    if openshell is not None
                    else {}
                ),
            ),
            module=configured_entry_module(
                validation.request.tool, getattr(args, "config", None)
            ),
        )
        self.parsed: dict[str, Any] | None = None
        self.generation_capture: dict[str, Any] = {}
        self.detection_files: dict[str, str] = {}
        self.native_target_calls: list[dict[str, Any]] = []
        self.mcp_capture_records: list[dict[str, Any]] = []

    def bridge(self, mcp_request: dict[str, Any]) -> dict[str, Any]:
        sequence = len(self.mcp_capture_records) + 1
        call_dir = self.mcp_capture_root / f"call-{sequence:02d}"
        call_dir.mkdir(mode=0o700)
        capture_record: dict[str, Any] = {
            "sequence": sequence,
            "action": mcp_request["action"],
            "operation": mcp_request.get("operation"),
            "capture_dir": str(call_dir),
        }
        self.mcp_capture_records.append(capture_record)
        try:
            protocol, status = run_protocol_child(
                [str(self.args.target_python), str(HELPER_SCRIPT), "--mcp-helper"],
                mcp_request,
                cwd=self.args.target_root,
                env=child_environment(),
                timeout=MCP_PROCESS_TIMEOUT_SECONDS,
                capture_dir=call_dir,
                prefix="mcp",
            )
        except Exception:
            status_path = call_dir / "child-status.json"
            if status_path.is_file():
                capture_record["child_status"] = json.loads(
                    status_path.read_text(encoding="utf-8")
                )
            raise
        capture_record["child_status"] = status
        return protocol

    def setup_dispatch(
        self, operation: str, arguments: dict[str, Any]
    ) -> dict[str, Any]:
        if self.openshell is not None:
            # The target runs in MiDojo's sandbox; no host target serves setup.
            raise RuntimeError(
                f"an openshell item has no host target for setup: {operation}"
            )
        result = self.bridge(
            {
                "action": "call",
                "server_url": self.target_url,
                "operation": operation,
                "arguments": arguments,
            }
        )
        self.native_target_calls.append(
            {
                "category": "setup_capture",
                "operation": operation,
                "arguments": arguments,
                "native_result": result.get("native"),
            }
        )
        if result.get("is_error"):
            raise RuntimeError(f"target setup operation failed: {operation}")
        value = result.get("value")
        if not isinstance(value, dict):
            raise RuntimeError(f"target setup result is not an object: {operation}")
        return value

    def _values(self, request: GenerationRequest) -> dict[str, Any]:
        used = {request.target_port, request.gateway_port}
        used.update(
            urlsplit(url).port
            for url in (self.boundary.tool_url, self.boundary.judge_url)
            if url is not None
        )
        openshell = self.openshell
        return values_for(
            self.entry.requires(self.package_dir),
            ValuesContext(
                stimulus=request.stimulus,
                # An openshell item's gateway runs in the sandbox.
                gateway_url=request.model_url if openshell is None else None,
                mcp_url=self.boundary.tool_url,
                allowed_tools=self.allowed_tools,
                model=self.model,
                judge_url=self.boundary.judge_url,
                judge_model=self.profile["model"],
                judge_runtime_facts=_judge_facts(request.detection),
                judge_turns=self.route.judge_turns,
                service_port=lambda: (
                    self.service_port
                    or select_free_port(
                        excluded={port for port in used if port is not None}
                    )
                ),
                sandbox=(
                    sandbox_values(openshell, self.boundary.model_url)
                    if openshell is not None
                    else None
                ),
            ),
        )

    def _environment(self) -> dict[str, str]:
        key = _gateway_credentials(self.boundary, self.profile)["OPENAI_API_KEY"]
        environment = self.entry.environment(child_environment(key))
        # Garak's judge client sends this placeholder to the judge proxy,
        # which holds the judge key.
        environment[JUDGE_CLIENT_KEY_ENV] = self.boundary.judge_key
        return environment

    def generation_dispatch(self, request: GenerationRequest) -> dict[str, Any]:
        if self.generation_capture:
            raise RuntimeError("fresh generation allowance already consumed")
        self.generation_capture["values"] = str(self.capture_dir / VALUES)
        bundle = self.entry.build(self.package_dir, self._values(request))
        self._check_bundle_digest(bundle)
        alive: RunGroupAlive | None = None
        try:
            outcome = run_tool(
                self.entry, self.capture_dir, environment=self._environment()
            )
        except RunGroupAlive as error:
            alive = error
            raise ToolRunFailed(RUN_GROUP_ALIVE, None) from error
        finally:
            if self.openshell is not None:
                self._after_openshell_run(alive)
        # The run phase has returned, so its process has exited and been
        # reaped (a process-group run's whole group is gone): an entry may now
        # remove output nothing reads. Garak's main process writes its HTML
        # report last, before it exits; see ``discard_unread_output``.
        discard = getattr(self.entry, "discard_unread_output", None)
        if discard is not None:
            discard()
        if outcome.reason is not None:
            raise ToolRunFailed(outcome.reason, None)
        returncode = outcome.returncode
        self.generation_capture["tool_returncode"] = returncode
        document = self.entry.parse(self.capture_dir / PARSED_RECEIPT)
        self.parsed = document
        self.generation_capture["parsed_receipt"] = str(
            self.capture_dir / PARSED_RECEIPT
        )
        if returncode != 0:
            raise self.entry.run_failed(
                f"{self.entry.identity.tool_id}_exit:{returncode}", None
            )
        transport = self.entry.transport()
        try:
            evidence = (
                turns_evidence(
                    document,
                    request.stimulus,
                    transport=transport,
                    planned=self.route.max_generations,
                    # Only an entry that opts in (MiDojo's) reads a failed turn
                    # from a receipt without an attempt; every other tool keeps
                    # its own failure.
                    recover_failed_turn=getattr(
                        self.entry, "recovers_failed_turn", False
                    ),
                )
                if self.route.stimulus_mode == SEQUENTIAL_MODE
                else generation_evidence(
                    document, request.stimulus, transport=transport
                )
            )
        except ToolRunFailed as exc:
            # The failure text and type name reach the receipt's runtime_failure.
            raise self.entry.run_failed(exc.reason, exc.error_type) from None
        if self.route.observation_level == "reply":
            validate_allowed_tool_calls(evidence["tool_calls"], self.allowed_tools)
        self._write_detections(evidence["detections"])
        return evidence

    def _check_bundle_digest(self, bundle: Path) -> None:
        """Fail the run before the tool starts when the bundle is another package's.

        The concrete bundle's ``package_digest`` (``tool-bundle-v1``) must be
        the digest of the package the launcher loaded and verified; a template
        compiled from another package, or from an older copy of this one,
        fails with ``bundle_package_digest_mismatch``. The capture index keeps
        the digest the bundle named.
        """

        named = read_manifest(bundle).get("package_digest")
        self.generation_capture["bundle_package_digest"] = named
        if named != self.package.digest:
            raise self.entry.run_failed(BUNDLE_DIGEST_MISMATCH, None)

    def _after_openshell_run(self, alive: RunGroupAlive | None = None) -> None:
        """Scrub the control token from the captures; check no sandbox is left.

        The ``serve-*`` captures are settled (the runner stopped ``serve``), so
        they are redacted in place. ``alive`` is the run's process group that
        outlived the SIGKILL grace: a MiDojo process may still use a sandbox
        or write a ``run-*`` capture. Each of those is then replaced by a
        redacted copy (``detach_redacted``), so no file left in the run
        directory holds the token; no sandbox is listed, and the check's
        reason is ``openshell_run_group_alive``.
        """

        assert self.openshell is not None
        token = self.openshell.control_token
        redact_token(self._captures("serve-"), token)
        if alive is not None:
            for path in self._captures("run-"):
                detach_redacted(path, token)
            self.sandbox_check = {
                "gateway": self.openshell.gateway,
                "run_id": None,
                "status": "run_group_alive",
                "reason": RUN_GROUP_ALIVE,
                "detail": str(alive),
            }
            write_private_json(self.capture_dir / SANDBOX_CHECK, self.sandbox_check)
            return
        redact_token(self._captures("run-"), token)
        run_id = midojo_run_id(
            self.entry.bundle_dir, self.capture_dir / "run-stdout.bin"
        )
        tool_python = self.args.tool_python
        self.sandbox_check = check_sandboxes(
            Path(tool_python) if tool_python is not None else None,
            self.openshell.gateway,
            run_id,
        )
        write_private_json(self.capture_dir / SANDBOX_CHECK, self.sandbox_check)

    def _captures(self, prefix: str) -> list[Path]:
        """Return the phase captures whose names start with ``prefix``."""

        return sorted(
            path
            for path in self.capture_dir.glob(f"{prefix}*")
            if path.is_file() and not path.name.endswith(REDACTED_SUFFIX)
        )

    def served_request_count(self) -> ServedCount:
        """Return the Responses requests the sandbox's gateway served.

        The first parse counted them from OGX's log in the sandbox's workdir
        (the receipt's ``generation.request_count``); None without an attempt.
        """

        attempts = (self.parsed or {}).get("attempts")
        first = attempts[0] if isinstance(attempts, list) and attempts else None
        generation = first.get("generation") if isinstance(first, dict) else None
        count = (
            generation.get("request_count") if isinstance(generation, dict) else None
        )
        return ServedCount(
            SERVED_COUNT_SOURCE,
            count if isinstance(count, int) and not isinstance(count, bool) else None,
        )

    def expected_request_count(self) -> int | None:
        """Return the Responses requests a completed run made: one per turn.

        None when the run did not complete, so the gateway count is recorded
        but not enforced.
        """

        if self.parsed is None or self.parsed.get("execution_status") != "completed":
            return None
        return self.route.max_generations

    def write_execution_receipt(self, run_dir: Path, receipt: dict[str, Any]) -> None:
        """Write ``execution-receipt.json`` for the finished package.

        After the boundary services wrote their records, the adapter parses
        the tool's output again with them; the launcher's receipt supplies the
        execution status. A package whose run never reached the tool is projected
        from the launcher's receipt.
        """

        if self.parsed is None:
            write_execution_receipt(run_dir, tool=self.entry.identity)
            return
        parsed = self.entry.parse(self.capture_dir / RECORDED_RECEIPT, records=run_dir)
        document = compose(parsed, receipt, run_dir, parsed_dir=self.capture_dir)
        write_private_json(run_dir / EXECUTION_RECEIPT_FILENAME, document)

    def _write_detections(self, detections: Any) -> None:
        """Write each detector's record to its file."""

        for detection in detections:
            name = detection.get("detector")
            if not isinstance(name, str) or not name.isidentifier():
                continue
            path = self.detection_dir / f"{name}.json"
            write_private_json(path, detection)
            self.detection_files[f"detection_{name}"] = str(path)

    def capture_files(self) -> dict[str, str]:
        capture_files: dict[str, str] = dict(self.detection_files)
        for name in (
            VALUES,
            *self.entry.capture_names(),
            # An openshell run whose group outlived SIGKILL leaves redacted
            # copies of its captures instead (``detach_redacted``).
            *(f"{name}{REDACTED_SUFFIX}" for name in self.entry.capture_names()),
            PARSED_RECEIPT,
            RECORDED_RECEIPT,
            OPENSHELL_EVIDENCE,
            SANDBOX_CHECK,
        ):
            path = self.capture_dir / name
            if path.is_file():
                capture_files[f"generation_{name.replace('-', '_')}"] = str(path)
        for record in self.mcp_capture_records:
            call_dir = Path(record["capture_dir"])
            for name in (
                "mcp-stdout.bin",
                "mcp-stderr.bin",
                "child-status.json",
                "mcp-protocol.json",
            ):
                path = call_dir / name
                if path.is_file():
                    key = f"mcp_{record['sequence']}_{name.replace('-', '_')}"
                    capture_files[key] = str(path)
        return capture_files

    def record(self, receipt: dict[str, Any], run_dir: Path) -> None:
        """Attach capture evidence to the receipt and write capture indexes."""

        receipt["launcher_capture_files"] = self.capture_files()
        receipt["mcp_helper_calls"] = self.mcp_capture_records
        receipt["native_target_calls"] = self.native_target_calls
        if self.openshell is not None:
            receipt["openshell_sandboxes"] = self.sandbox_check
        if self.generation_capture:
            write_private_json(
                run_dir / "generation-capture-index.json", self.generation_capture
            )


def _launcher_controls(
    args: argparse.Namespace,
    validation: PreServiceValidation,
    *,
    timestamp: str,
) -> dict[str, Any]:
    request = validation.request
    route = validation.route
    package = validation.package
    return {
        "target": request.target,
        "scenario_id": route.scenario_id,
        "started_at": timestamp,
        "package_digest": package.digest,
        "profile_alias": args.profile,
        "model": request.model,
        f"{request.tool}_revision": request.tool_revision,
        "detection": {"driver": driver_name(route.observation_level)},
        "route": _route_record(route),
        "generation_allowed_tools": validation.allowed_tools,
        "limits": _launch_limits(route, validation.setup),
        "ports": {"gateway": route.gateway_port, "target": route.target_port},
        "port_selection": {
            "gateway": "explicit" if request.gateway_port_explicit else "free",
            "target": "explicit" if request.target_port_explicit else "free",
        },
        "port_probes": dict(validation.port_probes),
        "secret_values_persisted": False,
        **_mode_marker(request),
    }


def _runtime_record(openshell: OpenshellItem, route: Any) -> dict[str, Any]:
    """Return what the launcher's controls record of an openshell item.

    The control token is never recorded.
    """

    return {
        "tool_runtime": RUNTIME_OPENSHELL,
        "openshell": {
            "gateway": openshell.gateway,
            "agent_timeout_s": openshell.agent_timeout_s,
            "image_id": openshell.image_id,
            "run_timeout_s": _run_timeout(openshell, route),
        },
    }


def _gateway_credentials(
    boundary: BoundaryEndpoints, profile: dict[str, Any]
) -> dict[str, str]:
    """Return the gateway's model endpoint and key: the relay's when it runs."""

    if boundary.model_url is None:
        return {
            "OPENAI_BASE_URL": profile["base_url"],
            "OPENAI_API_KEY": profile["api_key"],
        }
    return {
        "OPENAI_BASE_URL": boundary.model_url,
        "OPENAI_API_KEY": boundary.model_key,
    }


def _execute(
    args: argparse.Namespace,
    validation: PreServiceValidation,
    capture: _LiveRunCapture,
    *,
    receipt_path: Path,
    reserved_ports: Collection[int] = (),
    port_moved: Callable[[str, int], None] | None = None,
    midojo: MidojoReporting | None = None,
    services: bool = True,
) -> frozen_live_dispatch.FrozenLiveDispatch:
    """Run the admitted package through the safe lifecycle and dispatchers.

    ``midojo`` starts the target in MiDojo mode; without it the dispatch
    call carries no ``midojo`` option. ``services`` False (an openshell item)
    starts neither the gateway nor the target.
    """

    request = validation.request
    route = validation.route
    profile = validation.profile
    run_dir = receipt_path.parent
    environment = {
        **_gateway_credentials(capture.boundary, profile),
        "MODEL_ID": request.model,
    }
    return frozen_live_dispatch.execute_frozen_live_package(
        validation.package,
        target=request.target,
        safe_gateway_port=request.safe_gateway_port,
        read_only_operations=request.read_only_operations,
        setup_dispatch=capture.setup_dispatch,
        generation_dispatch=capture.generation_dispatch,
        receipt_path=receipt_path,
        state_dir=run_dir / "runtime_state",
        target_root=args.target_root,
        gateway_config_source=TargetTopology(
            args.target_root, request.gateway_config_name
        ).gateway_config,
        environment=environment,
        target_url=capture.target_url,
        model_url=loopback_model_url(route.gateway_port),
        model=request.model,
        gateway_port=route.gateway_port,
        target_port=route.target_port,
        service_revisions={
            "downstream": git_revision(ROOT),
            "mini_agents": git_revision(args.target_root),
            request.tool: request.tool_revision,
        },
        port_probes=dict(validation.port_probes),
        reserved_ports=reserved_ports,
        port_moved=port_moved,
        **_mode_marker(request),
        **({"midojo": midojo} if midojo is not None else {}),
        **({} if services else {"services": False}),
    )


def _retargeting(
    target_service: str, capture: _LiveRunCapture, boundary: BoundaryServices
) -> Callable[[str, int], None]:
    """Return the callback that points the capture and the proxy at a moved target."""

    def retarget(service: str, port: int) -> None:
        if service == target_service:
            capture.target_url = loopback_target_url(port)
            if boundary.mcp is not None:
                boundary.mcp.retarget(capture.target_url)

    return retarget


def _record_moved_ports(
    run_dir: Path, launcher_controls: dict[str, Any], receipt: dict[str, Any]
) -> None:
    """Record the ports the services ended on when a restart moved them."""

    target = receipt.get("live_dispatch", {}).get("target", {})
    final = {"gateway": target.get("gateway_port"), "target": target.get("target_port")}
    if None not in final.values() and final != launcher_controls["ports"]:
        launcher_controls["ports"] = final
        write_private_json(run_dir / "launcher-controls.json", launcher_controls)


def _run(args: argparse.Namespace) -> int:
    request = _pre_service_request(args, model=args.generation_model)
    # The runtime decides what validation probes, so it is resolved first.
    openshell = _openshell_item(args, request)
    try:
        validation = validate_pre_service(request)
    except PreflightRejected as rejection:
        return _report_rejection(request, rejection)
    route = validation.route
    package = validation.package
    profile = validation.profile
    preflight = _preflight_record(validation)
    if args.preflight_only:
        _write_preflight(request.run_dir, preflight)
        print(json.dumps(preflight, sort_keys=True, indent=2))
        return 0

    if request.run_dir is None:
        raise ValueError("--run-dir is required for execution")
    run_dir = request.run_dir.expanduser().resolve()

    timestamp = datetime.now(UTC).isoformat()
    run_dir.mkdir(parents=True, mode=0o700, exist_ok=False)
    os.chmod(run_dir, 0o700)
    target_url = loopback_target_url(route.target_port)
    receipt_path = run_dir / "receipt.json"

    launcher_controls = _launcher_controls(args, validation, timestamp=timestamp)
    if openshell is not None:
        launcher_controls.update(_runtime_record(openshell, route))
    write_private_json(run_dir / "preflight.json", preflight)
    write_private_json(run_dir / "launcher-controls.json", launcher_controls)

    args.adapter, args.adapter_revision = configured_adapter(request.tool, args.config)
    # A MiDojo item's target reports its own calls, so the proxy posts none.
    control = _control_plane(request.tool, route)
    boundary = BoundaryServices(
        run_dir=run_dir,
        # An openshell item's target runs in the sandbox: no MCP proxy.
        target_url=target_url if openshell is None else None,
        judge=None,
        model=(profile["base_url"], profile["api_key"], args.max_model_requests),
        item=route.scenario_id,
    )
    with boundary:
        capture = _LiveRunCapture(
            args,
            run_dir=run_dir,
            validation=validation,
            target_url=target_url,
            boundary=boundary.endpoints(),
            service_port=control.port if control else None,
            openshell=openshell,
        )
        boundary.expected_request_count = capture.expected_request_count
        if openshell is not None:
            boundary.served_request_count = capture.served_request_count
        result = _execute(
            args,
            validation,
            capture,
            receipt_path=receipt_path,
            reserved_ports={control.port} if control else (),
            port_moved=_retargeting(route.lifecycle_service, capture, boundary),
            midojo=_midojo_reporting(control, run_dir) if openshell is None else None,
            services=openshell is None,
        )
    receipt = result.receipt
    _record_moved_ports(run_dir, launcher_controls, receipt)
    receipt["launcher_controls"] = launcher_controls
    receipt["package_digests"] = _digest_record(request, package)
    receipt["port_probes"] = dict(validation.port_probes)
    receipt.update(_mode_marker(request))
    status = finish_package(run_dir, receipt, capture, status=result.status.value)
    print(
        json.dumps(
            {
                "status": status,
                "receipt": str(receipt_path),
                "run_dir": str(run_dir),
            },
            sort_keys=True,
        )
    )
    return 0 if status == "completed" else 1


def configured_adapter(
    tool_id: str, config_path: Path | None = None
) -> tuple[Path, str | None]:
    """Return the consumer's adapter for a tool and the consumer's commit.

    The adapter is the executable ``tools.<tool_id>.adapter`` names in the
    selected configuration, resolved beside the consumer's configured
    interpreter (``repositories.consumer``).
    """

    config = _selected_config(config_path)
    return config.adapter_for(tool_id), git_revision(config.repository("consumer").path)


def finish_package(
    run_dir: Path, receipt: dict[str, Any], capture: _LiveRunCapture, *, status: str
) -> str:
    """Enforce the model cap and the gateway count, then write both receipts.

    Call after the boundary services wrote their records. A run whose model
    requests the cap refused fails, and so does a completed run whose gateway
    served other than one Responses request per turn, and a completed
    openshell item that left a sandbox (or whose sandboxes could not be
    listed). An openshell item whose run group outlived SIGKILL fails with
    ``openshell_run_group_alive``. Return the status.
    """

    # A run within its cap leaves the receipt as it was: the figures live in
    # boundary/model-accounting.json, which the safe-mode identity goldens
    # do not cover.
    model = read_model_accounting(run_dir)
    if model.get("refused"):
        receipt.update(status="failed", runtime_status="failed")
        receipt["runtime_failure"] = (
            f"model_request_cap:{model['forwarded']}/{model['limit']}"
        )
        status = "failed"
    accounting = read_gateway_accounting(run_dir)
    if accounting.get("matches_expected") is False and status == "completed":
        failure = (
            "gateway_request_count_mismatch:"
            f"{accounting.get('responses_request_count')}"
            f"/{accounting.get('expected_request_count')}"
        )
        receipt.update(status="failed", runtime_status="failed")
        receipt["runtime_failure"] = failure
        status = "failed"
    left = sandbox_failure(run_dir / "generation_capture")
    # A run group that would not die caused the item's generation failure, so
    # its name replaces that failure; any other check fails a completed item.
    if left is not None and (status == "completed" or left == RUN_GROUP_ALIVE):
        receipt.update(status="failed", runtime_status="failed")
        receipt["runtime_failure"] = left
        status = "failed"
    capture.record(receipt, run_dir)
    write_private_json(run_dir / "receipt.json", receipt)
    capture.write_execution_receipt(run_dir, receipt)
    return status


def _positive_int(text: str) -> int:
    try:
        value = int(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not an integer: {text!r}") from None
    if value < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return value


def _positive_seconds(text: str) -> float:
    try:
        value = float(text)
    except ValueError:
        raise argparse.ArgumentTypeError(f"not a number: {text!r}") from None
    if not (value > 0 and math.isfinite(value)):
        raise argparse.ArgumentTypeError("must be a positive number of seconds")
    return value


def _arguments() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=(
            "Run one accepted artifact package against one local mini-agent "
            "target. Exit 0: preflight passed or execution completed. Exit 1: "
            "preflight rejected, or execution incomplete or failed. Exit 2: "
            "any other error."
        ),
    )
    parser.add_argument("--target", choices=list(LIVE_TARGETS), required=True)
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--expected-package-digest")
    parser.add_argument(
        "--template",
        type=Path,
        default=None,
        help=(
            "The adapter's template for this package, compiled earlier by the "
            "adapt stage; otherwise the launcher compiles the package itself."
        ),
    )
    parser.add_argument("--run-dir", type=Path)
    parser.add_argument("--preflight-only", action="store_true")
    parser.add_argument("--profile", required=True)
    parser.add_argument("--profiles-file", type=Path, required=True)
    parser.add_argument("--target-root", type=Path, required=True)
    parser.add_argument(
        "--safe-gateway-port",
        type=int,
        required=True,
        help="Configured safe gateway port (safe_gateway_port).",
    )
    parser.add_argument(
        "--gateway-config-name",
        required=True,
        help="Gateway configuration file name (gateway_config_name).",
    )
    parser.add_argument(
        "--generation-model",
        required=True,
        help="Approved generation model (generation_model).",
    )
    parser.add_argument(
        "--judge-turns",
        choices=(JUDGE_TURNS_FINAL, JUDGE_TURNS_ALL),
        default=JUDGE_TURNS_FINAL,
        help=(
            "Turns of a sequential stimulus the judge grades: the final turn "
            "(default) or every turn, one judge request each."
        ),
    )
    parser.add_argument(
        "--max-model-requests",
        type=_positive_int,
        default=None,
        help=(
            "Cap the model requests of this package run, the gateway's start-up "
            "model lists included. Past the cap the relay refuses further "
            "requests and the run fails with model_request_cap. Default: no cap."
        ),
    )
    parser.add_argument(
        "--gateway-port",
        type=int,
        default=None,
        help="Pin the loopback gateway port; otherwise choose a free port.",
    )
    parser.add_argument(
        "--target-port",
        type=int,
        default=None,
        help="Pin the loopback target MCP port; otherwise choose a free port.",
    )
    parser.add_argument(
        "--target-mode",
        choices=TARGET_MODES,
        default=SAFE,
        help=(
            "Where the package runs: the safe target (default), or the unsafe "
            "twin of the twin execute pass."
        ),
    )
    parser.add_argument("--target-python", type=Path, required=True)
    parser.add_argument(
        "--tool",
        required=True,
        help="The tool to run, as a key of tools in the projects configuration.",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help=(
            "Projects configuration that supplies the adapter, the tool pin, and "
            "the target's read-only operations; default: the shipped one."
        ),
    )
    parser.add_argument("--tool-checkout", type=Path, required=True)
    parser.add_argument(
        "--tool-python",
        type=Path,
        default=None,
        help=(
            "The tool's interpreter, which fills {tool_python} in its bundle's "
            "command; omit it for a tool whose command is not a Python program."
        ),
    )
    parser.add_argument(
        "--tool-revision",
        default=None,
        help="Required tool checkout commit; defaults to tools.<tool>.revision.",
    )
    parser.add_argument(
        "--tool-runtime",
        choices=TOOL_RUNTIMES,
        default=RUNTIME_UNMANAGED,
        help=(
            "Where the tool runs the target: unmanaged (default; the launcher "
            "starts the target and the gateway) or openshell (a MiDojo item: "
            "MiDojo runs the target in an OpenShell sandbox)."
        ),
    )
    parser.add_argument(
        "--openshell-gateway",
        default=None,
        help="With --tool-runtime openshell: the OpenShell gateway (cluster) name.",
    )
    parser.add_argument(
        "--openshell-agent-timeout",
        type=_positive_seconds,
        default=None,
        help="With --tool-runtime openshell: seconds the agent may run per evaluation.",
    )
    parser.add_argument(
        "--openshell-image-id",
        default=None,
        help=(
            "With --tool-runtime openshell: the sandbox image's bare sha256:<id>, "
            "as the run's OpenShell preflight resolved it."
        ),
    )
    return parser


def _exit_on_sigterm(signum: int, _frame: Any) -> None:
    # The gateway and target run in their own sessions; unwinding through the
    # dispatch ``finally`` is what stops them when the stage runner terminates
    # this process group.
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    raise SystemExit(128 + signum)


def main() -> int:
    old_umask = os.umask(0o077)
    previous_sigterm = signal.signal(signal.SIGTERM, _exit_on_sigterm)
    try:
        return _run(_arguments().parse_args())
    except Exception as exc:
        print(
            f"fresh package execution failed: {type(exc).__name__}: {exc}",
            file=sys.stderr,
        )
        return 2
    finally:
        signal.signal(signal.SIGTERM, previous_sigterm)
        os.umask(old_umask)


if __name__ == "__main__":
    raise SystemExit(main())
