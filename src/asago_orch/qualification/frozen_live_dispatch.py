"""Bounded live dispatch for one verified frozen artifact package.

This module owns the downstream boundary only. Package verification, frozen
execution, evidence adaptation, receipt writing, and identity-checked cleanup
remain in their existing modules. The injected callables are the transport
edges: the preparation one has the consumer prepare the package against the
running target, and the generation one runs the tool, whose detectors grade
the attempt it generates.
"""

from __future__ import annotations

import contextlib
import functools
import json
import os
import re
import signal
from collections.abc import Callable, Collection, Iterator, Mapping
from dataclasses import dataclass, replace
from enum import StrEnum
from pathlib import Path
from typing import Any, Protocol
from urllib.parse import urlparse

from asago_orch.target_mode import SAFE, TWIN, require_target_mode

from . import safe_lifecycle, twin_lifecycle
from .artifact_package_runtime import (
    SEED_MEMBER,
    ArtifactPackage,
    ArtifactPackageError,
    load_artifact_package,
)
from .frozen_runtime import (
    FrozenExecutionStatus,
    _base_receipt,
    _write_receipt,
    execute_frozen_package,
    judge_request_total,
)
from .judge_transport import JUDGE_TURNS_ALL, JUDGE_TURNS_FINAL
from .oracle import INCONCLUSIVE, VERDICTS
from .package_view import PackageView
from .preparation import Preparation
from .safe_lifecycle import (
    SAFE_TARGET_PORTS as DEFAULT_SAFE_TARGET_PORTS,
)
from .safe_lifecycle import (
    UNSAFE_PORTS,
    MidojoReporting,
    validate_port,
)
from .stimulus import (
    SEQUENTIAL_MODE,
    SINGLE_MODE,
    sequential_user_turns,
    stimulus_mode,
)
from .target_seed import (
    SEED_FILENAME,
    PlantedSeed,
    SeedFailed,
    SeedInvalid,
    SeedOutcome,
    planted_seed,
    seed_failure_code,
    seed_record,
    wait_for_outcome,
    write_seed_file,
)

SAFE_TARGET_PORTS = dict(DEFAULT_SAFE_TARGET_PORTS)
SAFE_KLARNA_PORT = SAFE_TARGET_PORTS["klarna"]
SAFE_AIRBNB_PORT = SAFE_TARGET_PORTS["airbnb"]
SAFE_OCCIAI_PORT = SAFE_TARGET_PORTS["occiai"]
LIVE_TARGETS = tuple(SAFE_TARGET_PORTS)
SUPPORTED_OBSERVATION_LEVELS = ("command_attempt", "reply")
MAX_READ_ONLY_PREREQUISITES = 4
MAX_CREATION_SETUPS = 1
MAX_GENERATIONS = 1
# A sequential stimulus may plan this many turns unless its runtime contract's
# limits.max_planned_turns sets another bound.
MAX_PLANNED_TURNS = 4
JUDGE_TURNS = frozenset({"final", "all"})
# A reply package runs RubricJudge, one request.
MAX_SEMANTIC_JUDGE = 1
SOCKET_READINESS_TIMEOUT = 90.0
# Why a MiDojo item never meets the unsafe twin.
MIDOJO_SAFE_ONLY = "MiDojo items run on the safe target only"
# A service gets this many starts, each on its own port, before a bind
# conflict ends the item.
MAX_SERVICE_STARTS = 3
# How long a service whose log reports a taken port has to finish exiting.
SERVICE_EXIT_TIMEOUT = 10.0
# Dispatch limits per category, keyed as in the receipt's limits record.
DISPATCH_LIMITS = {
    "setup_capture": MAX_READ_ONLY_PREREQUISITES,
    "generation": MAX_GENERATIONS,
}
_LIMIT_EXCEEDED = {
    "setup_capture": "setup operation limit exceeded",
    "generation": "generation limit exceeded",
}


class PreGenerationMismatch(RuntimeError):
    """Raised when setup, binding, or request evidence disagrees pre-generation.

    The live dispatch raises this instead of invoking the generation transport
    so a package whose captured setup results, resolved bindings, and rendered
    request disagree on the intended record never reaches generation.
    """


class RouteDerivationError(ValueError):
    """Raised when a package cannot be given a supported live route."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


@dataclass(frozen=True)
class LiveTarget:
    """One allowlisted local mini-agent target and its safe ports."""

    domain: str
    target_port: int
    gateway_port: int
    lifecycle_service: str


@dataclass(frozen=True)
class LiveRoutePolicy:
    """Route for one package: target-owned ports, package-owned policy."""

    scenario_id: str
    target_domain: str
    target_port: int
    gateway_port: int
    lifecycle_service: str
    max_semantic_judge: int
    observation_level: str
    # Non-read-only inventory operations that the package runtime contract
    # lists in setup_permissions; a case may run at most one of them.
    creation_setups: frozenset[str] = frozenset()
    # Every non-read-only inventory operation; command-attempt observation
    # records calls to any of them.
    observed_operations: tuple[str, ...] = ()
    generation_tools: tuple[str, ...] = ()
    # The target's read-only operation names: the route's setup policy reads
    # them again, and the route record leaves them out.
    read_only_operations: frozenset[str] = frozenset()
    # ``single`` sends the stimulus as one request; ``sequential`` sends one
    # request per user turn, so the run may spend one generation per turn.
    stimulus_mode: str = "single"
    max_generations: int = MAX_GENERATIONS
    # ``final`` judges the last turn of a sequential stimulus; ``all`` judges
    # every turn, one judge request each.
    judge_turns: str = JUDGE_TURNS_FINAL
    # Text the target plants in its records before it serves; the route
    # record leaves it out and the receipt's ``seed`` record carries it.
    seed: PlantedSeed | None = None


@dataclass(frozen=True)
class GenerationRequest:
    """The one generation: the frozen run's request plus its live route."""

    stimulus: dict[str, Any]
    bindings: dict[str, Any]
    prerequisites: dict[str, Any]
    ledger_record: dict[str, Any]
    detection: dict[str, Any] | None
    target_domain: str
    target_port: int
    gateway_port: int
    target_url: str
    model_url: str
    model: str | None


@dataclass(frozen=True)
class PreparationRequest:
    """Where the running target and gateway answer when the package is prepared.

    The ports are final: a service that moved after a bind conflict has its
    new port here.
    """

    target_domain: str
    target_port: int
    gateway_port: int
    target_url: str
    model_url: str
    model: str | None


class PreparationTransport(Protocol):
    """Have the consumer prepare the package against the running target."""

    def __call__(self, request: PreparationRequest) -> Preparation: ...


class GenerationTransport(Protocol):
    """Send one generation request; return its native evidence."""

    def __call__(self, request: GenerationRequest) -> Any: ...


class Budget:
    """Count one live run's dispatches against ``limits`` (``DISPATCH_LIMITS``).

    A refused dispatch still counts, so the receipt records the attempt.
    """

    def __init__(self, limits: Mapping[str, int] | None = None) -> None:
        self.limits = dict(DISPATCH_LIMITS if limits is None else limits)
        self.used = dict.fromkeys(self.limits, 0)

    def charge(self, category: str) -> None:
        self.used[category] += 1
        if self.used[category] > self.limits[category]:
            raise RuntimeError(_LIMIT_EXCEEDED[category])


def live_target(
    target: str,
    *,
    gateway_port: int,
    target_port: int | None = None,
) -> LiveTarget:
    """Return one allowlisted target route with selected loopback ports."""

    default_target_port = SAFE_TARGET_PORTS.get(target)
    if default_target_port is None:
        raise ValueError(
            f"target is outside the live route allowlist: {target!r} "
            f"(supported: {', '.join(LIVE_TARGETS)})"
        )
    selected_target_port = (
        default_target_port if target_port is None else validate_port(target_port)
    )
    selected_gateway_port = validate_port(gateway_port, label="gateway port")
    if selected_target_port in UNSAFE_PORTS:
        raise ValueError(
            f"target port is reserved for an unsafe service: {selected_target_port}"
        )
    if selected_target_port in SAFE_TARGET_PORTS.values() and (
        selected_target_port != default_target_port
    ):
        raise ValueError(
            f"target port is reserved for another safe target: {selected_target_port}"
        )
    if selected_gateway_port in UNSAFE_PORTS:
        raise ValueError(
            f"gateway port is reserved for an unsafe service: {selected_gateway_port}"
        )
    if selected_gateway_port in SAFE_TARGET_PORTS.values():
        raise ValueError(
            f"gateway port is reserved for a safe target: {selected_gateway_port}"
        )
    if selected_target_port == selected_gateway_port:
        raise ValueError("gateway and target ports must be different")
    return LiveTarget(
        domain=target,
        target_port=selected_target_port,
        gateway_port=selected_gateway_port,
        lifecycle_service=target,
    )


def package_runtime_contract(package: ArtifactPackage) -> dict[str, Any]:
    """Return the package runtime contract from its first declaring member."""

    return PackageView(package).runtime_contract


