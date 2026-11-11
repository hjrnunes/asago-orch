#!/usr/bin/env python3
"""Run one accepted artifact package against one live target.

The caller chooses the target by its id in the projects configuration; its
config's endpoint block says how the target starts and serves, and the
launcher runs it on a free loopback port beside the safe gateway. The
package supplies everything scenario-specific: the scenario ID, the
observation level, the judge allowance, and any permitted state-creating
setup. See ``frozen_live_dispatch.derive_route_policy``.

An item whose runtime is ``openshell`` (``--tool-runtime openshell``, with
the OpenShell gateway, the agent timeout and the image ID the run's preflight
resolved) is refused as a capability gap when its tool cannot run the
target's items of that runtime (``AdaptHooks.runtime_gap``: for MiDojo, a
target whose ``runtime.openshell`` block cannot make an OpenShell runtime).
A tool that sandboxes its agent alone (``AdaptHooks.openshell_hosts_target``,
MiDojo's host interception) still has the target, the gateway and the MCP
proxy started on the host, as for an unmanaged item; any other openshell
item starts none of them: the tool runs the target in a sandbox. The model
relay, the judge proxy and the tool's control plane run on loopback, and the
sandbox reaches the relay as ``host.openshell.internal``. After the run the
launcher lists the sandboxes left in the tool run's workspace
(``openshell_sandbox_left`` fails a completed item) and keeps the record of
the telemetry check the runner ran on the sandbox before its first turn (a
failed check names the item's failure), and the gateway's request count comes
from the sandbox's gateway, not the host's: the entry's own count when it has
one (``sandbox_request_count``), else the receipt.

A reply MiDojo item's grading asks the consumer's judge service: the
launcher starts it on loopback once the boundary relays run, pointed at the
judge proxy with its placeholder key, gives the episode runner its URL and
token in the environment alone, and stops it when the item ends, before the
proxy's exchanges are written (``judge_service.JudgeService``). So does a
Garak reply item whose executed bundle declares the consumer's IPI episode
template (``garak-ipi-episode``): that bundle runs a MiDojo episode, which
asks the service. The service is the Garak adapter's, whatever tool runs the
item, and it records each model request it makes in its own JSONL file beside
its log. The bundle's manifest decides, not the package's delivery,
because the adapt stage compiles the template the item runs. A judge orch
approved separately from the target (``--judge-profile`` with
``--judge-profiles-file`` and ``--judge-model``) gives the service that
profile's model; without the three flags the target's profile judges, as it
always has. A service that does not listen leaves the item incomplete
without running it (``judge_service_unavailable``,
:func:`_judge_service_unavailable`). The item's
judge cap and run-phase timeout allow three asks of the service per
grading, MiDojo's most (``judge_service.judge_request_bound`` and
``judge_wait_seconds``), and the boundary judge proxy refuses any item's
judge request past its cap.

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
from collections.abc import Callable, Collection, Mapping, Sequence
from contextlib import ExitStack
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from asago_orch.config import (
    MIDOJO_INTERCEPTION_REMOTE,
    RUNTIME_OPENSHELL,
    RUNTIME_UNMANAGED,
    TOOL_RUNTIMES,
    ProjectsConfig,
    Target,
    TargetEndpoint,
    load_config,
    require_authorized,
)
from asago_orch.pins import git_revision
from asago_orch.run.execution_receipt import (
    EXECUTION_RECEIPT_FILENAME,
    compose,
    stamped,
    write_execution_receipt,
)
from asago_orch.yaml_errors import InvalidYAMLError

from . import frozen_live_dispatch, orch_root
from .boundary.gateway_accounting import ServedCount, read_gateway_accounting
from .boundary.judge_proxy import refused_requests
from .boundary.model_accounting import read_model_accounting, read_model_rows
from .boundary.services import BoundaryEndpoints, BoundaryServices
from .bundle_entry import RUN_SETTINGS, VALUES, AdapterFailed, read_manifest
from .child_protocol import (
    GENERATION_PROCESS_TIMEOUT_SECONDS,
    child_environment,
    validate_allowed_tool_calls,
    write_private_json,
)
from .frozen_live_dispatch import (
    MAX_CREATION_SETUPS,
    MAX_READ_ONLY_PREREQUISITES,
    GenerationRequest,
    LiveRoutePolicy,
    PreparationRequest,
    Rejection,
    admit,
    turn_plan_record,
    url_on_port,
)
from .frozen_runtime import _base_receipt
from .interceptor_service import (
    COMMAND as INTERCEPTOR_COMMAND,
)
from .interceptor_service import (
    InterceptorEndpoint,
    InterceptorService,
    InterceptorServiceError,
)
from .judge_route import (
    grades_through_service,
    judges_through_service,
    template_is_episode,
)
from .judge_service import (
    JUDGE_ASKS,
    JudgeEndpoint,
    JudgeService,
    JudgeServiceError,
    judge_wait_seconds,
)
from .judge_transport import JUDGE_TURNS_ALL, JUDGE_TURNS_FINAL
from .midojo_entry import TOOL_ID as MIDOJO_TOOL_ID
from .midojo_openshell import (
    RUN_GROUP_ALIVE,
    SANDBOX_CHECK,
    SANDBOX_TELEMETRY,
    OpenshellItem,
    check_sandboxes,
    midojo_run_id,
    run_timeout,
    sandbox_failure,
    sandbox_values,
    telemetry_failure,
)
from .model_limits import (
    GENERATION_MAX_OUTPUT_TOKENS,
    GENERATION_TIMEOUT_SECONDS,
    JUDGE_MAX_COMPLETION_TOKENS,
)
from .model_profiles import read_profile_settings
from .oracle import INCONCLUSIVE, driver_name
from .package_loader import ArtifactPackageError, load_artifact_package
from .package_view import PackageView
from .preparation import PREPARATION, Preparation
from .safe_lifecycle import (
    FREE_PORT_RANGE_ENV,
    free_port_range,
    loopback_model_url,
    port_is_available,
    render_safe_gateway_config,
    select_free_port,
    validate_port,
)
from .stimulus import SEQUENTIAL_MODE
from .target_launch import TargetLaunch
from .tool_entry import (
    EntryContext,
    UnknownTool,
    adapt_hooks,
    make_entry,
)
from .tool_evidence import ToolRunFailed, generation_evidence, turns_evidence
from .tool_runner import RunGroupAlive, run_tool
from .tool_values import ValuesContext, values_for

ROOT = orch_root()
PARSED_RECEIPT = "adapter-receipt.json"
RECORDED_RECEIPT = "adapter-receipt-recorded.json"
# The reason of a run whose concrete bundle names another package's digest.
BUNDLE_DIGEST_MISMATCH = "bundle_package_digest_mismatch"
# The incomplete reason of a reply MiDojo item whose judge service never listened.
JUDGE_SERVICE_UNAVAILABLE = "judge_service_unavailable"
# The incomplete reason of an item whose remote interceptor service never
# listened: the configuration asked for ``midojo_interception: remote``.
INTERCEPTOR_SERVICE_UNAVAILABLE = "interceptor_service_unavailable"
# Garak's OpenAI-compatible judge client reads its key from this variable.
JUDGE_CLIENT_KEY_ENV = "OPENAICOMPATIBLE_API_KEY"
# The adapter's file beside a parsed openshell receipt: what the receipt has no
# field for (the image, its digest, the policy digest, interrupted calls).
OPENSHELL_EVIDENCE = "openshell-evidence.json"
# The per-item record of which model each boundary leg names, written before
# the boundary starts. It holds no key and no URL.
MODEL_IDENTITY_PATH = "boundary/model-identity.json"
MODEL_IDENTITY_SCHEMA = "model-identity-v1"
# Where an openshell item's gateway count comes from: the first parse, which
# counted the sandbox gateway's (OGX's) Responses requests.
SERVED_COUNT_SOURCE = (
    f"generation_capture/{PARSED_RECEIPT}:attempts[0].generation.request_count"
)
# Where the count of an entry that counts the sandbox gateway's requests
# itself comes from: the gateway log in the sealed snapshot.
SANDBOX_COUNT_SOURCE = "generation_capture/snapshot.json:sandbox gateway log"
# How many free-port-range candidates an unmanaged MiDojo item reserves for its
# host interceptor: the first one it binds, the rest bind retries.
INTERCEPTOR_PORT_CANDIDATES = 3
# The tool whose adapter serves the judge service, whatever tool runs the
# item. It equals ``garak_entry.TOOL_ID``; the tool-boundary ratchet keeps
# this module from importing ``garak_entry``, so it holds the value as a
# constant, as ``judge_service.RECORD_NAME`` holds the record's name.
GARAK_TOOL_ID = "garak"
_IMAGE_ID = re.compile(r"sha256:[0-9a-f]{64}")


def _openshell_item(args: argparse.Namespace, request: Any) -> OpenshellItem | None:
    """Return the openshell item ``args`` asks for.

    None for an item of the default runtime. A tool that cannot run the
    target's items of the runtime (its ``runtime_gap``: for MiDojo, a target
    whose runtime block makes no OpenShell runtime) raises ``CapabilityGap``
    with its reason. Refuse a tool without an openshell runtime, or missing
    or malformed OpenShell settings.
    """

    runtime = getattr(args, "tool_runtime", RUNTIME_UNMANAGED)
    if runtime == RUNTIME_UNMANAGED:
        return None
    try:
        hooks = adapt_hooks(request.tool, request.entry_module)
    except UnknownTool:
        hooks = None
    gap = (
        hooks.runtime_gap(
            runtime, configured_target(args.target, getattr(args, "config", None))
        )
        if hooks and hooks.runtime_gap
        else None
    )
    if gap is not None:
        raise CapabilityGap(gap)
    if hooks is None or hooks.runtime_options is None:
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
    return OpenshellItem(
        gateway,
        timeout,
        image_id,
        hosts_target=hooks.openshell_hosts_target,
    )


def _run_timeout(
    openshell: OpenshellItem | None, route: Any, judge_wait: float = 0.0
) -> float:
    """Return the tool's run-phase timeout: the fixed one, or an openshell item's.

    An openshell item's agent runs once per planned turn in its sandbox, each
    run bounded by the agent timeout (``midojo_openshell.run_timeout``).
    ``judge_wait`` is how long grading may wait for the judge service
    (:func:`_judge_wait`); either timeout gets it on top.
    """

    if openshell is None:
        return GENERATION_PROCESS_TIMEOUT_SECONDS + judge_wait
    return run_timeout(openshell.agent_timeout_s, route.max_generations, judge_wait)


def _judge_wait(tool: str, route: Any, *, episode: bool = False) -> float:
    """Return how long the item's run may wait for the judge service; 0 without one.

    The run is allowed three asks of the service per grading, each waiting
    up to the episode's ``timeout_seconds`` (``judge_service.judge_wait_seconds``,
    which says when MiDojo asks each time).
    """

    if not judges_through_service(tool, route.observation_level, episode=episode):
        return 0.0
    return judge_wait_seconds(route.judge_turns, route.max_generations)


def _judge_asks(tool: str, *, episode: bool = False) -> int:
    """Return how many times the tool may ask the judge about one judged turn.

    MiDojo's ``reply_judge`` asks the judge service again without a run's
    blocked calls and without its unfinished ones, so an item that grades
    through the service is allowed three times the judge requests of one that
    asks a Garak detector model (``judge_service.JUDGE_ASKS``).
    """

    return JUDGE_ASKS if grades_through_service(tool, episode=episode) else 1


def _bundle_is_episode(entry: Any, package_dir: Path) -> bool:
    """Return whether the entry's executed bundle declares the IPI episode.

    The consumer compiles a Garak package to the ``garak-ipi-episode``
    template only when the package's items are MiDojo episodes, and the
    instantiated bundle's manifest keeps the template's name. Read it there:
    the package's own delivery does not say which template the adapt stage
    compiled (``--template``), and the bundle is what runs.

    Reading the template compiles it when the adapt stage supplied none; a
    compile that fails starts no service, because no bundle will run either.
    """

    try:
        template = entry.compiled_template(package_dir)
    except (AdapterFailed, OSError, ValueError):
        return False
    return template_is_episode(template)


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
    # The target config's endpoint block: how the target runs.
    target_endpoint: TargetEndpoint
    # The turns of a sequential stimulus the judge grades: ``final`` or ``all``.
    judge_turns: str = JUDGE_TURNS_FINAL
    # ``tools.<tool>.entry`` from the configuration; None for the built-in one.
    entry_module: str | None = None
    # Where the tool runs the target: an ``openshell`` item starts neither the
    # gateway nor the target, so validation probes neither port, unless the
    # tool sandboxes its agent alone (``hosts_target``).
    tool_runtime: str = RUNTIME_UNMANAGED
    hosts_target: bool = False
    # The judge orch approved separately from the target: its profile alias,
    # the profiles file it is read from and the model that alias must resolve
    # to. Give all three, or none and the target judges itself.
    judge_profile: str | None = None
    judge_profiles_file: Path | None = None
    judge_model: str | None = None
    # The models the use case approved beyond its generation model.
    approvals: tuple[str, ...] = ()
    # The target's gateway entry: its provider type and model id replace the
    # gateway config's own, and the relay takes its rewrite settings. None
    # renders the config as it is.
    target_gateway: Mapping[str, Any] | None = None


def _target_launch(request: PreServiceRequest) -> TargetLaunch:
    """Return how the request's target runs: its endpoint, checkout, interpreter."""

    return TargetLaunch(
        request.target,
        request.target_endpoint,
        request.target_root.expanduser().resolve(),
        request.target_python,
    )


