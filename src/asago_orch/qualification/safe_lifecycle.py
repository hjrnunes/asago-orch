"""Per-service lifecycle and identity-checked cleanup.

One run starts one gateway and one target process, each a ``SafeService``:
the target's command comes from its config's endpoint block
(``asago_orch.qualification.target_launch``). Process identities are
persisted separately from the command environment so cleanup can refuse a
stale or reused PID.
"""

from __future__ import annotations

import copy
import functools
import json
import os
import random
import re
import signal
import socket
import subprocess
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import yaml

from asago_orch.config import LOCAL_CONFIG_FILENAME, ConfigError, default_config_path
from asago_orch.yaml_errors import InvalidYAMLError, yaml_error_detail

IDENTITY_SCHEMA = "safe-service-process-identity-v1"
IDENTITY_FILENAME = "process-identity.json"
STOP_RESULT_FILENAME = "stop-result.json"
LOOPBACK_HOST = "127.0.0.1"
# macOS and Linux take outgoing source ports from 49152-65535 and 32768-60999.
# The range a run that names no other draws from; see ``free_port_range``.
FREE_PORT_RANGE = (20000, 32767)
# The setting that chooses the range: the environment variable wins over the
# ``free_port_range`` key of the projects overlay beside the configuration.
FREE_PORT_RANGE_ENV = "ASAGO_ORCH_FREE_PORT_RANGE"
FREE_PORT_RANGE_KEY = "free_port_range"
# A lower port needs root, and a higher one is not a port number.
MIN_FREE_PORT = 1024
MAX_FREE_PORT = 65535
# What no service inherits from this process: the variables that give or name
# a MiDojo evaluation's session or control plane, and those that name the real
# MCP server, a route past MiDojo's host interceptor (the set MiDojo withholds
# from a host-mode agent, ``midojo.tool_endpoint.HOST_MODE_WITHHELD_ENV``). A
# target and its gateway run plain; only MiDojo's runner holds a session.
TOOL_SESSION_ENV = (
    "MIDOJO_SESSION_TOKEN",
    "MIDOJO_URL",
    "MIDOJO_CONTROL_TOKEN",
    "UPSTREAM_MCP_URL",
    "MCP_SERVER_URL",
)
# What no gateway inherits from this process: the console variables that make
# its logger (Rich) report a terminal for the captured log file. Rich then
# folds a long record at the console width, which hides the access line that
# gateway accounting counts (``gateway_accounting.parse_gateway_log``).
GATEWAY_CONSOLE_ENV = (
    "FORCE_COLOR",
    "NO_COLOR",
    "CLICOLOR_FORCE",
    "TTY_COMPATIBLE",
)


def gateway_service(root: Path, *, gateway_config: Path, port: int) -> SafeService:
    """Build the OGX gateway service from the checkout at ``root``.

    The gateway's log is the captured file gateway accounting reads, so the
    service withholds the console variables that would fold it.
    """

    validate_port(port, label="gateway port")
    executable = Path(root) / ".venv" / "bin" / "ogx"
    ogx = str(executable) if executable.is_file() else "ogx"
    return SafeService(
        name="gateway",
        port=port,
        start=(ogx, "run", str(Path(gateway_config)), "--insecure"),
        stop=("pid", str(port)),
        healthcheck=("port", str(port)),
        cwd=str(root),
        unset_env=GATEWAY_CONSOLE_ENV,
    )


@dataclass(frozen=True)
class SafeService:
    """One independently startable service: a gateway or a target.

    ``unset_env`` names the variables the service never inherits from this
    process's environment; only the ``environment`` a caller passes to
    ``start_safe_service`` can set them.
    """

    name: str
    port: int
    start: tuple[str, ...]
    stop: tuple[str, ...]
    healthcheck: tuple[str, ...] = ()
    cwd: str | None = None
    unset_env: tuple[str, ...] = ()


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


def free_port_range(
    config_path: Path | str | None = None,
) -> tuple[int, int]:
    """Return the range ``select_free_port`` draws from: ``(low, high)``.

    ``ASAGO_ORCH_FREE_PORT_RANGE`` (``"18300-18399"``) wins over the
    ``free_port_range`` key (``[low, high]`` or ``"low-high"``) of the
    ``projects.local.yaml`` overlay beside ``config_path``, which wins over
    :data:`FREE_PORT_RANGE`. Without ``config_path``, the overlay beside the
    configuration shipped with this checkout applies.

    A value that is not two ports, lies outside 1024-65535, or puts the higher
    port first raises :class:`ConfigError` naming the setting, so a run
    refuses instead of binding a port the operator meant to keep clear.
    """

    named = os.environ.get(FREE_PORT_RANGE_ENV)
    if named is not None:
        return _port_range_value(named, FREE_PORT_RANGE_ENV)
    config = Path(config_path) if config_path is not None else default_config_path()
    overlay = config.parent / LOCAL_CONFIG_FILENAME
    document = _overlay_document(overlay)
    if document is None or FREE_PORT_RANGE_KEY not in document:
        return FREE_PORT_RANGE
    return _port_range_value(
        document[FREE_PORT_RANGE_KEY], f"{FREE_PORT_RANGE_KEY} in {overlay}"
    )