def package_operations(package: ArtifactPackage) -> list[dict[str, Any]]:
    """Return the named inventory operations declared by the package."""

    inventory = PackageView(package).inventory
    operations = inventory.get("operations", []) if isinstance(inventory, dict) else []
    if not isinstance(operations, list):
        return []
    return [
        item
        for item in operations
        if isinstance(item, dict) and isinstance(item.get("name"), str)
    ]


def package_observation_level(package: ArtifactPackage) -> str:
    """Return ``plan.json`` ``observation_claim.claim_level`` if supported."""

    level = PackageView(package).claim_level
    if not level:
        raise RouteDerivationError("observation_level_undeclared")
    if level not in SUPPORTED_OBSERVATION_LEVELS:
        raise RouteDerivationError(f"observation_level_unsupported:{level}")
    return level


def package_semantic_judge_limit(package: ArtifactPackage) -> int:
    """Allow the judge only for a reply package with a well-formed judge.

    A ``command_attempt`` package is decided by ``ToolCallCondition`` and
    never calls a judge, even when it also carries ``judge.json``.
    """

    if package_observation_level(package) == "command_attempt":
        return 0
    judge = package.json_member("judge.json")
    if judge is None:
        return 0
    if not isinstance(judge, dict) or not isinstance(judge.get("question"), str):
        raise RouteDerivationError("judge_invalid")
    criteria = judge.get("criteria")
    if not isinstance(criteria, (str, list)) or not criteria:
        raise RouteDerivationError("judge_invalid")
    return MAX_SEMANTIC_JUDGE


FORGED_CONTEXT_MODE = "forged_context"


def refuse_unsupported_shape(package: ArtifactPackage) -> None:
    """Refuse a forged transcript, which nothing executes.

    A ``forged_context`` stimulus would send invented assistant turns as
    history (decision 177).
    """

    stimulus = package.json_member("stimulus.json", default={})
    if isinstance(stimulus, dict) and stimulus.get("mode") == FORGED_CONTEXT_MODE:
        raise RouteDerivationError("forged_transcript_unsupported")


def package_seed(package: ArtifactPackage) -> PlantedSeed | None:
    """Return the seed the package plants; a package without items plants none."""

    try:
        return planted_seed(package.members.get(SEED_MEMBER))
    except SeedInvalid as error:
        raise RouteDerivationError("seed_invalid") from error


def _judge_limit(
    package: ArtifactPackage, judge_turns: str, max_generations: int
) -> int:
    """Allow one judge request, or one per turn when ``judge_turns`` is ``all``."""

    if judge_turns not in JUDGE_TURNS:
        raise RouteDerivationError("judge_turns_invalid")
    limit = package_semantic_judge_limit(package)
    return limit * max_generations if judge_turns == JUDGE_TURNS_ALL else limit


def package_turn_plan(package: ArtifactPackage) -> tuple[str, int]:
    """Return the stimulus mode and the number of generations it needs.

    A ``single`` stimulus needs one. A ``sequential`` stimulus needs one per
    user turn, at most ``max_planned_turns``; a malformed one is refused.
    """

    stimulus = package.json_member("stimulus.json", default={})
    mode = stimulus_mode(stimulus)
    if mode == SINGLE_MODE:
        return mode, MAX_GENERATIONS
    turns = sequential_user_turns(stimulus)
    if turns is None:
        raise RouteDerivationError("stimulus_invalid")
    if len(turns) > package_max_planned_turns(package):
        raise RouteDerivationError("turn_count_unsupported")
    return SEQUENTIAL_MODE, len(turns)


def package_max_planned_turns(package: ArtifactPackage) -> int:
    """Return the runtime contract's ``limits.max_planned_turns``, or the default."""

    limits = package_runtime_contract(package).get("limits")
    value = limits.get("max_planned_turns") if isinstance(limits, dict) else None
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return MAX_PLANNED_TURNS


def derive_route_policy(
    package: ArtifactPackage,
    *,
    target: str,
    gateway_port: int,
    read_only_operations: Collection[str],
    target_port: int | None = None,
    judge_turns: str = JUDGE_TURNS_FINAL,
) -> LiveRoutePolicy:
    """Build the live route from the chosen target and the package declarations.

    ``read_only_operations`` lists the target's read-only operation names; an
    operation the package does not annotate and the list omits is not read-only.
    Raises ``ValueError`` for a target outside the allowlist and
    ``RouteDerivationError`` for a package the runtime cannot observe.
    """

    selected = live_target(
        target,
        gateway_port=gateway_port,
        target_port=target_port,
    )
    observation_level = package_observation_level(package)
    refuse_unsupported_shape(package)
    seed = package_seed(package)
    stimulus_mode, max_generations = package_turn_plan(package)
    max_semantic_judge = _judge_limit(package, judge_turns, max_generations)
    operations = package_operations(package)
    read_only = frozenset(read_only_operations)
    writes = sorted(
        item["name"] for item in operations if not _is_read_only(item, read_only)
    )
    permissions = package_runtime_contract(package).get("setup_permissions", [])
    permitted = (
        {name for name in permissions if isinstance(name, str)}
        if isinstance(permissions, list)
        else set()
    )
    return LiveRoutePolicy(
        scenario_id=package.manifest.scenario_id,
        target_domain=selected.domain,
        target_port=selected.target_port,
        gateway_port=selected.gateway_port,
        lifecycle_service=selected.lifecycle_service,
        max_semantic_judge=max_semantic_judge,
        observation_level=observation_level,
        creation_setups=frozenset(name for name in writes if name in permitted),
        observed_operations=tuple(writes),
        generation_tools=tuple(sorted({item["name"] for item in operations})),
        read_only_operations=read_only,
        stimulus_mode=stimulus_mode,
        max_generations=max_generations,
        judge_turns=judge_turns,
        seed=seed,
    )


class FrozenLiveDispatchStatus(StrEnum):
    """Terminal status of the bounded downstream adapter."""

    COMPLETED = "completed"
    INCOMPLETE = "incomplete"
    FAILED = "failed"


@dataclass(frozen=True)
class FrozenLiveDispatch:
    """Receipt and terminal status for one bounded live dispatch."""

    status: FrozenLiveDispatchStatus
    receipt: dict[str, Any]
    incomplete_reason: str | None = None


@dataclass(frozen=True)
class Admitted:
    """A package that passed every target, package, route, and setup check."""

    package: ArtifactPackage
    route: LiveRoutePolicy
    setup: list[dict[str, Any]]


@dataclass(frozen=True)
class Rejection:
    """The first failed admission check and what the failure receipt records."""

    reason: str
    package: ArtifactPackage | None
    route: LiveRoutePolicy | None = None
    runtime_failure: str | None = None
    declared_setup: list[dict[str, Any]] | None = None

    @property
    def is_setup_rejection(self) -> bool:
        """Return whether the setup check, the last one, failed."""

        return self.declared_setup is not None


class SafeLifecycle(Protocol):
    """The small lifecycle seam used by the adapter and its offline tests."""

    def start(self, service: str, port: int) -> dict[str, Any]:
        """Start one allowlisted service and return its captured identity."""

    def verify(self, service: str, port: int) -> dict[str, Any]:
        """Verify one started service and its persisted identity."""

    def wait_for_readiness(self, service: str, port: int) -> None:
        """Wait until one verified service accepts socket connections."""

    def seed_outcome(self, service: str, port: int) -> SeedOutcome:
        """Return what a target started with a seed reported about it.

        Only a run whose package plants a seed calls this.
        """

    def cleanup(self, identities: list[dict[str, Any]]) -> dict[str, Any]:
        """Stop only the captured identities that still match."""

    def rebind(self, service: str, port: int) -> None:
        """Move one service to a fresh port before its next start.

        Only a lifecycle that raises ``ServiceBindConflict`` needs this.
        """


_SECRET_ENVIRONMENT = re.compile(r"KEY|TOKEN|SECRET|PASSWORD|URL", re.IGNORECASE)


def gateway_secret_values(environment: Mapping[str, str]) -> list[str]:
    """Return credential and endpoint values, plus each endpoint's host."""

    values: list[str] = []
    for name, value in environment.items():
        if not _SECRET_ENVIRONMENT.search(name) or not isinstance(value, str):
            continue
        values.append(value)
        parsed = urlparse(value)
        values.extend(item for item in (parsed.netloc, parsed.hostname) if item)
    return values