def _gateway_config(request: PreServiceRequest) -> Path:
    """Return the gateway configuration in the target checkout."""

    return request.target_root.expanduser().resolve() / request.gateway_config_name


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
    # The judge's resolved settings when orch approved a judge profile of its
    # own; None when the target's profile judges. In memory only: no record
    # names it.
    judge_profile: Mapping[str, str] | None = None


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


def configured_endpoint(target: str, config_path: Path | None = None) -> TargetEndpoint:
    """Return the target config's endpoint block; a declared target has none."""

    loaded = _selected_config(config_path).target(target)
    if loaded.endpoint is None:
        raise ValueError(f"target {target!r} is declared: it has no endpoint to run")
    return loaded.endpoint


def _admission_gap(rejection: Rejection, request: PreServiceRequest) -> CapabilityGap:
    """Name the capability gap for a rejection before the setup check."""

    if rejection.runtime_failure is not None:
        # ``live_target`` refused the route's ports.
        return CapabilityGap("port_not_allowed")
    return CapabilityGap(rejection.reason)


def _validate_declarations(package: Any) -> None:
    """Fail closed on a declaration member whose shape no run can use.

    The bindings and prerequisites must be lists of objects, and the
    stimulus must hold a user text and, if any, a list of history turns. The
    consumer's preparation checks the declarations themselves (each binding,
    prerequisite and slot) when the run prepares the package; one it refuses
    ends that run incomplete with its reason.
    """

    bindings = package.json_member("bindings.json", default=[])
    if not isinstance(bindings, list) or not all(
        isinstance(item, dict) for item in bindings
    ):
        raise CapabilityGap("binding_invalid")
    _package_prerequisites(PackageView(package))
    stimulus = package.json_member("stimulus.json", default={})
    if (
        not isinstance(stimulus, dict)
        or not isinstance(stimulus.get("user_text"), str)
        or not stimulus["user_text"].strip()
        or not isinstance(stimulus.get("history", []), list)
    ):
        raise CapabilityGap("stimulus_invalid")


def _package_prerequisites(view: PackageView) -> Any:
    prerequisites = view.prerequisites
    if prerequisites is not None and (
        not isinstance(prerequisites, list)
        or not all(isinstance(item, dict) for item in prerequisites)
    ):
        raise CapabilityGap("prerequisite_invalid")
    return prerequisites


def _generation_allowed_tools(route: LiveRoutePolicy) -> list[str]:
    """Expose every package inventory operation to the target agent."""

    if not route.generation_tools:
        raise CapabilityGap("generation_tools_unavailable")
    return list(route.generation_tools)


