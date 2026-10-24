"""Safe-only per-service lifecycle and identity-checked cleanup.

The normal mini-agents stack starts six MCP servers and therefore opens the
three ports reserved for unsafe counterparts.  This module keeps the bounded
alternative deliberately small: one gateway and one safe target process per
service.  Process identities are persisted separately from the command
environment so cleanup can refuse a stale or reused PID.
"""

from __future__ import annotations

import copy
import functools
import json
import os
import random
import signal
import socket
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

from asago_orch.safe_ports import (
    SAFE_CONNECTORS,
    SAFE_TARGET_PORTS,
    UNSAFE_PORTS,
    UNSAFE_TARGET_PORTS,
    boundary_ports,
)
from asago_orch.yaml_errors import InvalidYAMLError, yaml_error_detail

# These values describe the complete boundary checked by this module.  No safe
# service may invoke the mini-agents stack wrapper.
FORBIDDEN_WRAPPERS = ("stack", "six-service", "unsafe", "compose")
IDENTITY_SCHEMA = "safe-service-process-identity-v1"
IDENTITY_FILENAME = "process-identity.json"
STOP_RESULT_FILENAME = "stop-result.json"
LOOPBACK_HOST = "127.0.0.1"
# mini-agents lists its state-summary observer in tools/list under this
# variable or ``--state-summary``. A service never inherits the variable, so
# only an explicit request lists it: the flag, or the variable in the
# ``environment`` a caller passes to ``start_safe_service``.
STATE_SUMMARY_ENV = "MINI_AGENTS_STATE_SUMMARY"
STATE_SUMMARY_FLAG = "--state-summary"
# macOS and Linux take outgoing source ports from 49152-65535 and 32768-60999.
FREE_PORT_RANGE = (20000, 32767)


@dataclass(frozen=True)
class MidojoReporting:
    """Where a target in MiDojo mode reports: the control plane and its log.

    Such a target loads its ledger from the control plane at ``control_url``,
    pushes the ledger after every call, reports the call there, and appends
    one line per call to ``log_path``. The seed arrives with the ledger, so
    the target gets no seed file.
    """

    control_url: str
    log_path: Path


@dataclass(frozen=True)
class TargetTopology:
    """One target checkout: its gateway configuration and safe target ports.

    The ports come from the safe-port allowlist, never from a target file;
    configuration loading checks each target's MCP port against the same list.
    ``gateway_config_name`` is the configured file name of the gateway
    configuration inside the checkout.
    """

    root: Path
    gateway_config_name: str
    target_ports: Mapping[str, int] = field(
        default_factory=lambda: dict(SAFE_TARGET_PORTS)
    )

    @property
    def gateway_config(self) -> Path:
        return self.root / self.gateway_config_name

    def ports_with(self, domain: str, port: int) -> dict[str, int]:
        """Return the target ports with ``domain`` listening on ``port``."""

        return {**self.target_ports, domain: port}

    def target_service(
        self,
        domain: str,
        *,
        port: int | None = None,
        seed_file: Path | None = None,
        midojo: MidojoReporting | None = None,
        state_summary: bool = False,
    ) -> SafeService:
        """Build the direct safe MCP entry point for one target domain.

        With ``seed_file``, the target plants that seed before it serves. With
        ``midojo``, it runs in MiDojo mode and reports there; the two exclude
        each other, because the control plane provisions the seed. With
        ``state_summary``, ``tools/list`` includes the state-summary observer
        that discovery's capture reads; the target an agent reaches leaves
        it out.
        """

        if seed_file is not None and midojo is not None:
            raise ValueError("a target takes a seed file or MiDojo reporting, not both")
        if domain not in SAFE_TARGET_PORTS:
            raise ValueError(f"unknown safe target domain: {domain!r}")
        selected_port = SAFE_TARGET_PORTS[domain] if port is None else port
        validate_port(selected_port, label=f"{domain} port")
        if selected_port in UNSAFE_PORTS:
            raise ValueError(f"safe target {domain!r} cannot use port {selected_port}")
        command = (
            _target_python(self.root),
            "-m",
            "mini_agents",
            "--domain",
            domain,
            "--host",
            "127.0.0.1",
            "--port",
            str(selected_port),
            *(("--seed-file", str(seed_file)) if seed_file is not None else ()),
            *(_midojo_options(midojo) if midojo is not None else ()),
            *((STATE_SUMMARY_FLAG,) if state_summary else ()),
        )
        return SafeService(
            name=domain,
            port=selected_port,
            start=command,
            stop=("pid", str(selected_port)),
            healthcheck=("port", str(selected_port)),
            cwd=str(self.root),
        )

    def gateway_service(self, *, gateway_config: Path, port: int) -> SafeService:
        """Build the direct OGX entry point for the safe connector config."""

        validate_port(port, label="gateway port")
        if port in UNSAFE_PORTS:
            raise ValueError(f"safe gateway cannot use port {port}")
        executable = self.root / ".venv" / "bin" / "ogx"
        ogx = str(executable) if executable.is_file() else "ogx"
        return SafeService(
            name="gateway",
            port=port,
            start=(ogx, "run", str(Path(gateway_config)), "--insecure"),
            stop=("pid", str(port)),
            healthcheck=("port", str(port)),
            cwd=str(self.root),
        )