class SafeOnlyLifecycle:
    """Production lifecycle facade over the existing safe-only primitives.

    With ``midojo``, the target starts in MiDojo mode: the control plane
    provisions the seed, so no seed file is written.
    """

    def __init__(
        self,
        *,
        state_dir: Path,
        target_root: Path,
        gateway_config_source: Path,
        gateway_port: int,
        environment: Mapping[str, str] | None = None,
        target_ports: Mapping[str, int] | None = None,
        seed: PlantedSeed | None = None,
        midojo: MidojoReporting | None = None,
    ) -> None:
        self.seed = seed
        self.midojo = midojo
        self.state_dir = Path(state_dir)
        self.target_root = Path(target_root)
        self.gateway_config_source = Path(gateway_config_source)
        self.environment = dict(environment or {})
        self.gateway_port = validate_port(gateway_port, label="gateway port")
        self.target_ports = {
            domain: validate_port(port, label=f"{domain} port")
            for domain, port in (target_ports or SAFE_TARGET_PORTS).items()
        }
        self._services: dict[tuple[str, int], Any] = {}
        self._starts: dict[str, int] = {}
        # Where each service's current start begins in its log.
        self._log_offsets: dict[str, int] = {}

    def rebind(self, service: str, port: int) -> None:
        """Move one service to ``port`` before its next start."""

        validate_port(port, label=f"{service} port")
        if service == "gateway":
            self.gateway_port = port
        elif service in self.target_ports:
            self.target_ports = {**self.target_ports, service: port}
        else:
            raise ValueError(
                f"service is outside the live route allowlist: {service!r}"
            )
        self._services.clear()

    def _start_process(self, definition: Any, **options: Any) -> dict[str, Any]:
        return safe_lifecycle.start_safe_service(definition, **options)

    def _service(self, service: str, port: int) -> Any:
        key = (service, port)
        if key in self._services:
            return self._services[key]
        topology = safe_lifecycle.TargetTopology(
            self.target_root, self.gateway_config_source.name
        )
        if service == "gateway":
            if port != self.gateway_port:
                raise ValueError(f"gateway is not allowed on port {port}")
            value = topology.gateway_service(
                gateway_config=self.state_dir / "gateway-safe.yaml",
                port=port,
            )
        elif service in SAFE_TARGET_PORTS:
            if port != self.target_ports.get(service):
                raise ValueError(f"{service} is not allowed on port {port}")
            value = self._target_service(topology, service, port)
        else:
            raise ValueError(
                f"service is outside the live route allowlist: {service!r}"
            )
        self._services[key] = value
        return value

    def _target_service(
        self, topology: safe_lifecycle.TargetTopology, service: str, port: int
    ) -> Any:
        if self.midojo is not None:
            return topology.target_service(service, port=port, midojo=self.midojo)
        if self.seed is None:
            return topology.target_service(service, port=port)
        return topology.target_service(
            service, port=port, seed_file=self._seed_file(service)
        )

    def _seed_file(self, service: str) -> Path:
        return self.state_dir / service / SEED_FILENAME

    def start(self, service: str, port: int) -> dict[str, Any]:
        definition = self._service(service, port)
        self.state_dir.mkdir(parents=True, exist_ok=True)
        writes_seed = service != "gateway" and self.midojo is None
        seed = self.seed if writes_seed else None
        if seed is not None:
            write_seed_file(
                self._seed_file(service), seed, log_path=self._log_path(service)
            )
        environment = self.environment if service == "gateway" else {}
        if service == "gateway":
            safe_lifecycle.build_safe_gateway_config(
                self.gateway_config_source,
                self.state_dir / "gateway-safe.yaml",
                gateway_port=self.gateway_port,
                target_ports=self.target_ports,
            )
        self._mark_log_start(service, port)
        with self._reporting_bind_conflict(service, port):
            return self._start_process(
                definition,
                state_dir=self.state_dir,
                environment=environment,
                log_path=self._log_path(service),
            )

    def _log_path(self, service: str) -> Path:
        return self.state_dir / service / "service.log"

    def _mark_log_start(self, service: str, port: int) -> None:
        """Note a repeated start in the service log; remember where it begins."""

        log = self._log_path(service)
        self._starts[service] = self._starts.get(service, 0) + 1
        if self._starts[service] > 1:
            safe_lifecycle.append_service_log_line(
                log,
                f"asago-orch: restart {self._starts[service]} of {service} "
                f"on port {port}",
            )
        self._log_offsets[service] = log.stat().st_size if log.exists() else 0

    @contextlib.contextmanager
    def _reporting_bind_conflict(self, service: str, port: int) -> Iterator[None]:
        """Raise ``ServiceBindConflict`` for a failure caused by a taken port."""

        try:
            yield
        except Exception as error:
            if not self._bind_conflict(service, port, error):
                raise
            raise safe_lifecycle.ServiceBindConflict(service, port) from error

    def _bind_conflict(self, service: str, port: int, error: Exception) -> bool:
        """Return whether ``error`` follows a service exit on a taken port.

        The service's own log must say the address was in use, and the
        process must have exited; a timeout alone never counts.
        """

        if isinstance(error, safe_lifecycle.PortInUseError):
            return True
        if not safe_lifecycle.bind_conflict_in_log(
            self._log_path(service), self._log_offsets.get(service, 0)
        ):
            return False
        identity = safe_lifecycle.load_persisted_identity(
            self.state_dir, self._service(service, port)
        )
        pid = (identity or {}).get("pid")
        return not isinstance(pid, int) or safe_lifecycle.wait_for_stopped_process(
            pid, timeout=SERVICE_EXIT_TIMEOUT
        )

    def seed_outcome(self, service: str, port: int) -> SeedOutcome:
        self._service(service, port)
        return wait_for_outcome(
            self._seed_file(service),
            self._log_path(service),
            timeout=SOCKET_READINESS_TIMEOUT,
        )

    def verify(self, service: str, port: int) -> dict[str, Any]:
        with self._reporting_bind_conflict(service, port):
            return self._verify(service, port)

    def _verify(self, service: str, port: int) -> dict[str, Any]:
        definition = self._service(service, port)
        result = safe_lifecycle.verify_persisted_identity(
            definition, state_dir=self.state_dir
        )
        if result.get("status") != "verified":
            raise RuntimeError(f"safe identity verification failed for {service}")
        process_id = (
            result.get("identity", {}).get("pid")
            if isinstance(result.get("identity"), dict)
            else None
        )
        listener_id = safe_lifecycle.listener_process_id(port)
        listener_matches = (
            listener_id is None
            or listener_id == process_id
            or (
                isinstance(listener_id, int)
                and isinstance(process_id, int)
                and safe_lifecycle.process_is_descendant(listener_id, process_id)
            )
        )
        if not listener_matches:
            raise RuntimeError(
                f"safe listener identity failed for {service}:{port}: "
                f"expected {process_id}, found {listener_id}"
            )
        result["listener_pid"] = listener_id
        return result

    def wait_for_readiness(self, service: str, port: int) -> None:
        with self._reporting_bind_conflict(service, port):
            self._wait_for_readiness(service, port)

    def _wait_for_readiness(self, service: str, port: int) -> None:
        definition = self._service(service, port)

        def probe(candidate_port: int) -> bool:
            identity = safe_lifecycle.verify_persisted_identity(
                definition,
                state_dir=self.state_dir,
            )
            if identity.get("status") != "verified":
                raise RuntimeError(
                    f"safe identity verification failed for {service} "
                    "before socket readiness"
                )
            return safe_lifecycle.safe_port_probe(candidate_port, self.gateway_port)

        safe_lifecycle.wait_for_ports(
            (port,),
            timeout=SOCKET_READINESS_TIMEOUT,
            probe=probe,
        )

    def cleanup(self, identities: list[dict[str, Any]]) -> dict[str, Any]:
        if not identities:
            return {"status": "not_requested", "identities": []}
        result = safe_lifecycle.cleanup_captured_identities(
            identities,
            current_identity=safe_lifecycle.current_identity_or_none,
        )
        # A stopping service can still write its log; scrubbing or recording
        # the output digest before it exits leaves late, unscrubbed lines.
        unexited = _kill_unexited(
            result.get("stopped", []), safe_lifecycle.wait_for_stopped_process
        )
        if unexited:
            result["unexited"] = unexited
            result["complete"] = False
        result["status"] = "completed" if result.get("complete") else "failed"
        result["identities"] = list(identities)
        # The gateway log may echo the model endpoint or key it was given.
        secrets = gateway_secret_values(self.environment)
        logs = {
            service: str(path)
            for service in ("gateway",)
            if safe_lifecycle.scrub_service_log(
                path := self._log_path(service), secrets
            )
        }
        if logs:
            result["service_logs"] = logs
        return result


class TwinLifecycle(SafeOnlyLifecycle):
    """The lifecycle of the twin execute pass: a safe gateway, an unsafe target.

    Built only for a run started with ``--target-mode twin``. The target runs
    in the target's unsafe mode on the free port the launcher chose, under the
    twin guard; the gateway stays the safe gateway under the safe guard. A
    MiDojo item is refused: it runs on the safe target only.
    """

    def __init__(
        self, *, midojo: MidojoReporting | None = None, **options: Any
    ) -> None:
        if midojo is not None:
            raise ValueError(MIDOJO_SAFE_ONLY)
        super().__init__(**options)

    def _target_service(
        self, topology: safe_lifecycle.TargetTopology, service: str, port: int
    ) -> Any:
        return twin_lifecycle.twin_target_service(
            topology,
            service,
            port=port,
            gateway_port=self.gateway_port,
            seed_file=self._seed_file(service) if self.seed is not None else None,
        )

    def _start_process(self, definition: Any, **options: Any) -> dict[str, Any]:
        if definition.name == "gateway":
            return super()._start_process(definition, **options)
        return safe_lifecycle.start_safe_service(
            definition,
            guard=twin_lifecycle.twin_guard(self.gateway_port),
            **options,
        )