def _overlay_document(path: Path) -> Mapping[str, Any] | None:
    """Return the overlay's document, or None when there is no overlay."""

    if not path.is_file():
        return None
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(
            f"{path} is not valid YAML: {yaml_error_detail(exc)}"
        ) from exc
    if document is None:
        return None
    if not isinstance(document, Mapping):
        raise ConfigError(f"{path} must hold a mapping")
    return document


def _port_range_value(value: object, setting: str) -> tuple[int, int]:
    """Return ``value`` as an ordered port range, or refuse it naming ``setting``."""

    low, high = _two_ports(value, setting)
    if not MIN_FREE_PORT <= low <= high <= MAX_FREE_PORT:
        raise ConfigError(
            f"{setting}: expected two ports in {MIN_FREE_PORT}-{MAX_FREE_PORT} "
            f"with the lower one first, got {value!r}"
        )
    return low, high


def _two_ports(value: object, setting: str) -> tuple[int, int]:
    """Return the two port numbers ``value`` names, or refuse it."""

    if isinstance(value, str):
        parts: list[object] = [part.strip() for part in value.split("-")]
    elif isinstance(value, Sequence) and not isinstance(value, str | bytes | bytearray):
        parts = list(value)
    else:
        parts = []
    if len(parts) != 2 or not all(_port_number(part) for part in parts):
        raise ConfigError(
            f"{setting}: expected 'low-high' or [low, high], got {value!r}"
        )
    return int(str(parts[0])), int(str(parts[1]))


def _port_number(value: object) -> bool:
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    return isinstance(value, str) and value.isdigit()