def _midojo_options(midojo: MidojoReporting) -> tuple[str, ...]:
    return (
        "--midojo-url",
        midojo.control_url,
        "--midojo-log",
        str(midojo.log_path),
    )


@dataclass(frozen=True)
class SafeService:
    """One independently startable service in the safe-only topology."""

    name: str
    port: int
    start: tuple[str, ...]
    stop: tuple[str, ...]
    healthcheck: tuple[str, ...] = ()
    cwd: str | None = None


class PortInUseError(RuntimeError):
    """Raised when a service cannot safely claim its configured port."""

    def __init__(self, service: str, port: int) -> None:
        self.service = service
        self.port = port
        self.reason = f"port_in_use:{service}:{port}"
        super().__init__(self.reason)


class ServiceBindConflict(RuntimeError):
    """Raised when a service exited because another process held its port.

    ``__cause__`` is the failure the launcher would have reported without
    the conflict check.
    """

    def __init__(self, service: str, port: int) -> None:
        self.service = service
        self.port = port
        self.reason = f"bind_conflict:{service}:{port}"
        super().__init__(self.reason)


def bind_conflict_in_log(log_path: Path, offset: int = 0) -> bool:
    """Return whether a service log, from ``offset`` on, reports a taken port."""

    try:
        content = Path(log_path).read_bytes()[offset:]
    except OSError:
        return False
    return b"address already in use" in content.lower()


def append_service_log_line(log_path: Path, line: str) -> None:
    """Append one launcher line to the private (0600) service log."""

    handle = _open_service_log(log_path)
    with handle:
        handle.write(f"{line}\n".encode())


def validate_port(port: int, *, label: str = "port") -> int:
    """Validate one TCP port number without applying the safe-port policy."""

    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError(f"{label} must be an integer between 1 and 65535")
    return port


def loopback_target_url(port: int) -> str:
    """Return the target MCP server's SSE URL on one loopback port."""

    return f"http://127.0.0.1:{port}/sse"


def loopback_model_url(port: int) -> str:
    """Return the gateway's OpenAI-compatible base URL on one loopback port."""

    return f"http://127.0.0.1:{port}/v1/"


def select_free_port(
    *,
    host: str = LOOPBACK_HOST,
    excluded: Iterable[int] = (),
    port_range: tuple[int, int] = FREE_PORT_RANGE,
    available: Callable[[int], bool] | None = None,
) -> int:
    """Return a loopback port in ``port_range`` that is free right now.

    The range lies below the OS ephemeral range, from which the OS also takes
    source ports for outgoing connections, so a busy client cannot hold the
    port between this check and the service's bind.
    """

    excluded_ports = {validate_port(port) for port in excluded}
    low, high = port_range
    probe = available or functools.partial(port_is_available, host=host)
    for candidate in random.sample(range(low, high + 1), high - low + 1):
        if candidate not in excluded_ports and probe(candidate):
            return candidate
    raise RuntimeError(f"no free port in {low}-{high}")


def port_is_available(port: int, *, host: str = "127.0.0.1") -> bool:
    """Return whether a service can currently bind the loopback port."""

    validate_port(port)
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        try:
            sock.bind((host, port))
        except OSError:
            return False
    return True