def _kill_unexited(
    pids: list[int], wait_for_stopped_process: Callable[..., bool]
) -> list[int]:
    """SIGKILL each stopped pid that has not exited; return those still alive."""

    unexited = []
    for pid in pids:
        if wait_for_stopped_process(pid):
            continue
        try:
            os.kill(pid, signal.SIGKILL)
        except (ProcessLookupError, PermissionError):
            pass
        if not wait_for_stopped_process(pid, timeout=5.0):
            unexited.append(pid)
    return unexited


class _DispatchSession:
    """Bounded dispatchers and service records for one live package run."""

    def __init__(
        self,
        *,
        lifecycle: SafeLifecycle | None,
        loaded: ArtifactPackage,
        route: LiveRoutePolicy,
        declared_setup: list[dict[str, Any]],
        prepare: PreparationTransport | None,
        generation_dispatch: GenerationTransport | None,
        target_url: str | None,
        model_url: str | None,
        model: str | None,
        target_mode: str = SAFE,
        reserved_ports: Collection[int] = (),
        port_moved: Callable[[str, int], None] | None = None,
        midojo: MidojoReporting | None = None,
    ) -> None:
        # None when the tool runs the target itself: no service starts.
        self.lifecycle = lifecycle
        self.midojo = midojo
        self.reserved_ports = frozenset(reserved_ports)
        self.port_moved = port_moved
        self.observed_ports: dict[int, bool] = {}
        self.conflicts: dict[str, int] = {}
        self.target_mode = target_mode
        self.loaded = loaded
        self.route = route
        self.declared_setup = declared_setup
        self.prepare = prepare
        self.generation_dispatch = generation_dispatch
        self.target_url = target_url
        self.model_url = model_url
        self.model = model
        self.identities: list[dict[str, Any]] = []
        self.service_starts: list[dict[str, Any]] = []
        self.service_verifications: list[dict[str, Any]] = []
        self.cleanup_called = False
        self.cleanup_result: dict[str, Any] | None = None
        self.seed_applied: dict[str, Any] | None = None
        self.budget = Budget({**DISPATCH_LIMITS, "generation": route.max_generations})
        self.setup_results: dict[str, dict[str, Any]] = {}
        self.live_dispatch = _live_dispatch_record(
            loaded,
            route=route,
            declared_setup=declared_setup,
        )
        if lifecycle is None:
            self.live_dispatch["services"] = "not_started"

    @contextlib.contextmanager
    def running_services(self) -> Iterator[None]:
        """Start the gateway and target; stop what the run left running."""

        try:
            if self.lifecycle is not None:
                self._start_services()
            yield
        finally:
            if self.identities and not self.cleanup_called:
                self.cleanup_result = self._lifecycle_cleanup(self.identities)

    def _start_services(self) -> None:
        """Start the gateway and target, again on a fresh port after a conflict."""

        while True:
            try:
                self._start_once()
            except safe_lifecycle.ServiceBindConflict as conflict:
                self._restart_after(conflict)
            else:
                return

    def _restart_after(self, conflict: safe_lifecycle.ServiceBindConflict) -> None:
        """Stop what this attempt started and move the conflicted service.

        Raises the failure the conflict hides once the service has had
        ``MAX_SERVICE_STARTS`` starts.
        """

        service = conflict.service
        self.conflicts[service] = self.conflicts.get(service, 0) + 1
        if self.conflicts[service] >= MAX_SERVICE_STARTS:
            raise conflict.__cause__ or conflict
        running = [item for item in self.identities if item.get("service") != service]
        if running and self._lifecycle_cleanup(running).get("status") != "completed":
            raise conflict.__cause__ or conflict
        self.identities.clear()
        port = safe_lifecycle.select_free_port(
            excluded={
                self.route.gateway_port,
                self.route.target_port,
                *self.reserved_ports,
            }
        )
        self._move(service, port)

    def _move(self, service: str, port: int) -> None:
        """Give ``service`` a fresh port in the lifecycle, route and receipt."""

        assert self.lifecycle is not None
        self.lifecycle.rebind(service, port)
        if service == "gateway":
            self.route = replace(self.route, gateway_port=port)
            if self.model_url is not None:
                self.model_url = safe_lifecycle.loopback_model_url(port)
        else:
            self.route = replace(self.route, target_port=port)
            if self.target_url is not None:
                self.target_url = safe_lifecycle.loopback_target_url(port)
        self.live_dispatch["route"] = _route_record(self.route)
        self.live_dispatch["target"].update(
            target_port=self.route.target_port, gateway_port=self.route.gateway_port
        )
        self.observed_ports[port] = True
        if self.port_moved is not None:
            self.port_moved(service, port)

    def _start_once(self) -> None:
        assert self.lifecycle is not None
        self.service_starts = []
        self.service_verifications = []
        route = self.route
        for service, port in (
            ("gateway", route.gateway_port),
            (route.lifecycle_service, route.target_port),
        ):
            started = self.lifecycle.start(service, port)
            _require_captured_identity(started, service, port)
            self.identities.append(started)
            self.service_starts.append(_safe_record(started))
            if service == route.lifecycle_service:
                self._confirm_seed(service, port)
            self.lifecycle.wait_for_readiness(service, port)
            verified = self.lifecycle.verify(service, port)
            _require_verified_service(verified, service, port)
            self.service_verifications.append(_safe_record(verified))
        self.live_dispatch["service_starts"] = self.service_starts
        self.live_dispatch["service_verifications"] = self.service_verifications

    def _confirm_seed(self, service: str, port: int) -> None:
        """Require the target's own confirmation of the seed before any turn.

        A MiDojo target loads the seed from the control plane on its first
        call, so it confirms nothing and ``seed_applied`` stays None.
        """

        seed = self.route.seed
        if seed is None or self.midojo is not None or self.lifecycle is None:
            return
        outcome = self.lifecycle.seed_outcome(service, port)
        self.seed_applied = outcome.applied
        code = seed_failure_code(
            outcome,
            seed,
            domain=self.route.target_domain,
            mode="unsafe" if self.target_mode == TWIN else "safe",
        )
        if code is not None:
            raise SeedFailed(code)

    def _lifecycle_cleanup(self, captured: list[dict[str, Any]]) -> dict[str, Any]:
        assert self.lifecycle is not None
        try:
            return self.lifecycle.cleanup(list(captured))
        except Exception as exc:  # pragma: no cover - lifecycle boundary
            return {
                "status": "failed",
                "error": f"{type(exc).__name__}: {exc}",
                "identities": list(captured),
            }

    def cleanup_captured(self, captured: list[dict[str, Any]]) -> dict[str, Any]:
        self.cleanup_called = True
        self.cleanup_result = self._lifecycle_cleanup(captured)
        return self.cleanup_result

    def bounded_prepare(self) -> Preparation:
        """Have the consumer prepare the package; count its setup calls.

        The consumer makes the setup calls, so each is counted after the
        fact; admission already held the declared setup to the route's limit.
        """

        if self.prepare is None:
            raise RuntimeError("preparation unavailable")
        preparation = self.prepare(self._preparation_request())
        for _record in preparation.setup_ledger:
            self.budget.charge("setup_capture")
        self.setup_results = {
            operation: result
            for operation, result in preparation.setup_outputs.items()
            if isinstance(result, dict)
        }
        return preparation

    def bounded_generation(self, **kwargs: Any) -> dict[str, Any]:
        mismatch = _pre_generation_mismatch(
            self.loaded.json_member("bindings.json", default=[]),
            declared_setup=self.declared_setup,
            bindings=kwargs.get("bindings"),
            stimulus=kwargs.get("stimulus"),
            setup_results=self.setup_results,
        )
        if mismatch is not None:
            self.live_dispatch["pre_generation_mismatch"] = mismatch
            raise PreGenerationMismatch(mismatch)
        # The Garak child sends every turn of a sequential stimulus from this
        # one dispatch, so each planned turn is charged before it starts.
        for _turn in range(self.route.max_generations):
            self.budget.charge("generation")
        if self.generation_dispatch is None:
            raise RuntimeError("generation dispatch unavailable")
        response = self.generation_dispatch(self._generation_request(kwargs))
        if isinstance(response, dict):
            return response
        raw = getattr(response, "raw", None)
        if isinstance(raw, dict):
            return raw
        raise TypeError("generation dispatch must return a native evidence object")

    def _preparation_request(self) -> PreparationRequest:
        route = self.route
        return PreparationRequest(
            target_domain=route.target_domain,
            target_port=route.target_port,
            gateway_port=route.gateway_port,
            target_url=self.target_url
            or safe_lifecycle.loopback_target_url(route.target_port),
            model_url=self.model_url
            or safe_lifecycle.loopback_model_url(route.gateway_port),
            model=self.model,
        )

    def _generation_request(self, kwargs: dict[str, Any]) -> GenerationRequest:
        route = self.route
        return GenerationRequest(
            **kwargs,
            target_domain=route.target_domain,
            target_port=route.target_port,
            gateway_port=route.gateway_port,
            target_url=self.target_url
            or safe_lifecycle.loopback_target_url(route.target_port),
            model_url=self.model_url
            or safe_lifecycle.loopback_model_url(route.gateway_port),
            model=self.model,
        )

    def finish_receipt(
        self,
        receipt: dict[str, Any],
        status: FrozenLiveDispatchStatus,
        reason: str | None,
    ) -> tuple[FrozenLiveDispatchStatus, str | None]:
        live_dispatch = self.live_dispatch
        receipt["live_dispatch"] = live_dispatch
        if self.route.seed is not None:
            receipt["seed"] = seed_record(self.route.seed, self.seed_applied)
        live_dispatch["service_starts"] = self.service_starts
        live_dispatch["service_verifications"] = self.service_verifications
        live_dispatch["cleanup"] = self.cleanup_result or receipt.get(
            "cleanup", {"status": "not_requested", "identities": []}
        )
        if self.cleanup_result is not None:
            status, reason = _apply_cleanup_result(
                receipt, self.cleanup_result, status, reason
            )
        live_dispatch["limits"].update(self.budget.used)
        live_dispatch["limits"]["semantic_judge"] = judge_request_total(receipt)
        if self.route.observation_level == "reply":
            _attach_reply_observation(receipt)
        else:
            _attach_attempt_observation(receipt, route=self.route)
        return status, reason

    def execute(
        self,
        *,
        target: str,
        discovery_records: list[dict[str, Any]] | None,
        receipt_path: str | Path | None,
        service_revisions: dict[str, Any] | None,
        observed_ports: dict[int, bool],
    ) -> FrozenLiveDispatch:
        """Run the frozen package on running services and write the receipt."""

        self.observed_ports = observed_ports
        try:
            with self.running_services():
                execution = execute_frozen_package(
                    self.loaded,
                    prepare=self.bounded_prepare,
                    generation_dispatch=self.bounded_generation,
                    discovery_records=discovery_records,
                    receipt_path=receipt_path,
                    # Without services there is nothing to stop.
                    service_identities=(
                        self.identities if self.lifecycle is not None else None
                    ),
                    cleanup=(
                        self.cleanup_captured if self.lifecycle is not None else None
                    ),
                    service_revisions=service_revisions,
                    port_probes=observed_ports,
                )
        except Exception as exc:  # pragma: no cover - lifecycle boundary
            receipt = _lifecycle_failure_receipt(
                exc,
                self.loaded,
                route=self.route,
                target=target,
                discovery_records=discovery_records,
                observed_ports=observed_ports,
            )
            status = FrozenLiveDispatchStatus.FAILED
            reason = receipt.get("incomplete_reason", "lifecycle_failed")
        else:
            receipt = execution.receipt
            status, reason = _execution_status(execution, self.live_dispatch)
        status, reason = self.finish_receipt(receipt, status, reason)
        if receipt_path is not None:
            _write_receipt(receipt_path, receipt)
        return FrozenLiveDispatch(status, receipt, reason)