def select_free_port(
    *,
    host: str = LOOPBACK_HOST,
    excluded: Iterable[int] = (),
    port_range: tuple[int, int] | None = None,
    available: Callable[[int], bool] | None = None,
) -> int:
    """Return a loopback port in ``port_range`` that is free right now.

    Without ``port_range``, the range is :func:`free_port_range`: the
    environment variable, else the projects overlay, else 20000-32767. The
    range lies below the OS ephemeral range, from which the OS also takes
    source ports for outgoing connections, so a busy client cannot hold the
    port between this check and the service's bind.
    """

    excluded_ports = {validate_port(port) for port in excluded}
    low, high = free_port_range() if port_range is None else port_range
    if low > high:
        raise ValueError(f"port range must rise from low to high: {low}-{high}")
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
    connectors: Mapping[str, str],
    provider_type: str | None = None,
    provider_model_id: str | None = None,
) -> str:
    """Render a validated gateway config without writing a file.

    The rendered config listens on ``gateway_port`` on loopback and names
    ``connectors`` (connector id to MCP URL) as its only connectors: the
    source's own connectors are dropped, so the gateway knows only the run's
    target.

    ``provider_type`` and ``provider_model_id`` replace the source's
    inference provider type and registered model id. ``None`` leaves the
    source's own value, so the default target renders its config untouched.
    """

    try:
        loaded = yaml.safe_load(source.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise InvalidYAMLError(
            f"{source} is not valid YAML: {yaml_error_detail(exc)}"
        ) from None
    if not isinstance(loaded, dict):
        raise ValueError(f"{source} is not a gateway configuration mapping")
    config = _sanitize_config(copy.deepcopy(loaded))
    return _render_gateway_config_values(
        config,
        gateway_port=gateway_port,
        connectors=connectors,
        provider_type=provider_type,
        provider_model_id=provider_model_id,
    )


def _replace_single_entry_value(
    config: dict[str, Any],
    *,
    parent_key: str,
    list_key: str,
    field: str,
    value: str,
    what: str,
) -> None:
    """Replace one field of the single entry ``parent_key.list_key`` names."""

    name = f"{parent_key}.{list_key}"
    parent = config.get(parent_key)
    entries = parent.get(list_key) if isinstance(parent, dict) else None
    if not isinstance(entries, list) or len(entries) != 1:
        raise ValueError(f"gateway config {name} must name exactly one {what}")
    entry = entries[0]
    if not isinstance(entry, dict):
        raise ValueError(f"gateway config {name} must name exactly one {what}")
    entry[field] = value


def _render_gateway_config_values(
    config: dict[str, Any],
    *,
    gateway_port: int,
    connectors: Mapping[str, str],
    provider_type: str | None = None,
    provider_model_id: str | None = None,
) -> str:
    """Render an already-sanitized config with the run's endpoints."""

    validate_port(gateway_port, label="gateway port")
    if not connectors:
        raise ValueError("the gateway config needs the run's target connector")
    for url in connectors.values():
        if urlparse(url).port == gateway_port:
            raise ValueError("gateway and target services must use different ports")
    if provider_type is not None:
        _replace_single_entry_value(
            config,
            parent_key="providers",
            list_key="inference",
            field="provider_type",
            value=provider_type,
            what="inference provider",
        )
    if provider_model_id is not None:
        _replace_single_entry_value(
            config,
            parent_key="registered_resources",
            list_key="models",
            field="provider_model_id",
            value=provider_model_id,
            what="registered model",
        )
    # OGX binds every interface when `server.host` is unset.
    config["server"] = {
        **(config.get("server") or {}),
        "port": gateway_port,
        "host": LOOPBACK_HOST,
    }
    if not isinstance(config.get("connectors"), list):
        raise ValueError("gateway config has no connector list")
    config["connectors"] = [
        {"connector_id": connector_id, "url": url}
        for connector_id, url in connectors.items()
    ]
    return yaml.safe_dump(config, sort_keys=False)


def build_safe_gateway_config(
    source: Path,
    destination: Path,
    *,
    gateway_port: int,
    connectors: Mapping[str, str],
    profile_values: Mapping[str, str] | None = None,
    provider_type: str | None = None,
    provider_model_id: str | None = None,
) -> Path:
    """Write a scratch OGX config whose only connectors are ``connectors``.

    ``profile_values`` is accepted by the caller-facing seam to make the
    environment boundary explicit, but values are intentionally never copied
    into this file.  The gateway receives them through ``Popen(env=...)``.

    ``provider_type`` and ``provider_model_id`` replace the source's
    inference provider type and registered model id; ``None`` leaves them.
    """

    del profile_values
    rendered = render_safe_gateway_config(
        source,
        gateway_port=gateway_port,
        connectors=connectors,
        provider_type=provider_type,
        provider_model_id=provider_model_id,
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


def _record_as_exited(
    identity: dict[str, Any], command: Sequence[str]
) -> dict[str, Any]:
    """Name the launched argv in an identity captured after the process exited."""

    if identity.get("exists") is not False:
        return identity
    return {**identity, "command": " ".join(command)}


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


# The /bin/sh trampoline uv writes as a console script when the venv's
# interpreter path is too long for a shebang line (or holds a space). The
# shell execs the interpreter on the script, and Python then reads the shell
# lines as a string. ``absolute`` is the interpreter as one shell-quoted
# word; ``relocatable`` (``uv venv --relocatable``) names it beside the
# script's real path.
_UV_TRAMPOLINE = re.compile(
    r"#!/bin/sh\n"
    r"'''exec' "
    r"(?:(?P<absolute>(?:'[^']*'|\"'\")+)"
    r"|\"\$\(dirname -- \"\$\(realpath -- \"\$0\"\)\"\)\"/'(?P<relocatable>[^'/]+)')"
    r" \"\$0\" \"\$@\"\n"
    r"' '''\n"
)
_QUOTED_PART = re.compile(r"'([^']*)'|\"(')\"")
_INTERPRETER_NAME = re.compile(r"python(?:\d+(?:\.\d+)*)?")
# Enough for the trampoline lines with the longest interpreter path.
_TRAMPOLINE_READ_LIMIT = 16384


def _uv_trampoline_interpreter(script: Path) -> str | None:
    """Return the interpreter that uv's trampoline at ``script`` execs.

    ``script`` is a resolved path. Only a file that is exactly uv's
    trampoline counts, and only when it names a Python interpreter in its own
    directory of a venv (one with a ``pyvenv.cfg``); for any other file this
    is ``None``. The file's bytes decode as the file system's, with
    ``surrogateescape``, so the interpreter path names exactly the bytes the
    shell would exec.
    """

    if not script.is_file():
        return None
    try:
        with script.open("rb") as handle:
            head = handle.read(_TRAMPOLINE_READ_LIMIT)
    except OSError:
        return None
    match = _UV_TRAMPOLINE.match(os.fsdecode(head))
    if match is None:
        return None
    script_dir = script.parent
    if match["relocatable"] is not None:
        interpreter = str(script_dir / match["relocatable"])
    else:
        interpreter = "".join(
            quoted + quote for quoted, quote in _QUOTED_PART.findall(match["absolute"])
        )
    candidate = Path(interpreter)
    if (
        not candidate.is_absolute()
        or not _INTERPRETER_NAME.fullmatch(candidate.name)
        or Path(os.path.realpath(candidate.parent)) != script_dir
        or not (script_dir.parent / "pyvenv.cfg").is_file()
        or not candidate.is_file()
        or not os.access(candidate, os.X_OK)
    ):
        return None
    return interpreter


def launch_command(
    start: Sequence[str], *, cwd: str | Path | None = None
) -> tuple[str, ...]:
    """Return the argv that starts ``start`` under one process command.

    A venv console script that uv wrote as its ``/bin/sh`` trampoline starts
    as the shell would exec it: the interpreter the trampoline names, then
    the command exactly as given, so the process shows the same command when
    its identity is captured and when it is verified. The check reads the
    script's resolved file; a symlink counts only when it and its target
    share one directory. Any other command starts as written. A relative
    script path resolves against ``cwd``, where the service runs.
    """

    # The script is checked here and opened again by the interpreter, so a
    # file replaced or a symlink retargeted in between runs other Python code
    # under the checked interpreter. That is accepted: whoever can rewrite the
    # venv's bin directory can as well replace the interpreter itself, and
    # the identity check guards which process a signal reaches, not the code
    # it runs. The recorded command is still the argv that was started.
    command = tuple(start)
    if not command or "/" not in command[0]:
        return command
    named = Path(cwd or ".") / command[0]
    script = Path(os.path.realpath(named))
    if Path(os.path.realpath(named.parent)) != script.parent:
        return command
    interpreter = _uv_trampoline_interpreter(script)
    if interpreter is None:
        return command
    return (interpreter, *command)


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
) -> dict[str, Any]:
    """Start one service and persist its captured identity.

    The service inherits this process's environment, less its ``unset_env``
    and ``TOOL_SESSION_ENV``, with ``environment`` over it. With ``log_path``,
    the service's stdout and stderr go to that private (0600) file; otherwise
    they are discarded. The caller scrubs secret values from the log with
    :func:`scrub_service_log` after the service stops. A venv console script
    that uv wrote as a ``/bin/sh`` trampoline starts through its venv's
    interpreter (:func:`launch_command`).
    """

    validate_port(service.port, label="service port")
    if not port_probe(service.port):
        raise PortInUseError(service.name, service.port)
    withheld = {*service.unset_env, *TOOL_SESSION_ENV}
    inherited = {key: value for key, value in os.environ.items() if key not in withheld}
    child_environment = {**inherited, **(dict(environment) if environment else {})}
    service_cwd = _service_cwd(cwd, service)
    command = launch_command(service.start, cwd=service_cwd)
    log_handle = _open_service_log(log_path)
    try:
        process = popen(
            list(command),
            start_new_session=True,
            cwd=service_cwd,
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
    captured = _record_as_exited(captured, command)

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
) -> dict[str, Any]:
    """Stop only the PID whose current identity still matches the persisted one."""

    validate_port(service.port, label="service port")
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


def current_identity_or_none(pid: int) -> dict[str, Any] | None:
    try:
        return capture_process_identity(pid)
    except (OSError, RuntimeError, ValueError):
        return None


__all__ = [
    "GATEWAY_CONSOLE_ENV",
    "IDENTITY_FILENAME",
    "IDENTITY_SCHEMA",
    "PortInUseError",
    "STOP_RESULT_FILENAME",
    "SafeService",
    "ServiceBindConflict",
    "TOOL_SESSION_ENV",
    "append_service_log_line",
    "bind_conflict_in_log",
    "build_safe_gateway_config",
    "capture_process_identity",
    "cleanup_captured_identities",
    "current_identity_or_none",
    "free_port_range",
    "gateway_service",
    "launch_command",
    "listener_process_id",
    "load_persisted_identity",
    "loopback_model_url",
    "loopback_target_url",
    "port_is_available",
    "port_is_listening",
    "process_is_descendant",
    "render_safe_gateway_config",
    "scrub_service_log",
    "select_free_port",
    "start_safe_service",
    "stop_safe_service",
    "validate_port",
    "verify_persisted_identity",
    "wait_for_ports",
    "wait_for_stopped_process",
]