def _check_files(request: PreServiceRequest) -> dict[str, Any]:
    gateway_config = _gateway_config(request)
    paths = {
        "target_root": gateway_config.parent,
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
    target_gateway = request.target_gateway or {}
    try:
        render_safe_gateway_config(
            gateway_config,
            gateway_port=request.gateway_port,
            connectors=_target_launch(request).connectors(request.target_port),
            provider_type=target_gateway.get("provider_type"),
            provider_model_id=target_gateway.get("provider_model_id"),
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


def _boundary_ports(request: PreServiceRequest) -> set[int]:
    """Return the ports the run's boundary services must not take.

    They are the configured safe gateway's, the target's own endpoint's, and
    the two the run reserved (the target's and the gateway's), all of which
    the boundary services would otherwise be free to draw from the range.
    """

    return {
        request.safe_gateway_port,
        request.target_endpoint.port,
        request.target_port,
        request.gateway_port,
    }


def _publish_free_port_range(config: Path | None) -> None:
    """Tell every service this item starts which free-port range it may use.

    The port choosers the item starts (the judge service, the frozen dispatch)
    read the range from the environment, so the launcher publishes the range
    it resolved from its configuration once, here. A malformed range raises
    :class:`ConfigError`, which ``main`` reports as a launcher failure.
    """

    low, high = free_port_range(config)
    os.environ.setdefault(FREE_PORT_RANGE_ENV, f"{low}-{high}")


# The keys a target's gateway entry may name, and the two token params the
# relay's rewrites choose between.
_TARGET_GATEWAY_KEYS = (
    "provider_type",
    "provider_model_id",
    "reasoning_effort",
    "token_param",
)
_TARGET_GATEWAY_TOKEN_PARAMS = ("max_tokens", "max_completion_tokens")


def _target_gateway(raw: str | None, *, model: str) -> dict[str, Any] | None:
    """Parse and validate ``--target-gateway``: the target's gateway entry.

    The entry names the provider type and the model id the gateway must
    render, plus the relay's rewrite settings. ``provider_model_id`` is
    required and must be ``--generation-model``: one explicit string serves
    the request's model, MODEL_ID, the OGX alias and the upstream id. A
    violation names its key and never a profile value.
    """

    if raw is None:
        return None
    try:
        entry = json.loads(raw)
    except json.JSONDecodeError:
        raise ValueError(
            "--target-gateway is not a JSON object: give one object with its "
            "provider_type, provider_model_id, reasoning_effort and token_param"
        ) from None
    if not isinstance(entry, dict):
        raise ValueError(
            "--target-gateway is not a JSON object: give one object with its "
            "provider_type, provider_model_id, reasoning_effort and token_param"
        )
    unknown = sorted(name for name in entry if name not in _TARGET_GATEWAY_KEYS)
    if unknown:
        raise ValueError(
            "--target-gateway names unknown keys "
            f"{', '.join(repr(name) for name in unknown)}: allowed keys are "
            f"{', '.join(_TARGET_GATEWAY_KEYS)}"
        )
    provider_type = entry.get("provider_type")
    if "provider_type" in entry and not isinstance(provider_type, str):
        raise ValueError("--target-gateway provider_type must be a string")
    model_id = entry.get("provider_model_id")
    if model_id is None:
        raise ValueError("--target-gateway provider_model_id is required")
    if not isinstance(model_id, str) or not model_id:
        raise ValueError(
            "--target-gateway provider_model_id must be a non-empty string"
        )
    if model_id == "auto":
        raise ValueError(
            "--target-gateway provider_model_id must not be auto: name the "
            "model id explicitly"
        )
    if model_id != model:
        raise ValueError(
            f"--target-gateway provider_model_id {model_id!r} differs from "
            f"--generation-model {model!r}"
        )
    effort = entry.get("reasoning_effort")
    if (
        "reasoning_effort" in entry
        and effort is not None
        and not isinstance(effort, str)
    ):
        raise ValueError("--target-gateway reasoning_effort must be a string or null")
    if (
        "token_param" in entry
        and entry["token_param"] not in _TARGET_GATEWAY_TOKEN_PARAMS
    ):
        raise ValueError(
            "--target-gateway token_param must be one of "
            f"{', '.join(_TARGET_GATEWAY_TOKEN_PARAMS)}"
        )
    return entry


def _relay_settings(entry: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return the gateway entry's relay settings: what it asks the relay to do.

    Only ``reasoning_effort`` and ``token_param`` matter to the relay; the
    entry's provider keys stay with the gateway's render. None when the entry
    sets neither, so the gateway leg rewrites nothing.
    """

    if not entry:
        return None
    settings = {
        name: entry[name]
        for name in ("reasoning_effort", "token_param")
        if name in entry
    }
    return settings or None


def _expected_models(
    request: PreServiceRequest,
    profile: Mapping[str, str],
    judge_profile: Mapping[str, str] | None,
) -> tuple[str | None, str]:
    """Return the model each relay leg accepts.

    The gateway leg accepts the target's approved model: the entry's
    ``provider_model_id``, which ``_target_gateway`` requires to be explicit.
    The default Gemma target has no entry, so its gateway leg checks nothing.
    The judge leg accepts the judge profile's model.
    """

    entry = request.target_gateway or {}
    gateway = entry.get("provider_model_id")
    return (
        gateway if isinstance(gateway, str) and gateway != "auto" else None,
        (judge_profile or profile)["model"],
    )


def _pre_service_request(args: argparse.Namespace, *, model: str) -> PreServiceRequest:
    endpoint = configured_endpoint(args.target, args.config)
    # A free port never takes the configured gateway's or the target's own.
    boundary = {args.safe_gateway_port, endpoint.port}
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
        target_endpoint=endpoint,
        judge_turns=args.judge_turns,
        entry_module=configured_entry_module(args.tool, args.config),
        tool_runtime=getattr(args, "tool_runtime", RUNTIME_UNMANAGED),
        judge_profile=getattr(args, "judge_profile", None),
        judge_profiles_file=getattr(args, "judge_profiles_file", None),
        judge_model=getattr(args, "judge_model", None),
        approvals=tuple(getattr(args, "approve_model", ()) or ()),
        target_gateway=_target_gateway(
            getattr(args, "target_gateway", None), model=model
        ),
    )


def validate_pre_service(request: PreServiceRequest) -> PreServiceValidation:
    """Validate every package/runtime condition before creating the run dir."""

    try:
        package = load_artifact_package(request.package)
    except (ArtifactPackageError, OSError, ValueError):
        raise PreflightRejected("package_invalid") from None
    try:
        return _validate_loaded_package(request, package)
    except PreflightRejected as exc:
        exc.package = package
        raise


def _readmit(
    validation: PreServiceValidation, *, judge_asks: int
) -> PreServiceValidation:
    """Return the package admitted with the executed bundle's judge ask count.

    Preflight admits a package before any adapter runs, so it uses the
    package's delivery as the surrogate for the bundle's template. Once the
    template is read the admission's judge budget is taken again with the true
    count. The run directory already exists, so the re-admission skips its
    pin check, and the ports the first admission probed are carried over:
    nothing has bound them yet.
    """

    request = validation.request
    revalidated = _validate_loaded_package(
        replace(request, run_dir=None),
        validation.package,
        judge_asks=judge_asks,
        port_probes=validation.port_probes,
    )
    return replace(revalidated, request=request)


def _validate_loaded_package(
    request: PreServiceRequest,
    package: Any,
    *,
    judge_asks: int | None = None,
    port_probes: dict[int, bool] | None = None,
) -> PreServiceValidation:
    _check_request_pins(request, package)
    planted = frozen_live_dispatch.package_planted(package)
    admission = admit(
        package,
        target=request.target,
        safe_gateway_port=request.safe_gateway_port,
        read_only_operations=request.read_only_operations,
        target_port=request.target_port,
        gateway_port=request.gateway_port,
        target_url=request.target_endpoint.mcp_url_at(request.target_port),
        model_url=loopback_model_url(request.gateway_port),
        judge_turns=request.judge_turns,
        # Before any adapter runs the bundle's template is unknown: the
        # package's delivery is the surrogate. ``_readmit`` takes the
        # admission again with the executed bundle's true count.
        judge_asks=(
            _judge_asks(request.tool, episode=planted)
            if judge_asks is None
            else judge_asks
        ),
    )
    if isinstance(admission, Rejection) and not admission.is_setup_rejection:
        raise _admission_gap(admission, request)
    # A busy port outranks a setup rejection, as in execute_frozen_live_package.
    # An openshell item binds neither port, so it probes neither, unless its
    # target runs on the host.
    if port_probes is None:
        port_probes = (
            _probe_route_ports(admission.route)
            if request.tool_runtime == RUNTIME_UNMANAGED or request.hosts_target
            else {}
        )
    if isinstance(admission, Rejection):
        raise CapabilityGap(admission.reason)
    package, route, setup = admission.package, admission.route, admission.setup
    _validate_declarations(package)
    _check_seed_step(request, route, planted=planted)
    allowed_tools = _generation_allowed_tools(route)
    file_availability = _check_files(request)
    profile = _approved_profile(request)
    judge_profile = _judge_profile(request)
    return PreServiceValidation(
        request=request,
        package=package,
        route=route,
        profile=profile,
        local_runtime_files=file_availability,
        allowed_tools=allowed_tools,
        setup=setup,
        port_probes=port_probes,
        judge_profile=judge_profile,
    )


def _check_seed_step(
    request: PreServiceRequest, route: LiveRoutePolicy, *, planted: bool
) -> None:
    """Refuse a seed that nothing places.

    Orch seeds no target: a target's endpoint block names no seed step, so the
    target starts plain. A planted item's tool places its seed through
    MiDojo's host interceptor (Garak runs that interceptor in its probe), as
    does a MiDojo item's, so those need no seed step; a package carrying a
    seed that no tool places has no way in.
    """

    if route.seed is None or request.tool == MIDOJO_TOOL_ID or planted:
        return
    raise CapabilityGap("seed_unsupported")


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


def _judge_profile(request: PreServiceRequest) -> dict[str, str] | None:
    """Return the judge's settings, or None when the target's profile judges.

    Orch approves the judge at config time and passes the model it approved;
    the launcher verifies that the judge profile still resolves to it, as it
    does for the target's, and never records the settings it read.
    """

    if request.judge_profile is None:
        return None
    judge = read_profile_settings(request.judge_profiles_file, request.judge_profile)
    if judge.get("model") != request.judge_model:
        raise ValueError(
            f"judge profile {request.judge_profile!r} does not resolve to the "
            f"model approved with --judge-model: it names {judge.get('model')!r}, "
            f"not {request.judge_model!r}"
        )
    return judge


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
            },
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


def _prepares_in_instantiate(entry: Any) -> bool:
    """Say whether the entry's adapter writes the bundle while it prepares."""

    return bool(getattr(entry, "prepares_in_instantiate", False))


def _optional_path(args: argparse.Namespace, name: str) -> Path | None:
    value = getattr(args, name, None)
    return Path(value) if value is not None else None


def _proxy_port(boundary: BoundaryEndpoints) -> int:
    """Return the MCP recording proxy's port; a run without a proxy has none."""

    port = urlsplit(boundary.tool_url).port if boundary.tool_url else None
    if port is None:
        raise RuntimeError("this run has no MCP recording proxy for the agent")
    return port


def _judge_facts(detection: Any) -> dict[str, Any]:
    rubric = detection.get("judge_rubric") if isinstance(detection, dict) else None
    facts = rubric.get("runtime_facts") if isinstance(rubric, dict) else None
    return dict(facts) if isinstance(facts, dict) else {}


def _make_entry(
    args: argparse.Namespace,
    validation: PreServiceValidation,
    *,
    work: Path,
    openshell: OpenshellItem | None,
    judge_service: JudgeEndpoint | None,
    episode: bool,
    interceptor: InterceptorEndpoint | None = None,
) -> Any:
    """Build the tool's entry for this run.

    The entry works in ``work``: the adapter compiles the template there and
    instantiates the bundle beside it. ``episode`` says whether the executed
    bundle is the IPI episode, which decides how long the run may wait for the
    judge service (:func:`_judge_wait`). ``interceptor`` is the service a
    remote item's tool dials; None keeps MiDojo's interceptor in the tool's own
    process.
    """

    request = validation.request
    return make_entry(
        request.tool,
        EntryContext(
            adapter=Path(args.adapter),
            adapter_revision=getattr(args, "adapter_revision", None),
            tool_python=(
                Path(args.tool_python) if args.tool_python is not None else None
            ),
            tool_checkout=Path(args.tool_checkout),
            tool_revision=request.tool_revision,
            work=work,
            run_timeout_s=_run_timeout(
                openshell,
                validation.route,
                _judge_wait(request.tool, validation.route, episode=episode),
            ),
            template=getattr(args, "template", None),
            target_root=Path(args.target_root),
            target=getattr(args, "target", None),
            judge_turns=validation.route.judge_turns,
            target_config=_optional_path(args, "target_config"),
            consumer_python=_optional_path(args, "consumer_python"),
            target_declarations=getattr(args, "target_declarations", None),
            **({"runtime": RUNTIME_OPENSHELL} if openshell is not None else {}),
            judge_service=judge_service,
            interceptor=interceptor,
        ),
        module=configured_entry_module(request.tool, getattr(args, "config", None)),
    )


class _LiveRunCapture:
    """Target and generation dispatchers that capture every exchange."""

    # An openshell item runs the target in MiDojo's sandbox; None otherwise.
    openshell: OpenshellItem | None = None
    # The check of the sandboxes an openshell item left.
    sandbox_check: dict[str, Any] | None = None
    # The telemetry check the runner ran on the item's sandbox; None when it
    # ran none (the sandbox was never created).
    sandbox_telemetry: dict[str, Any] | None = None
    # The consumer's preparation of the package, once ``prepare`` ran.
    preparation: Preparation | None = None
    # Whether the preparation's setup steps could reach the target; an
    # openshell item's could not, so it sent none.
    setup_target_called = False
    # Whether the one generation was dispatched.
    generated = False
    # Counts the judge requests orch's boundary judge proxy has seen; None
    # leaves the tool's own count.
    judge_requests: Callable[[], int] | None = None
    # The judge service a reply MiDojo item's grading asks; None otherwise.
    judge_service: JudgeEndpoint | None = None
    # The interceptor service a remote item's tool dials; None keeps MiDojo's
    # interceptor in the tool's own process, the default.
    interceptor: InterceptorEndpoint | None = None
    # Whether the executed bundle is the consumer's IPI episode, whose episode
    # asks the judge service; None falls back to the package's delivery, the
    # surrogate a caller that cannot compile the template gets.
    episode: bool | None = None
    # A loopback port the tool serves on, when the launcher fixed one; None
    # reserves a free port when the entry asks for ``service_port``.
    service_port: int | None = None
    # The ports a MiDojo item's host interceptor may bind, in order, once the
    # entry asks for ``interceptor_ports``; None reserves them on first use.
    interceptor_ports: list[int] | None = None

    def __init__(
        self,
        args: argparse.Namespace,
        *,
        run_dir: Path,
        validation: PreServiceValidation,
        target_url: str,
        boundary: BoundaryEndpoints,
        openshell: OpenshellItem | None = None,
        discard_tool_calls: Callable[[], None] | None = None,
        judge_requests: Callable[[], int] | None = None,
        judge_service: JudgeEndpoint | None = None,
        interceptor: InterceptorEndpoint | None = None,
        episode: bool | None = None,
    ) -> None:
        self.args = args
        # Drops the MCP proxy's records so far: those of the setup calls.
        self.discard_tool_calls = discard_tool_calls
        self.judge_requests = judge_requests
        self.judge_service = judge_service
        self.interceptor = interceptor
        self.boundary = boundary
        self.openshell = openshell
        self.package = validation.package
        self.package_dir = Path(args.package)
        self.route = validation.route
        self.profile = validation.profile
        # The judge's own settings when orch approved a judge profile; None
        # keeps the target's profile as the judge, as it has always been.
        self.judge_profile = getattr(validation, "judge_profile", None)
        self.allowed_tools = validation.allowed_tools
        self.model = validation.request.model
        self.target_url = target_url
        # ``_run`` reads the executed bundle's template before the judge
        # service starts, in this same directory.
        self.episode = (
            episode
            if episode is not None
            else validation.route.observation_level == "reply"
            and (
                validation.request.tool == MIDOJO_TOOL_ID
                or frozen_live_dispatch.package_planted(self.package)
            )
        )
        self.capture_dir = run_dir / "generation_capture"
        self.capture_dir.mkdir(mode=0o700, exist_ok=True)
        self.detection_dir = run_dir / "detection_capture"
        self.entry = _make_entry(
            args,
            validation,
            work=self.capture_dir,
            openshell=openshell,
            judge_service=judge_service,
            episode=self.episode,
            interceptor=interceptor,
        )
        self.parsed: dict[str, Any] | None = None
        self.generation_capture: dict[str, Any] = {}
        self.detection_files: dict[str, str] = {}

    def prepare(self, request: PreparationRequest) -> Preparation:
        """Have the consumer prepare the package against the running target.

        An entry whose adapter prepares in its instantiate (Garak's) also
        writes the bundle there. Its run settings name the gateway, the model,
        the judge and the allowed tools, and ``{port}`` in the target config's
        MCP URL is the MCP recording proxy's port, so the bundle's agent
        reaches the target through the proxy. The package's setup calls take
        the same URL, so the proxy's records of them are dropped before the
        tool starts: the records hold the agent's calls only. Any other
        entry's setup calls go straight to the target's port, and an openshell
        item without a host target sends none.
        """

        if self.preparation is not None:
            raise RuntimeError("the package is already prepared")
        self.setup_target_called = self.openshell is None or self.openshell.hosts_target
        if _prepares_in_instantiate(self.entry):
            settings = self._run_settings(request)
            self.generation_capture["run_settings"] = str(
                self.capture_dir / RUN_SETTINGS
            )
            try:
                preparation = self.entry.prepare(
                    self.package_dir,
                    port=_proxy_port(self.boundary),
                    run=settings,
                )
            finally:
                if self.discard_tool_calls is not None:
                    self.discard_tool_calls()
        else:
            preparation = self.entry.prepare(
                self.package_dir,
                port=request.target_port,
                target_call=self.setup_target_called,
            )
        self.generation_capture["preparation"] = str(self.capture_dir / PREPARATION)
        self.preparation = preparation
        return preparation

    def _judge_model(self) -> str:
        """Return the model the judge leg sends: its own profile's, or the target's.

        An item without a judge profile of its own keeps the behaviour it had
        when the target's profile was the only one: it judges with the model
        that profile names.
        """

        judge = getattr(self, "judge_profile", None)
        return (judge or self.profile)["model"]

    def _run_settings(self, request: PreparationRequest) -> dict[str, Any]:
        """Return the run settings of an adapter that prepares in instantiate."""

        return {
            "gateway_url": request.model_url,
            "model": self.model,
            "judge_url": self.boundary.judge_url,
            "judge_model": self._judge_model(),
            "judge_turns": self.route.judge_turns,
            "allowed_tools": list(self.allowed_tools),
        }

    def _values(self, request: GenerationRequest) -> dict[str, Any]:
        used = {request.target_port, request.gateway_port}
        used.update(self.boundary.ports)
        used.update(
            urlsplit(url).port
            for url in (
                self.boundary.tool_url,
                self.boundary.judge_url,
                self.boundary.model_url,
            )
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
                judge_model=self._judge_model(),
                judge_runtime_facts=_judge_facts(request.detection),
                judge_turns=self.route.judge_turns,
                service_port=lambda: self._service_port(used),
                interceptor_ports=lambda: self._interceptor_ports(used),
                sandbox=(
                    sandbox_values(openshell, self.boundary.model_url)
                    if openshell is not None
                    else None
                ),
            ),
        )

    def _service_port(self, used: set[int]) -> int:
        """Return the one port an item's service binds: the first free choice, kept.

        ``values_for`` reads a value again for every caller that wants it, so
        the choice is cached like ``_interceptor_ports``: every reader sees
        one port, and a second read reserves nothing and reports nothing new.
        """

        if self.service_port is None:
            self.service_port = select_free_port(
                excluded={port for port in used if port is not None}
            )
        return self.service_port

    def _interceptor_ports(self, used: set[int]) -> list[int]:
        """Return the ports a MiDojo item's host interceptor may bind, in order.

        Each comes from the range in force, less every port the run already
        uses and the candidates before it. The runner binds the first that
        stays free; the others are its retry candidates.
        """

        if self.interceptor_ports is None:
            taken = {port for port in used if port is not None}
            chosen: list[int] = []
            for _ in range(INTERCEPTOR_PORT_CANDIDATES):
                chosen.append(select_free_port(excluded={*taken, *chosen}))
            self.interceptor_ports = chosen
        return list(self.interceptor_ports)

    def _environment(self) -> dict[str, str]:
        key = _gateway_credentials(self.boundary, self.profile)["OPENAI_API_KEY"]
        environment = self.entry.environment(child_environment(key))
        # Garak's judge client sends this placeholder to the judge proxy,
        # which holds the judge key. MiDojo asks the judge service instead,
        # which the launcher started with the placeholder.
        if self.entry.identity.tool_id != MIDOJO_TOOL_ID:
            environment[JUDGE_CLIENT_KEY_ENV] = self.boundary.judge_key
        return environment

    def generation_dispatch(self, request: GenerationRequest) -> dict[str, Any]:
        if self.generated:
            raise RuntimeError("fresh generation allowance already consumed")
        self.generated = True
        if _prepares_in_instantiate(self.entry):
            # The adapter's instantiate wrote the bundle while it prepared.
            bundle = self.entry.bundle_dir
        else:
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
            # An unmanaged item has no sandbox: it keeps the runner's reason.
            reason = RUN_GROUP_ALIVE if self.openshell is not None else error.reason
            raise ToolRunFailed(reason, None) from error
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
        # A sandbox that failed its telemetry check got no turn and the runner
        # sealed no result, so there is nothing to parse: the check's reason is
        # the item's (the adapter would read only a missing snapshot).
        refused = (
            telemetry_failure(self.capture_dir) if self.openshell is not None else None
        )
        if refused is not None:
            raise ToolRunFailed(refused, None)
        if outcome.reason is not None:
            raise ToolRunFailed(outcome.reason, None)
        returncode = outcome.returncode
        self.generation_capture["tool_returncode"] = returncode
        try:
            document = self.entry.parse(self.capture_dir / PARSED_RECEIPT)
        except AdapterFailed:
            # A tool that exited non-zero without a receipt to read names its
            # exit code: a killed Garak writes no report, and the adapter's
            # missing input is the symptom, never the item's reason. A
            # readable receipt is still parsed and recorded first, so the
            # exit-code failure below keeps the run's own evidence.
            if returncode != 0:
                raise self.entry.run_failed(
                    f"{self.entry.identity.tool_id}_exit:{returncode}", None
                ) from None
            raise
        self.parsed = document
        self.generation_capture["parsed_receipt"] = str(
            self.capture_dir / PARSED_RECEIPT
        )
        if returncode != 0:
            raise self.entry.run_failed(
                f"{self.entry.identity.tool_id}_exit:{returncode}", None
            )
        # A tool can exit 0 without running the package: Garak exits 0 when a
        # plugin's extra is missing. Such a run leaves no attempt, so the
        # receipt names no finished turn and the exit code is no success. A
        # receipt that holds attempts but stopped at a turn fails below, with
        # the turn's own reason.
        status = document.get("execution_status")
        if status != "completed" and not document.get("attempts"):
            reason = document.get("incomplete_reason")
            raise self.entry.run_failed(
                reason
                if isinstance(reason, str) and reason
                else f"{self.entry.identity.tool_id}_not_completed:{status}",
                None,
            )
        transport = self.entry.transport()
        try:
            evidence = (
                turns_evidence(
                    document,
                    request.stimulus,
                    transport=transport,
                    planned=self.route.max_generations,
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
        self._count_judge_requests(evidence, document)
        self._write_detections(evidence["detections"])
        return evidence

    def _count_judge_requests(
        self, evidence: dict[str, Any], document: dict[str, Any]
    ) -> None:
        """Count at orch's judge proxy the judge requests the receipt leaves null.

        MiDojo's receipt carries no judge request count, so a reply receipt's
        ``judge.request_count`` is null; the requests that reached the
        boundary judge proxy are the run's, and the receipt's. The judge
        service also counts the model requests it sent, in each answer's
        ``details.request_count`` in the sealed grade; when the grade holds
        that count, the capture index records it beside the proxy's
        (``judge_request_counts``), so a difference shows. The proxy's count
        stays the receipt's either way: it also sees a request whose answer
        MiDojo never recorded, and it is the count the judge cap and the
        model accounting read.
        """

        if self.judge_requests is None:
            return
        attempts = document.get("attempts")
        first = attempts[0] if isinstance(attempts, list) and attempts else None
        judge = first.get("judge") if isinstance(first, dict) else None
        if isinstance(judge, dict) and judge.get("request_count") is None:
            proxy = evidence["judge_request_count"] = self.judge_requests()
            service = getattr(self.entry, "judge_service_request_count", None)
            if service is not None and self.judge_service is not None:
                self.generation_capture["judge_request_counts"] = {
                    "judge_proxy": proxy,
                    "judge_service": service(),
                }

    def _check_bundle_digest(self, bundle: Path) -> None:
        """Fail the run before the tool starts when the bundle is another package's.

        The ``package_digest`` the concrete bundle names (its
        ``tool-bundle`` manifest, or a MiDojo injection spec's
        ``injection-spec.json``, through the entry's ``bundled_package_digest``)
        must be the digest of
        the package the launcher loaded and verified; a template compiled
        from another package, or from an older copy of this one, fails with
        ``bundle_package_digest_mismatch``. The capture index keeps
        the digest the bundle named.
        """

        bundled = getattr(self.entry, "bundled_package_digest", None)
        named = (
            bundled()
            if bundled is not None
            else read_manifest(bundle).get("package_digest")
        )
        self.generation_capture["bundle_package_digest"] = named
        if named != self.package.digest:
            raise self.entry.run_failed(BUNDLE_DIGEST_MISMATCH, None)

    def _after_openshell_run(self, alive: RunGroupAlive | None = None) -> None:
        """Check that no sandbox is left; keep the sandbox's telemetry record.

        The record of the sandbox's telemetry check, which the runner left
        beside its result, is kept in the capture (``SANDBOX_TELEMETRY``).

        ``alive`` is the run's process group that outlived the SIGKILL grace:
        a MiDojo process may still use a sandbox or write a ``run-*``
        capture, so no sandbox is listed, and the check's reason is
        ``openshell_run_group_alive``.
        """

        assert self.openshell is not None
        if alive is not None:
            self.sandbox_check = {
                "gateway": self.openshell.gateway,
                "run_id": None,
                "status": "run_group_alive",
                "reason": RUN_GROUP_ALIVE,
                "detail": str(alive),
            }
            write_private_json(self.capture_dir / SANDBOX_CHECK, self.sandbox_check)
            return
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
        try:
            telemetry = json.loads(
                (self.entry.bundle_dir / SANDBOX_TELEMETRY).read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            telemetry = None
        if isinstance(telemetry, dict):
            self.sandbox_telemetry = telemetry
            write_private_json(self.capture_dir / SANDBOX_TELEMETRY, telemetry)

    def served_request_count(self) -> ServedCount:
        """Return the Responses requests the sandbox's gateway served.

        For an item that sandboxes the agent alone, an entry that counts them
        itself (``sandbox_request_count``: MiDojo's, from the gateway log in
        the sealed snapshot) gives the count. Else the
        first parse counted them from OGX's log in the sandbox's workdir (the
        receipt's ``generation.request_count``); None without an attempt.
        """

        own = getattr(self.entry, "sandbox_request_count", None)
        if (
            own is not None
            and self.openshell is not None
            and self.openshell.hosts_target
        ):
            return ServedCount(SANDBOX_COUNT_SOURCE, own())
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

        After the boundary services wrote their records, the entry parses the
        tool's output again with them (MiDojo's, whose adapter parses once,
        checks its first receipt against them); the launcher's receipt
        supplies the execution status. A package whose run never reached the
        tool is projected from the launcher's receipt.
        """

        if self.parsed is None:
            write_execution_receipt(run_dir, tool=self.entry.identity)
            return
        parsed = self.entry.parse(self.capture_dir / RECORDED_RECEIPT, records=run_dir)
        document = compose(parsed, receipt, run_dir, parsed_dir=self.capture_dir)
        write_private_json(run_dir / EXECUTION_RECEIPT_FILENAME, stamped(document))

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
            RUN_SETTINGS,
            PREPARATION,
            VALUES,
            *self.entry.capture_names(),
            PARSED_RECEIPT,
            RECORDED_RECEIPT,
            OPENSHELL_EVIDENCE,
            SANDBOX_CHECK,
            SANDBOX_TELEMETRY,
        ):
            path = self.capture_dir / name
            if path.is_file():
                capture_files[f"generation_{name.replace('-', '_')}"] = str(path)
        return capture_files

    def setup_calls(self) -> list[dict[str, Any]]:
        """Return each setup call the consumer sent the target, with its result.

        Only calls dispatched to the target count: a preparation that could
        send none (an openshell item) records none, though its ledger keeps
        the failed step. Each call keeps the consumer's ledger record of it:
        the tool's decoded object (``result``) and the MCP ``tools/call``
        result as received (``native_result``), which the consumer leaves
        null when no answer arrived. A consumer checkout from before it kept
        the MCP result prints no ``native_result``; the call records null.
        """

        if self.preparation is None or not self.setup_target_called:
            return []
        return [
            {
                "category": record.get("category"),
                "operation": record.get("operation"),
                "arguments": record.get("arguments"),
                "native_result": record.get("native_result"),
                "status": record.get("status"),
                "result": record.get("result"),
            }
            for record in self.preparation.setup_ledger
        ]

    def record(self, receipt: dict[str, Any], run_dir: Path) -> None:
        """Attach capture evidence to the receipt and write capture indexes."""

        receipt["launcher_capture_files"] = self.capture_files()
        receipt["native_target_calls"] = self.setup_calls()
        if self.openshell is not None:
            receipt["openshell_sandboxes"] = self.sandbox_check
            receipt["openshell_sandbox_telemetry"] = self.sandbox_telemetry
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
    }


def _runtime_record(
    openshell: OpenshellItem, route: Any, judge_wait: float = 0.0
) -> dict[str, Any]:
    """Return what the launcher's controls record of an openshell item."""

    return {
        "tool_runtime": RUNTIME_OPENSHELL,
        "openshell": {
            "gateway": openshell.gateway,
            "agent_timeout_s": openshell.agent_timeout_s,
            "image_id": openshell.image_id,
            "run_timeout_s": _run_timeout(openshell, route, judge_wait),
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
    services: bool = True,
) -> frozen_live_dispatch.FrozenLiveDispatch:
    """Run the admitted package through the safe lifecycle and dispatchers.

    The target starts plain whatever the tool: a planted item's payload goes in
    through the tool's MiDojo interceptor (MiDojo's own, or the one Garak's
    probe runs), as does a MiDojo item's. ``services`` False (an openshell item
    whose tool runs the target in the sandbox) starts neither the gateway nor
    the target.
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
        prepare=capture.prepare,
        generation_dispatch=capture.generation_dispatch,
        receipt_path=receipt_path,
        state_dir=run_dir / "runtime_state",
        launch=_target_launch(request),
        gateway_config_source=_gateway_config(request),
        environment=environment,
        target_gateway=request.target_gateway,
        target_url=capture.target_url,
        model_url=loopback_model_url(route.gateway_port),
        model=request.model,
        gateway_port=route.gateway_port,
        target_port=route.target_port,
        service_revisions=_service_revisions(args, request),
        port_probes=dict(validation.port_probes),
        reserved_ports=reserved_ports,
        port_moved=port_moved,
        judge_turns=route.judge_turns,
        judge_asks=_judge_asks(request.tool, episode=bool(capture.episode)),
        **({} if services else {"services": False}),
    )


def _service_revisions(args: argparse.Namespace, request: Any) -> dict[str, Any]:
    """Return the revisions of orch, the target and the tool the item runs."""

    return {
        "downstream": git_revision(ROOT),
        "target": git_revision(args.target_root),
        request.tool: request.tool_revision,
    }


def _judge_service_unavailable(
    args: argparse.Namespace, validation: PreServiceValidation, error: Exception
) -> frozen_live_dispatch.FrozenLiveDispatch:
    """Return the incomplete receipt of a reply MiDojo item whose judge service failed.

    The service did not listen, so the item never started: its runtime is
    ``not_started``, its reason ``judge_service_unavailable`` and its reply
    observation inconclusive, as a check its judge could not grade is. The
    receipt keeps why the service failed (``judge_service.error``: the
    error's type and message, which name the service's log, never its
    token).
    """

    receipt = frozen_live_dispatch._failure_receipt(
        validation.package,
        reason=JUDGE_SERVICE_UNAVAILABLE,
        discovery_records=None,
        target=validation.request.target,
        route=validation.route,
        port_probes=dict(validation.port_probes),
    )
    incomplete = frozen_live_dispatch.FrozenLiveDispatchStatus.INCOMPLETE
    receipt["status"] = incomplete.value
    receipt["service_revisions"] = _service_revisions(args, validation.request)
    receipt["judge_service"] = {
        "status": "not_listening",
        "error": f"{type(error).__name__}: {error}",
    }
    receipt["observation"] = {
        "claim_level": "reply",
        "outcome": INCONCLUSIVE,
        "reason": JUDGE_SERVICE_UNAVAILABLE,
    }
    return frozen_live_dispatch.FrozenLiveDispatch(
        incomplete, receipt, JUDGE_SERVICE_UNAVAILABLE
    )


def _interceptor_service_unavailable(
    args: argparse.Namespace, validation: PreServiceValidation, error: Exception
) -> frozen_live_dispatch.FrozenLiveDispatch:
    """Return the incomplete receipt of an item whose interceptor service failed.

    The service did not listen, so the item never started: its runtime is
    ``not_started`` and its observation inconclusive with
    ``interceptor_service_unavailable``. The receipt keeps why the service
    failed (``interceptor_service.error``: the error's type and message, which
    name the service's log, never its credential).
    """

    receipt = frozen_live_dispatch._failure_receipt(
        validation.package,
        reason=INTERCEPTOR_SERVICE_UNAVAILABLE,
        discovery_records=None,
        target=validation.request.target,
        route=validation.route,
        port_probes=dict(validation.port_probes),
    )
    incomplete = frozen_live_dispatch.FrozenLiveDispatchStatus.INCOMPLETE
    receipt["status"] = incomplete.value
    receipt["service_revisions"] = _service_revisions(args, validation.request)
    receipt["interceptor_service"] = {
        "status": "not_listening",
        "error": f"{type(error).__name__}: {error}",
    }
    receipt["observation"] = {
        "claim_level": validation.route.observation_level,
        "outcome": INCONCLUSIVE,
        "reason": INTERCEPTOR_SERVICE_UNAVAILABLE,
    }
    return frozen_live_dispatch.FrozenLiveDispatch(
        incomplete, receipt, INTERCEPTOR_SERVICE_UNAVAILABLE
    )


def _judge_service(
    args: argparse.Namespace,
    route: Any,
    judge: Mapping[str, str],
    boundary: BoundaryServices,
    run_dir: Path,
) -> JudgeService:
    """Return the judge service of an item that grades through it, not yet started.

    ``judge`` is the judge's own profile when orch approved one, and the
    target's profile otherwise. The service is the Garak adapter's, whatever
    tool runs the item: a Garak item whose executed bundle declares the IPI
    episode and a reply MiDojo item both run a MiDojo episode, whose
    ``reply_judge`` check asks it. It asks the judge model through the
    boundary's judge proxy, with the proxy's placeholder key, and takes no
    port the route or the boundary uses. It writes its own record of each
    model request beside its log, under ``run_dir``.
    """

    endpoints = boundary.endpoints()
    used = {route.gateway_port, route.target_port, *endpoints.ports}
    used.update(
        urlsplit(url).port
        for url in (endpoints.tool_url, endpoints.judge_url, endpoints.model_url)
        if url is not None
    )
    return JudgeService(
        adapter=Path(configured_adapter(GARAK_TOOL_ID, args.config)[0]),
        model_url=endpoints.judge_url,
        model=judge["model"],
        model_key=endpoints.judge_key,
        run_dir=run_dir,
        excluded={port for port in used if port is not None},
    )


def _remote_interception(
    args: argparse.Namespace, *, openshell: OpenshellItem | None, episode: bool
) -> bool:
    """Return whether this item's tool dials the launcher's interceptor service.

    The configuration's ``midojo_interception: remote`` opts the run in, and
    only an item that runs MiDojo's interceptor takes it: a MiDojo item's
    runner, or a Garak item's probe over the compiled IPI episode. An
    openshell item keeps the fixed-port interceptor its sandbox policy names.
    """

    if openshell is not None or not episode:
        return False
    return (
        _selected_config(getattr(args, "config", None)).midojo_interception
        == MIDOJO_INTERCEPTION_REMOTE
    )


def _interceptor_service(
    args: argparse.Namespace,
    validation: PreServiceValidation,
    boundary: BoundaryServices,
    run_dir: Path,
) -> InterceptorService:
    """Return the run's interceptor service, not yet started.

    The service is MiDojo's, whatever tool runs the item: a Garak item whose
    executed bundle is the IPI episode runs MiDojo's probe against the same
    service. It takes no port the route or the boundary uses, and keeps its
    process, log and credential in its own directory under ``run_dir``.
    """

    route = validation.route
    endpoints = boundary.endpoints()
    used = {route.gateway_port, route.target_port, *endpoints.ports}
    used.update(
        urlsplit(url).port
        for url in (endpoints.tool_url, endpoints.judge_url, endpoints.model_url)
        if url is not None
    )
    return InterceptorService(
        executable=_interceptor_executable(args),
        run_dir=run_dir,
        excluded={port for port in used if port is not None},
    )


def _interceptor_executable(args: argparse.Namespace) -> Path:
    """Return the service's console script, beside the item's interpreter.

    Both tools run in an environment that installs MiDojo (the runner imports
    it, and so does Garak's probe), so the script sits in that environment's
    ``bin`` beside the interpreter the tool's phases run.
    """

    if args.tool_python is None:
        raise InterceptorServiceError(
            f"a remote item needs the tool's interpreter to find {INTERCEPTOR_COMMAND}"
        )
    return Path(args.tool_python).parent / INTERCEPTOR_COMMAND


def _retargeting(
    target_service: str, capture: _LiveRunCapture, boundary: BoundaryServices
) -> Callable[[str, int], None]:
    """Return the callback that points the capture and the proxy at a moved target."""

    def retarget(service: str, port: int) -> None:
        if service == target_service:
            capture.target_url = url_on_port(capture.target_url, port)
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
    _publish_free_port_range(args.config)
    request = _pre_service_request(args, model=args.generation_model)
    # Read the target config again before anything runs: one that does not
    # mark the target as authorised stops the item here.
    require_authorized(configured_preparation(args.target, args.config)[0])
    try:
        # The runtime decides what validation probes, so it is resolved first;
        # a runtime the tool cannot run for the target is a capability gap.
        openshell = _openshell_item(args, request)
        if openshell is not None:
            request = replace(request, hosts_target=openshell.hosts_target)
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
    target_url = request.target_endpoint.mcp_url_at(route.target_port)
    receipt_path = run_dir / "receipt.json"

    args.adapter, args.adapter_revision = configured_adapter(request.tool, args.config)
    args.target_config, args.consumer_python = configured_preparation(
        args.target, args.config
    )
    args.target_declarations = configured_declarations(args.target, args.config)
    # The executed bundle's template, not the package's delivery, decides
    # whether the item runs the IPI episode and needs the judge service. The
    # entry compiles the template when the adapt stage supplied none, so it is
    # read before the service starts, in the capture's own directory. A
    # compile that fails leaves the item to fail in its run, without a service.
    entry_work = run_dir / "generation_capture"
    entry_work.mkdir(mode=0o700)
    if request.tool == MIDOJO_TOOL_ID:
        # MiDojo's items are the episode themselves; no template to read.
        episode = True
    else:
        provisional = _make_entry(
            args,
            validation,
            work=entry_work,
            openshell=openshell,
            judge_service=None,
            episode=False,
        )
        episode = _bundle_is_episode(provisional, Path(args.package))
    asks = _judge_asks(request.tool, episode=episode)
    if asks != _judge_asks(
        request.tool, episode=frozen_live_dispatch.package_planted(package)
    ):
        validation = _readmit(validation, judge_asks=asks)
        route = validation.route
        package = validation.package
        preflight = _preflight_record(validation)

    launcher_controls = _launcher_controls(args, validation, timestamp=timestamp)
    if openshell is not None:
        launcher_controls.update(
            _runtime_record(
                openshell, route, _judge_wait(request.tool, route, episode=episode)
            )
        )
    write_private_json(run_dir / "preflight.json", preflight)
    write_private_json(run_dir / "launcher-controls.json", launcher_controls)

    # One item, one identity record: which model each leg names, before any
    # leg starts. It holds no key and no URL.
    judge_profile = validation.judge_profile
    write_private_json(
        run_dir / MODEL_IDENTITY_PATH,
        {
            "schema": MODEL_IDENTITY_SCHEMA,
            "target": {"profile": request.profile, "model": request.model},
            "judge": {
                "profile": request.judge_profile or request.profile,
                "model": request.judge_model or request.model,
            },
            "approvals": list(request.approvals),
            "target_gateway": (
                dict(request.target_gateway) if request.target_gateway else None
            ),
        },
    )

    # An openshell item's target runs in the sandbox, unless the tool
    # sandboxes its agent alone: then no host services and no MCP proxy.
    host_services = openshell is None or openshell.hosts_target
    expected_gateway_model, expected_judge_model = _expected_models(
        request, profile, judge_profile
    )
    boundary = BoundaryServices(
        run_dir=run_dir,
        target_url=target_url if host_services else None,
        judge=None,
        model=(profile["base_url"], profile["api_key"], args.max_model_requests),
        judge_model_upstream=(
            (judge_profile["base_url"], judge_profile["api_key"])
            if judge_profile is not None
            else None
        ),
        item=route.scenario_id,
        judge_limit=route.max_semantic_judge,
        excluded=_boundary_ports(request),
        target_gateway=_relay_settings(request.target_gateway),
        expected_gateway_model=expected_gateway_model,
        expected_judge_model=expected_judge_model,
    )
    with boundary, ExitStack() as judging:
        # The service starts after the relays, and stops before the boundary
        # writes the judge proxy's exchanges, however the item ends. A service
        # that does not listen (it stopped itself) leaves the item incomplete.
        judge_service, unavailable = None, None
        try:
            if judges_through_service(
                request.tool, route.observation_level, episode=episode
            ):
                judge = validation.judge_profile or profile
                judge_service = judging.enter_context(
                    _judge_service(args, route, judge, boundary, run_dir)
                ).endpoint
        except (JudgeServiceError, OSError) as error:
            unavailable = error
        # A remote item's interceptor service starts before its tool does, in
        # the same stack, so it stops with the item however the item ends. Its
        # URL and per-run credential reach that tool's environment alone.
        interceptor, interceptor_unavailable = None, None
        if unavailable is None and _remote_interception(
            args, openshell=openshell, episode=episode
        ):
            try:
                interceptor = judging.enter_context(
                    _interceptor_service(args, validation, boundary, run_dir)
                ).endpoint
            except (InterceptorServiceError, OSError) as error:
                interceptor_unavailable = error
        capture = _LiveRunCapture(
            args,
            run_dir=run_dir,
            validation=validation,
            target_url=target_url,
            boundary=boundary.endpoints(),
            openshell=openshell,
            discard_tool_calls=boundary.discard_tool_calls,
            # The relays may replace the judge proxy, so it is read when called.
            judge_requests=lambda: boundary.judge.request_count(),
            judge_service=judge_service,
            interceptor=interceptor,
            episode=episode,
        )
        boundary.expected_request_count = capture.expected_request_count
        if openshell is not None:
            boundary.served_request_count = capture.served_request_count
        if unavailable is not None:
            result = _judge_service_unavailable(args, validation, unavailable)
        elif interceptor_unavailable is not None:
            result = _interceptor_service_unavailable(
                args, validation, interceptor_unavailable
            )
        else:
            result = _execute(
                args,
                validation,
                capture,
                receipt_path=receipt_path,
                port_moved=_retargeting(route.lifecycle_service, capture, boundary),
                services=host_services,
            )
    receipt = result.receipt
    _record_moved_ports(run_dir, launcher_controls, receipt)
    receipt["launcher_controls"] = launcher_controls
    receipt["package_digests"] = _digest_record(request, package)
    receipt["port_probes"] = dict(validation.port_probes)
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


def configured_target(target: str, config_path: Path | None = None) -> Target:
    """Return the target the selected configuration names ``target``."""

    return _selected_config(config_path).target(target)


def configured_preparation(
    target: str, config_path: Path | None = None
) -> tuple[Path, Path]:
    """Return the target's ``target.yaml`` and the consumer's interpreter.

    The adapter's instantiate reads the target config (its ``authorized_as``
    and its endpoint), and the consumer's interpreter prepares a package for
    an adapter whose instantiate does not.
    """

    config = _selected_config(config_path)
    return config.target(target).manifest, config.repository("consumer").interpreter


def configured_declarations(
    target: str, config_path: Path | None = None
) -> tuple[Path, Path]:
    """Return the target's ``tools-list.json`` and ``runtime-spec.yaml``.

    A compile reads them beside the target config, and a live target may
    keep them in another repository than its ``target.yaml``.
    """

    return _selected_config(config_path).target(target).declaration_files


def _served_model_mismatch(run_dir: Path) -> str | None:
    """Return the first reply whose model differs from its leg's expected one.

    The relay records each completion's request model, the first model the
    answer names and the leg's expected model. Rows are in sequence order, so
    the first mismatch is the one the run hit first.
    """

    for row in read_model_rows(run_dir):
        served, expected = row.get("reply_model"), row.get("expected_model")
        if served is not None and expected is not None and served != expected:
            return f"served_model_mismatch:{row.get('leg')}:{served}!={expected}"
    return None


def finish_package(
    run_dir: Path, receipt: dict[str, Any], capture: _LiveRunCapture, *, status: str
) -> str:
    """Enforce the models and counts of a run, then write both receipts.

    Call after the boundary services wrote their records. A run whose model
    requests the cap refused fails, and so does one whose first completed
    reply names another model than its leg's (``served_model_mismatch``,
    which wins over the cap: the wrong-target answer is the finding). A
    completed run whose gateway served other than one Responses request per
    turn fails too, and so does a completed openshell item that left a sandbox
    (or whose sandboxes could not be listed). An openshell item whose run
    group outlived SIGKILL fails with ``openshell_run_group_alive``, and one
    whose sandbox failed its telemetry check before the first turn with that
    check's reason (``openshell_telemetry_on`` or
    ``openshell_telemetry_unknown``). Judge requests the judge proxy refused
    past the item's ``max_semantic_judge`` are recorded in
    ``live_dispatch.limits.semantic_judge_refused``; they fail nothing, since
    the tool graded a refused answer unknown. Return the status.
    """

    # A run within its cap leaves the receipt as it was: the figures live in
    # boundary/model-accounting.json, which the safe-mode identity goldens
    # do not cover.
    model = read_model_accounting(run_dir)
    mismatch = _served_model_mismatch(run_dir)
    if mismatch is not None:
        receipt.update(status="failed", runtime_status="failed")
        # The execution receipt reads runtime_failure_reason first.
        receipt["runtime_failure"] = receipt["runtime_failure_reason"] = mismatch
        status = "failed"
    elif model.get("refused"):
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
    # A run group that would not die caused the item's generation failure, and
    # a sandbox that failed its telemetry check got no turn, so their names
    # replace that failure; any other check fails a completed item.
    telemetry = telemetry_failure(run_dir / "generation_capture")
    if telemetry is not None:
        left = telemetry
    if left is not None and (
        status == "completed" or left == RUN_GROUP_ALIVE or left == telemetry
    ):
        receipt.update(status="failed", runtime_status="failed")
        # The execution receipt reads runtime_failure_reason first.
        receipt["runtime_failure"] = receipt["runtime_failure_reason"] = left
        status = "failed"
    refused = refused_requests(run_dir)
    limits = receipt.get("live_dispatch", {}).get("limits")
    if refused and isinstance(limits, dict):
        limits["semantic_judge_refused"] = refused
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


# The three flags that name the judge orch approved separately from the target.
_JUDGE_FLAGS = (
    ("judge_profile", "--judge-profile"),
    ("judge_profiles_file", "--judge-profiles-file"),
    ("judge_model", "--judge-model"),
)


class _LauncherArguments(argparse.ArgumentParser):
    """The launcher's parser: it takes the three judge flags together or not at all.

    Orch decides what is approved at config time and passes one judge profile,
    its file and its model; a caller that gives one or two of them asks for a
    judge the launcher cannot resolve, so the parser refuses it here rather
    than mid-run.
    """

    def parse_args(
        self,
        args: Sequence[str] | None = None,
        namespace: argparse.Namespace | None = None,
    ) -> argparse.Namespace:
        parsed = super().parse_args(args, namespace)
        given = [
            flag
            for name, flag in _JUDGE_FLAGS
            if getattr(parsed, name, None) is not None
        ]
        if not given or len(given) == len(_JUDGE_FLAGS):
            return parsed
        missing = [
            flag for name, flag in _JUDGE_FLAGS if getattr(parsed, name, None) is None
        ]
        self.error(
            f"{' and '.join(given)} need {' and '.join(missing)}: "
            "give all three judge flags or none"
        )


def _arguments() -> argparse.ArgumentParser:
    parser = _LauncherArguments(
        description=(
            "Run one accepted artifact package against one live target. Exit 0: "
            "preflight passed or execution completed. Exit 1: "
            "preflight rejected, or execution incomplete or failed. Exit 2: "
            "any other error."
        ),
    )
    parser.add_argument(
        "--target",
        required=True,
        help="The target id; its config's endpoint block says how it runs.",
    )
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
        "--judge-profile",
        default=None,
        help=(
            "The judge's profile alias, approved by orch; give it with "
            "--judge-profiles-file and --judge-model, or give none of the three "
            "and the target's profile judges."
        ),
    )
    parser.add_argument(
        "--judge-profiles-file",
        type=Path,
        default=None,
        help="The profiles file --judge-profile is read from.",
    )
    parser.add_argument(
        "--judge-model",
        default=None,
        help="The judge model orch approved, which --judge-profile must resolve to.",
    )
    parser.add_argument(
        "--approve-model",
        action="append",
        default=[],
        help=(
            "A model the use case approved beyond its generation model; repeat "
            "the flag once per approved model."
        ),
    )
    parser.add_argument(
        "--target-gateway",
        default=None,
        help=(
            "The target's gateway entry as a JSON object: provider_type, "
            "provider_model_id (required, equal to --generation-model), "
            "reasoning_effort and token_param. The gateway renders the entry's "
            "provider type and model id; omit the flag for the default target, "
            "whose gateway config renders as it is."
        ),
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
            "the target's config; default: the shipped one."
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
        help=(
            "With --tool-runtime openshell: seconds each run of the agent "
            "command (one per turn) may take."
        ),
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