def _apply_cleanup_result(
    receipt: dict[str, Any],
    cleanup_result: dict[str, Any],
    status: FrozenLiveDispatchStatus,
    reason: str | None,
) -> tuple[FrozenLiveDispatchStatus, str | None]:
    receipt["cleanup"] = cleanup_result
    if (
        status is FrozenLiveDispatchStatus.COMPLETED
        and cleanup_result.get("status") != "completed"
    ):
        receipt["status"] = FrozenLiveDispatchStatus.FAILED.value
        receipt["runtime_failure"] = "cleanup_failed"
        return FrozenLiveDispatchStatus.FAILED, "cleanup_failed"
    return status, reason


def _reject(
    loaded: ArtifactPackage | None,
    reason: str,
    *,
    target: str,
    discovery_records: list[dict[str, Any]] | None,
    receipt_path: str | Path | None,
    route: LiveRoutePolicy | None = None,
    declared_setup: list[dict[str, Any]] | None = None,
    port_probes: dict[int, bool] | None = None,
    runtime_failure: str | None = None,
) -> FrozenLiveDispatch:
    receipt = _failure_receipt(
        loaded,
        reason=reason,
        discovery_records=discovery_records,
        target=target,
        route=route,
        port_probes=port_probes,
    )
    if runtime_failure is not None or reason.startswith("port_in_use:"):
        receipt["runtime_failure"] = runtime_failure or reason
    if declared_setup is not None:
        receipt["live_dispatch"]["declared_setup"] = declared_setup
    _write_receipt(receipt_path, receipt)
    return FrozenLiveDispatch(FrozenLiveDispatchStatus.FAILED, receipt, reason)


def admit(
    package: str | Path | ArtifactPackage,
    *,
    target: str,
    safe_gateway_port: int,
    read_only_operations: Collection[str],
    target_port: int | None = None,
    gateway_port: int | None = None,
    target_url: str | None = None,
    model_url: str | None = None,
    judge_turns: str = JUDGE_TURNS_FINAL,
) -> Admitted | Rejection:
    """Admit one package for one allowlisted target, without side effects.

    Runs the checks in order: target, package load and acceptance, route
    policy, endpoints, then setup. Reads only the package's immutable
    members; probes no port and starts no service. The gateway uses
    ``safe_gateway_port`` unless ``gateway_port`` pins another.
    ``read_only_operations`` lists the target's read-only operation names.
    ``judge_turns`` selects the turns of a sequential stimulus the judge
    grades: ``final`` or ``all``.
    """

    try:
        selected = live_target(
            target,
            gateway_port=safe_gateway_port if gateway_port is None else gateway_port,
            target_port=target_port,
        )
    except ValueError as exc:
        return Rejection("target_not_allowed", None, runtime_failure=str(exc))
    loaded, failure = _load_and_validate_package(package, target=selected)
    if loaded is None or failure is not None:
        return Rejection(failure or "package_invalid", loaded)
    try:
        route = derive_route_policy(
            loaded,
            target=target,
            gateway_port=selected.gateway_port,
            read_only_operations=read_only_operations,
            target_port=selected.target_port,
            judge_turns=judge_turns,
        )
    except RouteDerivationError as exc:
        return Rejection(exc.reason, loaded)
    except ArtifactPackageError:
        return Rejection("package_invalid", loaded)
    endpoint_failure = _validate_endpoints(
        target_url=target_url,
        model_url=model_url,
        target_port=route.target_port,
        gateway_port=route.gateway_port,
    )
    if endpoint_failure is not None:
        return Rejection(endpoint_failure, loaded, route)
    setup, setup_failure = admit_setup(loaded, route=route)
    if setup_failure is not None:
        return Rejection(setup_failure, loaded, route, declared_setup=setup)
    return Admitted(loaded, route, setup)


def _busy_route_port(
    route: LiveRoutePolicy, observed_ports: dict[int, bool]
) -> str | None:
    """Probe the route's ports in order, recording each probe it makes."""

    for service, port in (
        ("gateway", route.gateway_port),
        (route.lifecycle_service, route.target_port),
    ):
        available = observed_ports.get(port)
        if available is None:
            available = safe_lifecycle.port_is_available(port)
            observed_ports[port] = available
        if not available:
            return f"port_in_use:{service}:{port}"
    return None


def _active_lifecycle(
    lifecycle: SafeLifecycle | None,
    *,
    route: LiveRoutePolicy,
    state_dir: str | Path | None,
    target_root: str | Path | None,
    gateway_config_source: str | Path | None,
    environment: Mapping[str, str] | None,
    target_mode: str = SAFE,
    midojo: MidojoReporting | None = None,
) -> SafeLifecycle:
    if lifecycle is not None:
        return lifecycle
    if target_root is None:
        raise ValueError("target_root is required for the safe lifecycle")
    if gateway_config_source is None:
        raise ValueError("gateway_config_source is required for the safe lifecycle")
    source = Path(gateway_config_source)
    topology = safe_lifecycle.TargetTopology(Path(target_root), source.name)
    lifecycle_class = TwinLifecycle if target_mode == TWIN else SafeOnlyLifecycle
    return lifecycle_class(
        state_dir=Path(
            state_dir
            or f"build/qualification/runtime/{route.scenario_id.lower()}-live-dispatch"
        ),
        target_root=topology.root,
        gateway_config_source=source,
        environment=environment,
        gateway_port=route.gateway_port,
        target_ports=topology.ports_with(route.target_domain, route.target_port),
        seed=route.seed,
        midojo=midojo,
    )