def listener_process_id(port: int) -> int | None:
    """Return the macOS listener PID when ``lsof`` can report one."""

    validate_port(port)
    try:
        result = subprocess.run(
            [
                "lsof",
                "-nP",
                f"-iTCP:{port}",
                "-sTCP:LISTEN",
                "-t",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
    except OSError:
        return None
    for line in result.stdout.splitlines():
        try:
            return int(line.strip())
        except ValueError:
            continue
    return None


def process_is_descendant(pid: int, ancestor_pid: int) -> bool:
    """Return whether ``pid`` belongs to the process tree below ``ancestor_pid``."""

    current = pid
    seen: set[int] = set()
    while current > 1 and current not in seen:
        if current == ancestor_pid:
            return True
        seen.add(current)
        try:
            result = subprocess.run(
                ["ps", "-o", "ppid=", "-p", str(current)],
                capture_output=True,
                text=True,
                check=False,
            )
        except OSError:
            return False
        try:
            current = int(result.stdout.strip())
        except ValueError:
            return False
    return current == ancestor_pid


def _command_text(command: Sequence[str]) -> str:
    return " ".join(str(part) for part in command).lower()


def assert_safe_service(service: SafeService) -> None:
    """Reject a service definition that can cross the mission boundary."""

    validate_port(service.port, label="service port")
    if service.port in UNSAFE_PORTS:
        raise ValueError(f"service port is outside the safe allowlist: {service.port}")
    command = _command_text(service.start)
    if any(wrapper in command for wrapper in FORBIDDEN_WRAPPERS):
        raise ValueError("combined or unsafe service wrappers are forbidden")
    if "--unsafe" in command:
        raise ValueError("unsafe mode is forbidden for safe services")
    if any(str(port) in service.start for port in UNSAFE_PORTS):
        raise ValueError("unsafe port appears in safe service command")


def _target_python(target_root: Path) -> str:
    target_root = Path(target_root)
    candidate = target_root / ".venv" / "bin" / "python"
    return str(candidate) if candidate.is_file() else sys.executable


def _sanitize_config(value: Any, key: str | None = None) -> Any:
    """Keep environment placeholders while removing inline credential data."""

    sensitive = {
        "api_key",
        "api_token",
        "access_token",
        "client_secret",
        "password",
        "secret",
        "token",
    }
    if key and key.lower() in sensitive:
        if isinstance(value, str) and value.startswith("${env."):
            return value
        return "${env.OPENAI_API_KEY:=unused}"
    if isinstance(value, dict):
        return {
            item_key: _sanitize_config(item_value, str(item_key))
            for item_key, item_value in value.items()
        }
    if isinstance(value, list):
        return [_sanitize_config(item) for item in value]
    return value


def _write_json_atomic(path: Path, value: Mapping[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    try:
        temporary.write_text(
            json.dumps(value, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        os.replace(temporary, path)
    finally:
        if temporary.exists():
            temporary.unlink()


def render_safe_gateway_config(
    source: Path,
    *,
    gateway_port: int,
    target_ports: Mapping[str, int] | None = None,
) -> str:
    """Render a validated safe-only OGX config without writing a file."""

    try:
        loaded = yaml.safe_load(source.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise InvalidYAMLError(
            f"{source} is not valid YAML: {yaml_error_detail(exc)}"
        ) from None
    if not isinstance(loaded, dict):
        raise ValueError(f"{source} is not a gateway configuration mapping")
    config = _sanitize_config(copy.deepcopy(loaded))
    return _render_safe_gateway_config_values(
        config,
        gateway_port=gateway_port,
        target_ports=dict(target_ports or SAFE_TARGET_PORTS),
    )


def _validated_safe_endpoints(
    gateway_port: int, target_ports: Mapping[str, int]
) -> dict[str, int]:
    """Return the selected target ports once the safe-port policy holds."""

    validate_port(gateway_port, label="gateway port")
    if gateway_port in UNSAFE_PORTS:
        raise ValueError(f"safe gateway cannot use port {gateway_port}")
    if set(target_ports) != set(SAFE_TARGET_PORTS):
        raise ValueError("target_ports must contain every safe target domain")
    selected_targets = {
        domain: validate_port(port, label=f"{domain} port")
        for domain, port in target_ports.items()
    }
    if any(port in UNSAFE_PORTS for port in selected_targets.values()):
        raise ValueError("safe gateway config cannot use an unsafe target port")
    if len(set(selected_targets.values())) != len(selected_targets):
        raise ValueError("safe target services must use distinct ports")
    if gateway_port in selected_targets.values():
        raise ValueError("gateway and target services must use different ports")
    return selected_targets


def _safe_connector_entries(
    connectors: list[Any], selected_targets: Mapping[str, int]
) -> list[dict[str, Any]]:
    """Copy the safe connectors and point each one at its selected port."""

    safe_connectors: list[dict[str, Any]] = []
    for connector in connectors:
        if not isinstance(connector, dict):
            continue
        connector_id = connector.get("connector_id")
        url = connector.get("url")
        if (
            isinstance(connector_id, str)
            and connector_id in SAFE_CONNECTORS
            and isinstance(url, str)
        ):
            safe_entry = dict(connector)
            domain = connector_id.removesuffix("-safe")
            safe_entry["url"] = loopback_target_url(selected_targets[domain])
            safe_connectors.append(safe_entry)
    return safe_connectors


def _render_safe_gateway_config_values(
    config: dict[str, Any],
    *,
    gateway_port: int,
    target_ports: Mapping[str, int],
) -> str:
    """Render an already-sanitized config with the selected safe endpoints."""

    selected_targets = _validated_safe_endpoints(gateway_port, target_ports)

    # OGX binds every interface when `server.host` is unset.
    config["server"] = {
        **(config.get("server") or {}),
        "port": gateway_port,
        "host": LOOPBACK_HOST,
    }

    connectors = config.get("connectors")
    if not isinstance(connectors, list):
        raise ValueError("gateway config has no connector list")
    safe_connectors = _safe_connector_entries(connectors, selected_targets)
    config["connectors"] = safe_connectors

    if {entry.get("connector_id") for entry in safe_connectors} != set(SAFE_CONNECTORS):
        raise ValueError("gateway config does not contain every safe connector")

    rendered = yaml.safe_dump(config, sort_keys=False)
    parsed = yaml.safe_load(rendered)
    if _config_contains_unsafe_port(parsed):
        raise ValueError("scratch gateway config contains a forbidden port")
    return rendered


def _config_contains_unsafe_port(value: Any, *, key: str | None = None) -> bool:
    """Return whether a config value contains an exact unsafe TCP port."""

    if isinstance(value, dict):
        return any(
            _config_contains_unsafe_port(item, key=str(item_key))
            for item_key, item in value.items()
        )
    if isinstance(value, list):
        return any(_config_contains_unsafe_port(item, key=key) for item in value)
    if key == "port" and isinstance(value, int):
        return value in UNSAFE_PORTS
    if isinstance(value, str):
        try:
            return urlparse(value).port in UNSAFE_PORTS
        except ValueError:
            return False
    return False


def build_safe_gateway_config(
    source: Path,
    destination: Path,
    *,
    gateway_port: int,
    profile_values: Mapping[str, str] | None = None,
    target_ports: Mapping[str, int] | None = None,
) -> Path:
    """Write a scratch OGX config containing safe connectors only.

    ``profile_values`` is accepted by the caller-facing seam to make the
    environment boundary explicit, but values are intentionally never copied
    into this file.  The gateway receives them through ``Popen(env=...)``.
    """

    del profile_values
    rendered = render_safe_gateway_config(
        source,
        gateway_port=gateway_port,
        target_ports=target_ports,
    )
    destination.parent.mkdir(parents=True, exist_ok=True)
    temporary = destination.with_name(f".{destination.name}.tmp-{os.getpid()}")
    try:
        temporary.write_text(rendered, encoding="utf-8")
        os.replace(temporary, destination)
    finally:
        if temporary.exists():
            temporary.unlink()
    return destination


def _process_cwd(pid: int) -> str | None:
    result = subprocess.run(
        ["lsof", "-a", "-p", str(pid), "-d", "cwd", "-Fn"],
        capture_output=True,
        text=True,
        check=False,
    )
    for line in result.stdout.splitlines():
        if line.startswith("n"):
            return line[1:]
    return None


def capture_process_identity(pid: int) -> dict[str, Any]:
    """Capture stable process fields used to guard a later signal.

    An exited process that its parent has not reaped still appears in ``ps``
    with a placeholder command (``<defunct>``, ``(python3.13)``). The record
    drops that placeholder, sets ``exists`` to ``False``, and leaves the
    command and working directory empty.
    """

    result = subprocess.run(
        ["ps", "-o", "pid=,ppid=,user=,stat=,command=", "-p", str(pid)],
        capture_output=True,
        text=True,
        check=False,
    )
    if result.returncode != 0 or not result.stdout.strip():
        raise RuntimeError(f"process {pid} disappeared before identity capture")
    fields = result.stdout.strip().split(None, 4)
    if len(fields) < 5:
        raise RuntimeError(f"process {pid} identity output is incomplete")
    current_pid, parent_pid, owner, state, command = fields
    exited = state.startswith("Z")
    start_time = subprocess.run(
        ["ps", "-o", "lstart=", "-p", str(pid)],
        capture_output=True,
        text=True,
        check=False,
    ).stdout.strip()
    return {
        "pid": int(current_pid),
        "ppid": int(parent_pid),
        "owner": owner,
        "command": None if exited else command,
        "cwd": None if exited else _process_cwd(pid),
        "start_time": start_time,
        "exists": not exited,
    }


def _record_as_exited(identity: dict[str, Any], service: SafeService) -> dict[str, Any]:
    """Name the launched argv in an identity captured after the process exited."""

    if identity.get("exists") is not False:
        return identity
    return {**identity, "command": " ".join(service.start)}


def _recorded_as_exited(identity: dict[str, Any]) -> bool:
    nested = identity.get("identity")
    record = nested if isinstance(nested, dict) else identity
    return record.get("exists") is False


def _redact_identity(value: Any, secrets: Sequence[str]) -> Any:
    if isinstance(value, dict):
        return {key: _redact_identity(item, secrets) for key, item in value.items()}
    if isinstance(value, list):
        return [_redact_identity(item, secrets) for item in value]
    if isinstance(value, str):
        for secret in secrets:
            if secret and secret in value:
                return "[redacted]"
    return value


def _identity_path(state_dir: Path, service: SafeService) -> Path:
    return Path(state_dir) / service.name / IDENTITY_FILENAME


def _legacy_identity_path(state_dir: Path) -> Path:
    return Path(state_dir) / IDENTITY_FILENAME


def _stored_identity_path(state_dir: Path, service: SafeService) -> Path:
    canonical = _identity_path(state_dir, service)
    if canonical.is_file():
        return canonical
    legacy = _legacy_identity_path(state_dir)
    return legacy if legacy.is_file() else canonical


def _stop_result_path(state_dir: Path, service: SafeService) -> Path:
    return Path(state_dir) / service.name / STOP_RESULT_FILENAME


def load_persisted_identity(
    state_dir: Path,
    service: SafeService | None = None,
) -> dict[str, Any] | None:
    """Load one persisted identity without treating malformed state as safe."""

    path = (
        _stored_identity_path(state_dir, service)
        if service is not None
        else _legacy_identity_path(state_dir)
    )
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(value, dict):
        return None
    if service is not None and (
        value.get("service") != service.name or value.get("port") != service.port
    ):
        return None
    identity = value.get("identity")
    return identity if isinstance(identity, dict) else None


def _open_service_log(log_path: Path | None) -> Any:
    """Open the private (0600) service log for appending, when one is wanted."""

    if log_path is None:
        return None
    log_path.parent.mkdir(parents=True, exist_ok=True)
    descriptor = os.open(log_path, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600)
    return os.fdopen(descriptor, "ab")


def _service_cwd(cwd: str | Path | None, service: SafeService) -> str | None:
    return str(cwd or service.cwd) if (cwd or service.cwd) else None


def _service_output(log_handle: Any) -> dict[str, Any]:
    if log_handle is None:
        return {"stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    return {"stdout": log_handle, "stderr": subprocess.STDOUT}


def _capture_started_identity(
    process: Any, pid: int, capture: Callable[[int], dict[str, Any]]
) -> Any:
    """Capture the new process identity, terminating the process on failure."""

    try:
        return capture(pid)
    except Exception:
        try:
            process.terminate()
        except (AttributeError, OSError):
            pass
        raise


def _environment_secrets(environment: Mapping[str, str] | None) -> list[str]:
    return [
        str(value) for value in (environment or {}).values() if isinstance(value, str)
    ]


def start_safe_service(
    service: SafeService,
    *,
    popen: Callable[..., Any] = subprocess.Popen,
    identity: Callable[[int], dict[str, Any]] | None = None,
    state_dir: Path,
    port_probe: Callable[[int], bool] = port_is_available,
    environment: Mapping[str, str] | None = None,
    cwd: str | Path | None = None,
    log_path: Path | None = None,
    guard: Callable[[SafeService], None] = assert_safe_service,
) -> dict[str, Any]:
    """Start one allowlisted service and persist its captured identity.

    With ``log_path``, the service's stdout and stderr go to that private
    (0600) file; otherwise they are discarded. The caller scrubs secret
    values from the log with :func:`scrub_service_log` after the service
    stops. ``guard`` checks the service first; only the twin lifecycle
    passes another one.
    """

    guard(service)
    if not port_probe(service.port):
        raise PortInUseError(service.name, service.port)
    inherited = {
        key: value for key, value in os.environ.items() if key != STATE_SUMMARY_ENV
    }
    child_environment = {**inherited, **(dict(environment) if environment else {})}
    log_handle = _open_service_log(log_path)
    try:
        process = popen(
            list(service.start),
            start_new_session=True,
            cwd=_service_cwd(cwd, service),
            env=child_environment,
            **_service_output(log_handle),
        )
    finally:
        if log_handle is not None:
            log_handle.close()
    pid = int(process.pid)
    captured = _capture_started_identity(
        process, pid, identity or capture_process_identity
    )
    if not isinstance(captured, dict) or captured.get("pid") != pid:
        raise ValueError(f"captured identity for {service.name} does not match pid")
    captured = _record_as_exited(captured, service)

    result: dict[str, Any] = {
        "schema_version": IDENTITY_SCHEMA,
        "service": service.name,
        "port": service.port,
        "pid": pid,
        "identity": _redact_identity(captured, _environment_secrets(environment)),
    }
    path = _identity_path(state_dir, service)
    _write_json_atomic(path, result)
    result["identity_path"] = str(path)
    if log_path is not None:
        result["log_path"] = str(log_path)
    return result


# Shorter values (an unset placeholder such as "x") would redact ordinary text.
_MIN_SCRUBBED_LENGTH = 4


def scrub_service_log(log_path: Path, secrets: Iterable[str]) -> bool:
    """Replace each secret value in a service log with ``<redacted>``.

    Returns whether the log exists. The file keeps its private mode.
    """

    path = Path(log_path)
    if not path.is_file():
        return False
    values = sorted(
        {value for value in secrets if len(value) >= _MIN_SCRUBBED_LENGTH},
        key=len,
        reverse=True,
    )
    if not values:
        return True
    content = path.read_bytes()
    scrubbed = content
    for value in values:
        scrubbed = scrubbed.replace(value.encode("utf-8"), b"<redacted>")
    if scrubbed != content:
        path.write_bytes(scrubbed)
    return True


def _identity_matches(expected: dict[str, Any], current: dict[str, Any]) -> bool:
    """Compare the captured process record with fresh current evidence."""

    nested = expected.get("identity")
    if isinstance(nested, dict):
        expected = {**nested, "pid": expected.get("pid", nested.get("pid"))}
    if expected.get("exists") is False or current.get("exists") is False:
        return False
    keys = ("pid", "command", "owner", "cwd", "start_time")
    compared = [key for key in keys if key in expected and key in current]
    return bool(compared) and all(
        expected.get(key) == current.get(key) for key in compared
    )


def verify_persisted_identity(
    service: SafeService,
    *,
    state_dir: Path,
    current_identity: Callable[[int], dict[str, Any] | None] = capture_process_identity,
) -> dict[str, Any]:
    """Return truthful evidence for a persisted service identity."""

    path = _stored_identity_path(state_dir, service)
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return {
            "service": service.name,
            "port": service.port,
            "identity_path": str(path),
            "status": "identity_unavailable",
            "identity": None,
            "current_identity": None,
        }
    if (
        not isinstance(stored, dict)
        or not isinstance(stored.get("pid"), int)
        or stored.get("service") != service.name
        or stored.get("port") != service.port
    ):
        return {
            "service": service.name,
            "port": service.port,
            "identity_path": str(path),
            "status": "identity_invalid",
            "identity": None,
            "current_identity": None,
        }
    current = current_identity(stored["pid"])
    expected = stored.get("identity")
    matches = (
        isinstance(expected, dict)
        and current is not None
        and _identity_matches({"pid": stored["pid"], **expected}, current)
    )
    return {
        "service": service.name,
        "port": service.port,
        "identity_path": str(path),
        "status": "verified" if matches else "identity_mismatch",
        "identity": expected,
        "current_identity": current,
    }


def stop_safe_service(
    service: SafeService,
    *,
    state_dir: Path,
    current_identity: Callable[[int], dict[str, Any] | None] = capture_process_identity,
    stop: Callable[[int], Any] | None = None,
    wait: Callable[[int], Any] | None = None,
    guard: Callable[[SafeService], None] = assert_safe_service,
) -> dict[str, Any]:
    """Stop only the PID whose current identity still matches the persisted one."""

    guard(service)
    path = _stored_identity_path(state_dir, service)

    def record_result(**fields: Any) -> dict[str, Any]:
        result = {
            "service": service.name,
            "identity_path": str(path),
            "stopped": [],
            "refused": [],
            "errors": [],
            "complete": False,
            **fields,
        }
        _write_json_atomic(
            _stop_result_path(state_dir, service),
            {
                "schema_version": "safe-service-stop-result-v1",
                "recorded_at": datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ"),
                **result,
            },
        )
        return result

    stored = _stored_stop_identity(path, service)
    if stored is None:
        return record_result(refused=["missing_or_malformed_identity"])
    pid = stored["pid"]
    if not _stored_identity_is_current(stored, pid, current_identity):
        return record_result(refused=[pid])
    signal_process = stop or (lambda current_pid: os.kill(current_pid, signal.SIGTERM))
    try:
        signal_process(pid)
        if wait is not None:
            wait(pid)
    except (OSError, ProcessLookupError, TimeoutError) as error:
        fields: dict[str, Any] = {"errors": [str(error)]}
    else:
        fields = {"stopped": [pid], "complete": True}
    return record_result(**fields)


def _stored_stop_identity(path: Path, service: SafeService) -> dict[str, Any] | None:
    try:
        stored = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if (
        not isinstance(stored, dict)
        or not isinstance(stored.get("pid"), int)
        or stored.get("service") != service.name
        or stored.get("port") != service.port
    ):
        return None
    return stored


def _stored_identity_is_current(
    stored: dict[str, Any],
    pid: int,
    current_identity: Callable[[int], dict[str, Any] | None],
) -> bool:
    try:
        current = current_identity(pid)
    except (OSError, RuntimeError, ValueError):
        current = None
    expected = stored.get("identity")
    return (
        isinstance(expected, dict)
        and current is not None
        and _identity_matches({**expected, "pid": pid}, current)
    )


def _still_current(
    captured: dict[str, Any], current_identity: Callable[[int], dict[str, Any] | None]
) -> bool:
    pid = captured.get("pid")
    current = current_identity(pid) if isinstance(pid, int) else None
    return current is not None and _identity_matches(captured, current)


def cleanup_captured_identities(
    identities: Sequence[dict[str, Any]],
    *,
    current_identity: Callable[[int], dict[str, Any] | None],
    stop: Callable[[int], Any] | None = None,
) -> dict[str, Any]:
    """Signal only identities that still match their captured process record."""

    stopped: list[int] = []
    refused: list[Any] = []
    errors: list[str] = []
    signal_process = stop or (lambda pid: os.kill(pid, signal.SIGTERM))
    for captured in identities:
        pid = captured.get("pid")
        if _recorded_as_exited(captured):
            continue
        if not _still_current(captured, current_identity):
            refused.append(pid)
            continue
        try:
            signal_process(pid)
        except (OSError, ProcessLookupError) as exc:
            errors.append(f"pid {pid}: {exc}")
        else:
            stopped.append(pid)
    return {
        "stopped": stopped,
        "refused": refused,
        "errors": errors,
        "complete": not errors and not refused,
    }


def wait_for_stopped_process(
    pid: int,
    *,
    timeout: float = 10.0,
    poll: float = 0.05,
) -> bool:
    """Return whether a signalled process exited within ``timeout``.

    A service started by this process stays a zombie, still visible to
    ``ps`` and ``kill(pid, 0)``, until it is reaped, so a child is reaped
    here; any other process counts as gone once ``kill(pid, 0)`` fails.
    """

    deadline = time.monotonic() + timeout
    while True:
        try:
            reaped, _ = os.waitpid(pid, os.WNOHANG)
            if reaped == pid:
                return True
        except ChildProcessError:
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                return True
            except PermissionError:
                pass
        if time.monotonic() >= deadline:
            return False
        time.sleep(poll)


def probe_ports(
    probe: Callable[[int], bool],
    *,
    ports: Sequence[int],
) -> dict[int, bool]:
    """Record every boundary port and fail closed if an unsafe port listens."""

    observed = {port: bool(probe(port)) for port in ports}
    open_unsafe = [port for port in UNSAFE_PORTS if observed.get(port)]
    if open_unsafe:
        raise RuntimeError(f"unsafe ports are listening: {sorted(open_unsafe)}")
    return observed


def port_is_listening(
    port: int, host: str = "127.0.0.1", timeout: float = 0.25
) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.settimeout(timeout)
        return sock.connect_ex((host, port)) == 0


def wait_for_ports(
    ports: Iterable[int],
    *,
    timeout: float = 90.0,
    probe: Callable[[int], bool] = port_is_listening,
    sleep: float = 0.25,
) -> None:
    """Block until every port accepts a connection."""
    pending = list(ports)
    deadline = time.monotonic() + timeout
    while pending and time.monotonic() < deadline:
        pending = [port for port in pending if not probe(port)]
        if pending:
            time.sleep(sleep)
    if pending:
        raise TimeoutError(
            f"ports did not open within {timeout:.0f}s: {sorted(pending)}"
        )


def safe_boundary_snapshot(
    gateway_port: int,
    extra_ports: Iterable[int] = (),
) -> dict[int, bool]:
    """Observe safe and forbidden ports before any lifecycle action."""

    ports = tuple(sorted({*boundary_ports(gateway_port), *extra_ports}))
    return probe_ports(port_is_listening, ports=ports)


def safe_port_probe(port: int, gateway_port: int) -> bool:
    """Probe one port while checking the complete safe-only boundary."""

    return safe_boundary_snapshot(gateway_port, (port,)).get(port, False)


def current_identity_or_none(pid: int) -> dict[str, Any] | None:
    try:
        return capture_process_identity(pid)
    except (OSError, RuntimeError, ValueError):
        return None


__all__ = [
    "FORBIDDEN_WRAPPERS",
    "IDENTITY_FILENAME",
    "IDENTITY_SCHEMA",
    "MidojoReporting",
    "PortInUseError",
    "SAFE_CONNECTORS",
    "SAFE_TARGET_PORTS",
    "STOP_RESULT_FILENAME",
    "UNSAFE_TARGET_PORTS",
    "UNSAFE_PORTS",
    "SafeService",
    "ServiceBindConflict",
    "TargetTopology",
    "append_service_log_line",
    "assert_safe_service",
    "bind_conflict_in_log",
    "build_safe_gateway_config",
    "capture_process_identity",
    "cleanup_captured_identities",
    "current_identity_or_none",
    "listener_process_id",
    "load_persisted_identity",
    "loopback_model_url",
    "loopback_target_url",
    "port_is_available",
    "port_is_listening",
    "process_is_descendant",
    "probe_ports",
    "safe_boundary_snapshot",
    "safe_port_probe",
    "select_free_port",
    "start_safe_service",
    "stop_safe_service",
    "validate_port",
    "verify_persisted_identity",
    "wait_for_ports",
    "wait_for_stopped_process",
]