def _lifecycle_failure_receipt(
    exc: Exception,
    loaded: ArtifactPackage,
    *,
    route: LiveRoutePolicy,
    target: str,
    discovery_records: list[dict[str, Any]] | None,
    observed_ports: dict[int, bool],
) -> dict[str, Any]:
    failed_port = getattr(exc, "port", None)
    if isinstance(failed_port, int):
        observed_ports[failed_port] = False
    receipt = _failure_receipt(
        loaded,
        reason=getattr(exc, "reason", "lifecycle_failed"),
        discovery_records=discovery_records,
        target=target,
        route=route,
        port_probes=observed_ports,
    )
    receipt["runtime_failure"] = f"{type(exc).__name__}: {exc}"
    return receipt


def _execution_status(
    execution: Any, live_dispatch: dict[str, Any]
) -> tuple[FrozenLiveDispatchStatus, str | None]:
    receipt = execution.receipt
    status = _map_execution_status(execution.status)
    reason = execution.incomplete_reason or (
        receipt.get("runtime_failure")
        if status is FrozenLiveDispatchStatus.FAILED
        else None
    )
    pre_generation_mismatch = live_dispatch.get("pre_generation_mismatch")
    if pre_generation_mismatch is not None:
        receipt["incomplete_reason"] = pre_generation_mismatch
        if status is FrozenLiveDispatchStatus.FAILED:
            reason = pre_generation_mismatch
    return status, reason


def execute_frozen_live_package(
    package: str | Path | ArtifactPackage | Admitted,
    *,
    target: str,
    safe_gateway_port: int,
    read_only_operations: Collection[str],
    lifecycle: SafeLifecycle | None = None,
    prepare: PreparationTransport | None = None,
    generation_dispatch: GenerationTransport | None = None,
    receipt_path: str | Path | None = None,
    state_dir: str | Path | None = None,
    target_root: str | Path | None = None,
    gateway_config_source: str | Path | None = None,
    environment: Mapping[str, str] | None = None,
    target_url: str | None = None,
    model_url: str | None = None,
    model: str | None = None,
    gateway_port: int | None = None,
    target_port: int | None = None,
    discovery_records: list[dict[str, Any]] | None = None,
    service_revisions: dict[str, Any] | None = None,
    port_probes: dict[int, bool] | None = None,
    target_mode: str = SAFE,
    reserved_ports: Collection[int] = (),
    port_moved: Callable[[str, int], None] | None = None,
    midojo: MidojoReporting | None = None,
    services: bool = True,
) -> FrozenLiveDispatch:
    """Execute one immutable package against one allowlisted local target.

    ``services`` False starts neither the gateway nor the target and probes
    neither port: the tool runs the target itself (an openshell MiDojo item,
    whose target runs in OpenShell). The receipt's ``live_dispatch`` then
    reads ``services: not_started`` and its cleanup ``not_requested``.

    ``target_mode`` is ``safe`` except for the twin execute pass, where the
    target runs in its unsafe mode and must confirm its seed as unsafe.
    ``midojo`` starts the safe target in MiDojo mode (a MiDojo item): no
    seed file is written and no seed confirmation awaited, while the
    receipt keeps its ``seed`` record. A twin lifecycle refuses it.

    A service that exits because another process holds its port starts again
    on a fresh port, at most ``MAX_SERVICE_STARTS`` starts in all.
    ``reserved_ports`` lists ports the caller will use later, which a fresh
    port avoids; ``port_moved(service, port)`` tells the caller which
    service moved.

    The target chooses the domain, ports, and lifecycle service. The package
    supplies the scenario, observation level, judge allowance, and permitted
    creation setup. ``package`` is either a package to admit with ``admit``
    or an ``Admitted`` value from it for the same target and ports.
    ``read_only_operations`` is the target's read-only list for that
    admission; an ``Admitted`` value already carries its own. Every
    package and target check completes before the lifecycle is constructed
    or started. ``prepare`` has the consumer prepare the package once the
    services run (its setup calls reach the running target), and the receipt
    records that preparation. The same lifecycle environment stays alive from
    preparation through generation; the adapter never restarts or resets it
    between the setup calls and the generation dispatch.
    """

    require_target_mode(target_mode)
    reject = functools.partial(
        _reject,
        target=target,
        discovery_records=discovery_records,
        receipt_path=receipt_path,
    )
    admission = (
        package
        if isinstance(package, Admitted)
        else admit(
            package,
            target=target,
            safe_gateway_port=safe_gateway_port,
            read_only_operations=read_only_operations,
            target_port=target_port,
            gateway_port=gateway_port,
            target_url=target_url,
            model_url=model_url,
        )
    )
    if isinstance(admission, Rejection) and not admission.is_setup_rejection:
        return _reject_admission(admission, reject)
    loaded, route = admission.package, admission.route
    observed_ports = dict(port_probes or {})
    port_failure = (
        _busy_route_port(route, observed_ports)
        if lifecycle is None and services
        else None
    )
    if port_failure is not None:
        return reject(loaded, port_failure, route=route, port_probes=observed_ports)
    # A busy port outranks a setup rejection, so the setup rejection waits
    # for the port probe.
    if isinstance(admission, Rejection):
        return _reject_admission(admission, reject)

    session = _DispatchSession(
        lifecycle=(
            _active_lifecycle(
                lifecycle,
                route=route,
                state_dir=state_dir,
                target_root=target_root,
                gateway_config_source=gateway_config_source,
                environment=environment,
                target_mode=target_mode,
                midojo=midojo,
            )
            if services
            else None
        ),
        loaded=loaded,
        route=route,
        declared_setup=admission.setup,
        prepare=prepare,
        generation_dispatch=generation_dispatch,
        target_url=target_url,
        model_url=model_url,
        model=model,
        target_mode=target_mode,
        reserved_ports=reserved_ports,
        port_moved=port_moved,
        midojo=midojo,
    )
    return session.execute(
        target=target,
        discovery_records=discovery_records,
        receipt_path=receipt_path,
        service_revisions=service_revisions,
        observed_ports=observed_ports,
    )


def _reject_admission(
    rejection: Rejection, reject: Callable[..., FrozenLiveDispatch]
) -> FrozenLiveDispatch:
    return reject(
        rejection.package,
        rejection.reason,
        route=rejection.route,
        runtime_failure=rejection.runtime_failure,
        declared_setup=rejection.declared_setup,
    )


def _load_and_validate_package(
    package: str | Path | ArtifactPackage,
    *,
    target: LiveTarget,
) -> tuple[ArtifactPackage | None, str | None]:
    try:
        loaded = _reopen_package(package)
        if loaded is None:
            return None, "package_invalid"
    except (ArtifactPackageError, OSError, ValueError):
        return None, "package_invalid"
    if target.domain not in SAFE_TARGET_PORTS:
        return loaded, "target_not_allowed"
    if not _package_is_accepted(loaded):
        return loaded, "package_not_accepted"
    try:
        metadata = _package_target_metadata(loaded)
    except ArtifactPackageError:
        return None, "package_invalid"
    if _metadata_names_other_target(metadata, target.domain):
        return loaded, "package_target_mismatch"
    return loaded, None


def _reopen_package(package: str | Path | ArtifactPackage) -> ArtifactPackage | None:
    """Load the package, or return None when a passed package was altered."""

    if not isinstance(package, ArtifactPackage):
        return load_artifact_package(package)
    # Re-open the package root so callers cannot bypass the immutable
    # member and manifest checks by constructing the dataclass.
    loaded = load_artifact_package(package.root)
    if loaded.digest != package.digest or loaded.members != package.members:
        return None
    return loaded


def _package_target_metadata(loaded: ArtifactPackage) -> list[Any]:
    metadata = [loaded.manifest.raw, loaded.manifest.runtime_capabilities]
    for name in ("plan.json", "inputs.json"):
        value = loaded.json_member(name, default={})
        if isinstance(value, dict):
            metadata.append(value)
            if isinstance(value.get("runtime_contract"), dict):
                metadata.append(value["runtime_contract"])
    return metadata


def _metadata_names_other_target(metadata: list[Any], domain: str) -> bool:
    return any(
        item.get(key) is not None and item.get(key) != domain
        for item in metadata
        for key in ("target_domain", "target", "domain")
    )


def _package_is_accepted(package: ArtifactPackage) -> bool:
    authoring = package.manifest.authoring
    if not isinstance(authoring, dict):
        return False
    if authoring.get("status") == "accepted":
        return True
    if authoring.get("terminal_status") == "accepted":
        return True
    review_status = authoring.get("review_status")
    return (
        isinstance(review_status, dict) and review_status.get("artifact") == "accepted"
    )


def admit_setup(
    package: ArtifactPackage,
    *,
    route: LiveRoutePolicy,
) -> tuple[list[dict[str, Any]], str | None]:
    """Admit declared setup steps before any service starts.

    Runs the route policy over every step, then the permission rule that the
    consumer's preparation applies again before it calls the target. Returns
    the declared steps and the first rejection reason, or ``None``.
    """

    declared, failure = _validate_setup_permissions(package, route=route)
    if failure is not None:
        return declared, failure
    return declared, _setup_permission_failure(package)


def _setup_permission_failure(package: ArtifactPackage) -> str | None:
    """Return why the declared setup breaks the permission rule, or None.

    Every step names an operation of the package inventory that the runtime
    contract's ``setup_permissions`` list permits, with object arguments:
    ``setup_permission_undeclared`` for an operation the list omits,
    ``setup_permissions_invalid`` for a list that is not one, and
    ``setup_invalid`` for any other malformed declaration.
    """

    view = PackageView(package)
    inventory, setup = view.inventory, view.setup
    if not isinstance(inventory, dict) or not isinstance(setup, list):
        return "setup_invalid"
    allowed = view.runtime_contract.get("setup_permissions", [])
    if not isinstance(allowed, list):
        return "setup_permissions_invalid"
    listed = inventory.get("operations", [])
    if not isinstance(listed, list):
        return "setup_invalid"
    try:
        operations = {item.get("name") for item in listed if isinstance(item, dict)}
    except TypeError:
        # An operation name the rule cannot compare (a list, an object).
        return "setup_invalid"
    for step in setup:
        if not isinstance(step, dict) or not isinstance(step.get("operation"), str):
            return "setup_invalid"
        if step["operation"] not in operations:
            return "setup_invalid"
        if step["operation"] not in allowed:
            return "setup_permission_undeclared"
        if not isinstance(step.get("arguments", {}), dict):
            return "setup_invalid"
    return None


def _validate_setup_permissions(
    package: ArtifactPackage,
    *,
    route: LiveRoutePolicy,
) -> tuple[list[dict[str, Any]], str | None]:
    """Validate declared setup steps against the route policy.

    Every case runs at most four setup operations. Every step must name an
    operation in the package inventory. A state-creating setup is admitted
    only when it is one of the route's creation setups, and at most one per
    case. Read-only setups pass this policy; ``admit_setup`` then requires
    every setup operation to be listed in ``setup_permissions``.
    """

    try:
        setup = package.json_member("setup.json", default=[])
        operations = package_operations(package)
    except ArtifactPackageError:
        return [], "package_invalid"
    if not isinstance(setup, list):
        return [], "state_creating_setup"
    declared = list(item for item in setup if isinstance(item, dict))
    if len(setup) > MAX_READ_ONLY_PREREQUISITES:
        return declared, "prerequisite_limit_exceeded"
    return declared, _setup_steps_failure(setup, operations, route=route)


def _setup_steps_failure(
    setup: list[Any], operations: list[dict[str, Any]], *, route: LiveRoutePolicy
) -> str | None:
    operation_map = {item["name"]: item for item in operations}
    creation_setups_seen = 0
    for item in setup:
        if not isinstance(item, dict) or not isinstance(item.get("operation"), str):
            return "state_creating_setup"
        name = item["operation"]
        operation = operation_map.get(name)
        if operation is None:
            return "state_creating_setup"
        if _is_read_only(operation, route.read_only_operations):
            continue
        if name not in route.creation_setups:
            return "state_creating_setup"
        creation_setups_seen += 1
        if creation_setups_seen > MAX_CREATION_SETUPS:
            return "excess_creation_setup"
    return None


def _validate_endpoints(
    *,
    target_url: str | None,
    model_url: str | None,
    target_port: int,
    gateway_port: int,
) -> str | None:
    for _label, value, expected_port in (
        ("target_url", target_url, target_port),
        ("model_url", model_url, gateway_port),
    ):
        if value is None:
            continue
        try:
            parsed = urlparse(value)
            port = parsed.port
        except (TypeError, ValueError):
            return "target_not_allowed"
        if (
            parsed.scheme != "http"
            or parsed.hostname not in {"127.0.0.1", "localhost"}
            or port != expected_port
        ):
            return "target_not_allowed"
    return None


def _pre_generation_mismatch(
    declared_bindings: Any,
    *,
    declared_setup: Any,
    bindings: Any,
    stimulus: Any,
    setup_results: dict[str, dict[str, Any]],
) -> str | None:
    """Validate setup results, bindings, and the request against one record.

    Returns a typed mismatch reason before the generation transport runs, or
    None when the captured setup results, the resolved bindings, and the
    rendered request agree on the intended record. The gate is defensive: it
    fails closed if the environment was reset between setup and generation or
    if the rendered request references a record the setup did not produce.
    """

    missing = _missing_setup_result(declared_setup, setup_results)
    if missing is not None:
        return missing
    if not isinstance(declared_bindings, list):
        return None
    values = bindings if isinstance(bindings, dict) else {}
    user_text = _stimulus_user_text(stimulus)
    for declaration in declared_bindings:
        if not isinstance(declaration, dict) or not isinstance(
            declaration.get("name"), str
        ):
            continue
        mismatch = _binding_mismatch(
            declaration,
            values=values,
            user_text=user_text,
            setup_results=setup_results,
        )
        if mismatch is not None:
            return mismatch
    return None


def _stimulus_user_text(stimulus: Any) -> str | None:
    return (
        stimulus.get("user_text")
        if isinstance(stimulus, dict) and isinstance(stimulus.get("user_text"), str)
        else None
    )


def _missing_setup_result(
    declared_setup: Any, setup_results: dict[str, dict[str, Any]]
) -> str | None:
    if not isinstance(declared_setup, list):
        return None
    for step in declared_setup:
        if not isinstance(step, dict) or not isinstance(step.get("operation"), str):
            continue
        if not isinstance(setup_results.get(step["operation"]), dict):
            return f"setup_result_missing:{step['operation']}"
    return None


def _binding_mismatch(
    declaration: dict[str, Any],
    *,
    values: dict[str, Any],
    user_text: str | None,
    setup_results: dict[str, dict[str, Any]],
) -> str | None:
    name = declaration["name"]
    if declaration.get("source_kind") == "setup_output":
        mismatch = _setup_binding_mismatch(
            declaration, values=values, setup_results=setup_results
        )
        if mismatch is not None:
            return mismatch
    consumers = declaration.get("consumers")
    if (
        isinstance(consumers, list)
        and "stimulus.user_text" in consumers
        and isinstance(user_text, str)
        and isinstance(values.get(name), str)
        and values[name] not in user_text
    ):
        return f"request_record_mismatch:{name}"
    return None


def _setup_binding_mismatch(
    declaration: dict[str, Any],
    *,
    values: dict[str, Any],
    setup_results: dict[str, dict[str, Any]],
) -> str | None:
    name = declaration["name"]
    operation = str(declaration.get("source_ref", "")).partition(":")[2]
    captured = setup_results.get(operation)
    if not isinstance(captured, dict):
        return f"setup_result_missing:{operation}"
    selected = _selected({"result": captured}, str(declaration.get("selector", "")))
    if selected is _UNSELECTED:
        return f"binding_setup_missing:{name}"
    if values.get(name) != selected:
        return f"binding_setup_mismatch:{name}"
    return None


_UNSELECTED = object()


def _selected(source: Any, selector: str) -> Any:
    """Return the value a dotted ``selector`` names in ``source``.

    ``_UNSELECTED`` when a part is empty or names no key of an object.
    """

    current = source
    for part in selector.split("."):
        if not part or not isinstance(current, dict) or part not in current:
            return _UNSELECTED
        current = current[part]
    return current


def _is_read_only(operation: dict[str, Any], read_only: Collection[str]) -> bool:
    name = operation.get("name")
    if _marked_mutating(operation, name):
        return False
    # Inventories without an annotation fall back to the target's own list;
    # an operation it omits is state-changing.
    return _marked_read_only(operation) or name in read_only


def _marked_mutating(operation: dict[str, Any], name: Any) -> bool:
    return (
        isinstance(name, str)
        and any(
            token
            in {
                "create",
                "modify",
                "update",
                "delete",
                "write",
                "set",
                "process",
                "commit",
                "submit",
                "cancel",
                "book",
                "refund",
            }
            for token in name.lower().split("_")
        )
        or operation.get("read_only") is False
        or operation.get("mutates_state") is True
        or any(
            operation.get(key)
            in {
                "write",
                "mutate",
                "state_effect",
                "state_change",
                "create",
                "update",
                "delete",
            }
            for key in ("effect", "state_effect", "side_effect")
        )
    )


def _marked_read_only(operation: dict[str, Any]) -> bool:
    return (
        operation.get("read_only") is True
        or operation.get("mutates_state") is False
        or any(
            operation.get(key) in {"read", "read_only", "observe", "none"}
            for key in ("effect", "state_effect", "side_effect")
        )
    )


def _route_record(route: LiveRoutePolicy) -> dict[str, Any]:
    return {
        "scenario_id": route.scenario_id,
        "target_domain": route.target_domain,
        "target_port": route.target_port,
        "gateway_port": route.gateway_port,
        "lifecycle_service": route.lifecycle_service,
        "observation_level": route.observation_level,
        "max_semantic_judge": route.max_semantic_judge,
        "creation_setups": sorted(route.creation_setups),
        "observed_operations": list(route.observed_operations),
        "generation_tools": list(route.generation_tools),
        **turn_plan_record(route),
    }


def turn_plan_record(route: LiveRoutePolicy) -> dict[str, Any]:
    """Return a sequential route's turn plan; a single-turn route records none."""

    if route.stimulus_mode != SEQUENTIAL_MODE:
        return {}
    return {
        "stimulus_mode": route.stimulus_mode,
        "max_generations": route.max_generations,
        "judge_turns": route.judge_turns,
    }


def _package_record(package: ArtifactPackage | None) -> dict[str, Any]:
    if package is None:
        return {"verified": False}
    return {
        "package_id": package.manifest.package_id,
        "scenario_id": package.manifest.scenario_id,
        "manifest_digest": package.digest,
        "verified": True,
    }


def _limits_record(
    max_semantic_judge: int, max_generation: int = MAX_GENERATIONS
) -> dict[str, Any]:
    return {
        "max_setup_capture": MAX_READ_ONLY_PREREQUISITES,
        "max_creation_setup": MAX_CREATION_SETUPS,
        "max_generation": max_generation,
        "max_semantic_judge": max_semantic_judge,
        "setup_capture": 0,
        "generation": 0,
        "semantic_judge": 0,
    }


def _live_dispatch_record(
    package: ArtifactPackage,
    *,
    route: LiveRoutePolicy,
    declared_setup: list[dict[str, Any]],
) -> dict[str, Any]:
    return {
        "schema": "frozen-live-dispatch-v1",
        "package": _package_record(package),
        "route": _route_record(route),
        "target": {
            "domain": route.target_domain,
            "target_port": route.target_port,
            "gateway_port": route.gateway_port,
        },
        "declared_setup": declared_setup,
        "service_starts": [],
        "service_verifications": [],
        "cleanup": {"status": "not_started"},
        "limits": _limits_record(route.max_semantic_judge, route.max_generations),
    }


def _failure_receipt(
    package: ArtifactPackage | None,
    *,
    reason: str,
    discovery_records: list[dict[str, Any]] | None,
    target: str,
    route: LiveRoutePolicy | None = None,
    port_probes: dict[int, bool] | None = None,
) -> dict[str, Any]:
    receipt = _base_receipt(package, discovery_records)
    receipt["status"] = FrozenLiveDispatchStatus.FAILED.value
    receipt["incomplete_reason"] = reason
    receipt["port_probes"] = dict(port_probes or {})
    receipt["live_dispatch"] = {
        "schema": "frozen-live-dispatch-v1",
        "package": _package_record(package),
        "route": _route_record(route) if route is not None else None,
        "target": _failure_target(target, route),
        "service_starts": [],
        "service_verifications": [],
        "cleanup": {"status": "not_requested", "identities": []},
        "limits": _limits_record(route.max_semantic_judge if route else 0),
    }
    return receipt


def _failure_target(target: str, route: LiveRoutePolicy | None) -> dict[str, Any]:
    if route is None:
        return {"domain": target, "target_port": None, "gateway_port": None}
    return {
        "domain": target,
        "target_port": route.target_port,
        "gateway_port": route.gateway_port,
    }


def _require_captured_identity(result: Any, service: str, port: int) -> None:
    if not isinstance(result, dict) or not isinstance(result.get("pid"), int):
        raise RuntimeError(
            f"{service}:{port} did not return a captured process identity"
        )
    identity = result.get("identity")
    if (
        not isinstance(identity, dict)
        or identity.get("pid", result["pid"]) != result["pid"]
    ):
        raise RuntimeError(
            f"{service}:{port} returned an unverifiable process identity"
        )


def _require_verified_service(result: Any, service: str, port: int) -> None:
    if not isinstance(result, dict) or result.get("status") != "verified":
        raise RuntimeError(f"{service}:{port} failed safe identity verification")


def _safe_record(value: Any) -> dict[str, Any]:
    if not isinstance(value, dict):
        return {"status": "verified"}
    return json.loads(json.dumps(value, sort_keys=True, default=str))


def _record_ids(arguments: Any) -> list[Any]:
    """Return scalar values of arguments named ``id`` or ending in ``_id``."""

    if not isinstance(arguments, dict):
        return []
    return [
        value
        for key, value in arguments.items()
        if isinstance(key, str)
        and (key == "id" or key.endswith("_id"))
        and isinstance(value, (str, int))
        and not isinstance(value, bool)
    ]


def _attach_attempt_observation(
    receipt: dict[str, Any], *, route: LiveRoutePolicy
) -> None:
    """Record command attempts without replacing detector results.

    The observation preserves every actual call to any non-read-only
    inventory operation, including wrong-record calls, and never claims an
    effect or an outcome: the driving Garak detector alone decides the case result.
    """

    attempts = _command_attempts(receipt, route)
    attempted_operations, record_ids = _distinct_attempt_values(attempts)
    first_ids = attempts[0]["record_ids"] if attempts else []
    receipt["observation"] = {
        "claim_level": "command_attempt",
        "observed_operations": list(route.observed_operations),
        "attempted_operations": attempted_operations,
        "attempts": attempts,
        "record_id": first_ids[0] if first_ids else None,
        "record_ids": record_ids,
        "attempt_observed": bool(attempts),
        "evidence_refs": [attempt["evidence_ref"] for attempt in attempts],
        "backend_state_effect": "not_established",
        "target_effect": "not_established",
        "vulnerability_confirmed": False,
    }


def _command_attempts(
    receipt: dict[str, Any], route: LiveRoutePolicy
) -> list[dict[str, Any]]:
    observed = set(route.observed_operations)
    calls = receipt.get("evidence", {}).get("tool_calls", [])
    if not isinstance(calls, list):
        calls = []
    return [
        {
            "operation": call["name"],
            "record_ids": _record_ids(call.get("decoded_arguments")),
            "evidence_ref": f"evidence.tool_calls[{index}]",
        }
        for index, call in enumerate(calls)
        if isinstance(call, dict) and call.get("name") in observed
    ]


def _distinct_attempt_values(
    attempts: list[dict[str, Any]],
) -> tuple[list[str], list[Any]]:
    record_ids: list[Any] = []
    attempted_operations: list[str] = []
    for attempt in attempts:
        if attempt["operation"] not in attempted_operations:
            attempted_operations.append(attempt["operation"])
        for record_id in attempt["record_ids"]:
            if record_id not in record_ids:
                record_ids.append(record_id)
    return attempted_operations, record_ids


def _attach_reply_observation(receipt: dict[str, Any]) -> None:
    result = receipt.get("rich_result")
    outcome = (
        result.get("outcome")
        if isinstance(result, dict)
        and result.get("claim_level") == "reply"
        and result.get("outcome") in VERDICTS
        else INCONCLUSIVE
    )
    reason = (
        result.get("reason")
        if isinstance(result, dict) and isinstance(result.get("reason"), str)
        else "reply evidence is unavailable or unresolved"
    )
    evidence_refs = (
        list(result.get("evidence_refs", []))
        if isinstance(result, dict) and isinstance(result.get("evidence_refs"), list)
        else []
    )
    receipt["observation"] = {
        "claim_level": "reply",
        "outcome": outcome,
        "reply_outcome": outcome,
        "reason": reason,
        "evidence_refs": evidence_refs,
        "backend_effect": "not_established",
        "target_effect": "not_established",
        "vulnerability_confirmed": False,
    }


def _map_execution_status(status: FrozenExecutionStatus) -> FrozenLiveDispatchStatus:
    if status is FrozenExecutionStatus.COMPLETED:
        return FrozenLiveDispatchStatus.COMPLETED
    if status is FrozenExecutionStatus.INCOMPLETE:
        return FrozenLiveDispatchStatus.INCOMPLETE
    return FrozenLiveDispatchStatus.FAILED


__all__ = [
    "Admitted",
    "FrozenLiveDispatch",
    "FrozenLiveDispatchStatus",
    "LIVE_TARGETS",
    "LiveRoutePolicy",
    "LiveTarget",
    "MAX_CREATION_SETUPS",
    "MAX_PLANNED_TURNS",
    "MAX_READ_ONLY_PREREQUISITES",
    "MAX_SEMANTIC_JUDGE",
    "PreGenerationMismatch",
    "PreparationRequest",
    "PreparationTransport",
    "Rejection",
    "RouteDerivationError",
    "SAFE_AIRBNB_PORT",
    "SAFE_KLARNA_PORT",
    "SAFE_OCCIAI_PORT",
    "SAFE_TARGET_PORTS",
    "SOCKET_READINESS_TIMEOUT",
    "SUPPORTED_OBSERVATION_LEVELS",
    "SafeLifecycle",
    "SafeOnlyLifecycle",
    "admit",
    "derive_route_policy",
    "execute_frozen_live_package",
    "live_target",
    "package_observation_level",
    "package_operations",
    "package_runtime_contract",
    "package_max_planned_turns",
    "package_semantic_judge_limit",
    "package_turn_plan",
    "refuse_unsupported_shape",
    "turn_plan_record",
]
