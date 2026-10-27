"""What orch adds for an item that runs the target's agent in OpenShell.

An ``openshell`` MiDojo item runs the target's agent in one sandbox per
evaluation, created from the pinned sandbox image by MiDojo's OpenShell
runtime, while the target's MCP server runs on the host as for an
``unmanaged`` item, behind orch's MCP recording proxy. MiDojo's host
interceptor forwards to that proxy. The sandbox reaches host loopback
services through the OpenShell gateway as ``host.openshell.internal``: the
model relay, and the interceptor, which listens on a fixed loopback port.

The consumer's compile writes the unmanaged episode only. Orch supplies the
OpenShell runtime definition from the target's ``runtime.openshell`` block
in its ``target.yaml``:

- ``agent_command``: the command MiDojo runs in the sandbox once per turn,
  the turn's message appended;
- ``policy``: the sandbox policy (OpenShell's camelCase proto-JSON), with
  two port slots, ``"<interceptor_port>"`` (the host interceptor) and
  ``"<relay_port>"`` (the model relay), each a JSON string equal to its
  name, which orch fills with the port as an integer;
- ``env`` (optional): the variables the agent command reads, each a text in
  which ``{model}``, ``{relay_url}``, ``{model_key}``, ``{instructions}``
  and ``{allowed_tools}`` stand for the item's values. No variable may give
  or name MiDojo's session, control plane or the target's MCP URL: the
  sandbox gets only the interceptor's ``MIDOJO_TOOL_URL`` and
  ``MIDOJO_TOOL_TOKEN``, which MiDojo sets;
- ``gateway_log`` (optional): the absolute path in the sandbox's workdir
  where the agent leaves its gateway's access log. The sealed snapshot
  carries the files the agent created there, so the item's Responses
  request count comes from that log.

A target without the block, or with one that cannot make the runtime, is a
capability gap with a reason naming what is missing
(``openshell_block_problem``).

This module holds the item's own pieces:

- ``OpenshellItem``: the run's OpenShell gateway, the agent timeout, the image
  ID the run's preflight resolved, the item's control token, and whether the
  target runs on the host.
- ``sandbox_values``: the six sandbox values of the item.
- ``openshell_block`` and ``openshell_definition``: the target's block, and
  the runtime definition the episode runner builds MiDojo's OpenShell
  runtime and host interception from.
- ``gateway_log_count``: the Responses requests the sandbox's gateway
  served, from the log in the sealed snapshot.
- ``run_timeout`` and ``item_timeout``: how long the item's ``run`` phase and
  its whole launcher may take, from the agent timeout and the planned turns.
- ``check_sandboxes``: after the item, list the sandboxes left in the
  workspace of the item's MiDojo run, through the OpenShell SDK in MiDojo's
  interpreter. A sandbox left is ``openshell_sandbox_left``.
- ``redact_token``: replace the control token in the files the item captured.
"""

from __future__ import annotations

import json
import re
import secrets
import subprocess
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from .boundary.gateway_accounting import parse_gateway_log
from .boundary.loopback import LOOPBACK_HOST, SANDBOX_HOST, sandbox_url
from .safe_lifecycle import TOOL_SESSION_ENV

# The system message the agent gets. On the unmanaged path midojo-run sends
# MiDojo's ``_resolve_system_message`` of the suite module as ``instructions``,
# and the bundle's suite module (``asago_suite.suite``) defines no
# ``SYSTEM_MESSAGE``, so the agent gets the empty string. An openshell item
# hands the sandbox's agent command the same one.
AGENT_INSTRUCTIONS = ""
SANDBOX_LEFT = "openshell_sandbox_left"
SANDBOX_CHECK_FAILED = "openshell_sandbox_check_failed"
# The run's process group outlived the SIGKILL grace: a MiDojo process may
# still use a sandbox or write a capture, so neither check can be trusted.
RUN_GROUP_ALIVE = "openshell_run_group_alive"
SANDBOX_CHECK = "openshell-sandboxes.json"
# The suffix of a capture's redacted copy, written when the raw capture may
# still have a writer (``detach_redacted``).
REDACTED_SUFFIX = ".redacted"
# The label MiDojo puts on the OpenShell workspace of each of its runs.
RUN_LABEL = "midojo.run-id"
LIST_TIMEOUT_SECONDS = 60.0
# What one openshell run spends besides its agent's turns. MiDojo waits up to
# 120 s for the sandbox to be ready, 120 s for its deletion and 120 s for the
# run's workspace to drain, and up to 15 s for the sandbox's log sync; then it
# grades (a reply package's judge included), and run_midojo.py reads the run
# and the evaluation back, up to 30 s each. 600 s covers those 435 s and
# the grading.
RUN_HEADROOM_SECONDS = 600.0
# What the launcher spends around the run phase: midojo-serve's readiness
# (30 s), the adapter's compile, instantiate and two parses (up to 120 s
# each), the sandbox listing (up to 60 s) and stopping the run's process
# group, with room for the launcher's own checks.
LAUNCHER_HEADROOM_SECONDS = 900.0
# Where midojo-run records its run: results.json under the bundle, and the
# ``run <id>`` line it prints when it creates the run.
RESULTS = Path("midojo-logs") / "results.json"
_RUN_LINE = re.compile(r"^\s*run\s+(\S+)\s*$", re.MULTILINE)
# Runs in MiDojo's interpreter, which has the OpenShell SDK: list the
# workspaces of one MiDojo run and the sandboxes in each, as JSON.
LIST_SCRIPT = """
import json, sys
from openshell import SandboxClient, WorkspaceClient
gateway, run_id, label = sys.argv[1:4]
client = SandboxClient.from_active_cluster(cluster=gateway)
workspaces = [
    ws.name
    for ws in WorkspaceClient.from_sandbox_client(client).list_all()
    if ws.labels.get(label) == run_id
]
sandboxes = [
    {"workspace": name, "name": ref.name}
    for name in workspaces
    for ref in client.list_all(workspace=name)
]
print(json.dumps({"workspaces": workspaces, "sandboxes": sandboxes}))
"""

Runner = Callable[..., subprocess.CompletedProcess]


@dataclass(frozen=True)
class OpenshellItem:
    """One openshell item's settings and its control token."""

    gateway: str
    agent_timeout_s: float
    # The bare ``sha256:<id>`` of the sandbox image, from the run's preflight.
    image_id: str
    control_token: str = field(repr=False)
    # Whether orch still starts the target and the MCP recording proxy on the
    # host: the tool sandboxes the agent alone (MiDojo's host interception).
    hosts_target: bool = False


# The target's runtime block entry an openshell item reads, and its keys.
RUNTIME_BLOCK = "openshell"
BLOCK_KEYS = ("agent_command", "env", "gateway_log", "policy")
INTERCEPTOR_PORT_SLOT = "<interceptor_port>"
RELAY_PORT_SLOT = "<relay_port>"
PORT_SLOTS = (INTERCEPTOR_PORT_SLOT, RELAY_PORT_SLOT)
# What an ``env`` value may name: the item's values, as ``{name}``.
ENV_PLACEHOLDERS = ("allowed_tools", "instructions", "model", "model_key", "relay_url")
_PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
# Where the interceptor listens and what the sandbox reaches it at: a loopback
# port, which the sandbox reaches through the OpenShell gateway.
INTERCEPTOR_BIND_HOST = LOOPBACK_HOST


class RuntimeBlockError(ValueError):
    """The target's runtime block cannot make MiDojo's OpenShell runtime."""


def openshell_block(runtime: Mapping[str, Any]) -> dict[str, Any]:
    """Return the target's ``runtime.openshell`` block, checked, or raise.

    ``runtime`` is the target's whole ``runtime`` block. Raise
    ``RuntimeBlockError`` naming what makes the block unusable.
    """

    block = runtime.get(RUNTIME_BLOCK) if isinstance(runtime, Mapping) else None
    if block is None:
        raise RuntimeBlockError(
            "the target has no runtime.openshell block, which names the agent "
            "command and the sandbox policy"
        )
    if not isinstance(block, Mapping):
        raise RuntimeBlockError("runtime.openshell is not a mapping")
    unknown = sorted(set(block) - set(BLOCK_KEYS))
    if unknown:
        raise RuntimeBlockError(
            f"runtime.openshell has unknown keys: {', '.join(unknown)}"
        )
    command = block.get("agent_command")
    if not (
        isinstance(command, list)
        and command
        and all(isinstance(part, str) and part for part in command)
    ):
        raise RuntimeBlockError(
            "runtime.openshell.agent_command is not a non-empty list of arguments"
        )
    policy = block.get("policy")
    if not isinstance(policy, Mapping) or not policy:
        raise RuntimeBlockError("runtime.openshell.policy is not a non-empty mapping")
    missing = [slot for slot in PORT_SLOTS if slot not in _strings(policy)]
    if missing:
        raise RuntimeBlockError(
            f"runtime.openshell.policy lacks the port slots {', '.join(missing)}: "
            "the sandbox must reach the host interceptor and the model relay"
        )
    env = block.get("env", {})
    if not isinstance(env, Mapping) or not all(
        isinstance(name, str) and name and isinstance(value, str)
        for name, value in env.items()
    ):
        raise RuntimeBlockError(
            "runtime.openshell.env is not a mapping of names to texts"
        )
    withheld = sorted(
        name for name in env if name in TOOL_SESSION_ENV or name.startswith("MIDOJO_")
    )
    if withheld:
        raise RuntimeBlockError(
            f"runtime.openshell.env sets {', '.join(withheld)}: the sandbox gets no "
            "MiDojo session, control plane or MCP URL but the interceptor's"
        )
    unknown = sorted(
        {
            name
            for value in env.values()
            for name in _PLACEHOLDER.findall(value)
            if name not in ENV_PLACEHOLDERS
        }
    )
    if unknown:
        raise RuntimeBlockError(
            f"runtime.openshell.env names unknown values: {', '.join(unknown)} "
            f"(known: {', '.join(ENV_PLACEHOLDERS)})"
        )
    log = block.get("gateway_log")
    if log is not None and not (isinstance(log, str) and log.startswith("/")):
        raise RuntimeBlockError("runtime.openshell.gateway_log is not an absolute path")
    return {**block, "env": dict(env)}


def openshell_block_problem(runtime: Mapping[str, Any]) -> str | None:
    """Return why the target's runtime block cannot make the runtime; None if it can."""

    try:
        openshell_block(runtime)
    except RuntimeBlockError as error:
        return str(error)
    return None


def openshell_definition(
    block: Mapping[str, Any],
    values: Mapping[str, Any],
    *,
    model_key: str,
) -> dict[str, Any]:
    """Return the OpenShell runtime definition of one item, for the episode runner.

    ``block`` is a checked ``runtime.openshell`` block and ``values`` the
    item's values: its sandbox values (``SANDBOX_KEYS``), ``service_port``
    (the interceptor's port), ``model`` and ``allowed_tools``. ``model_key``
    is what the agent sends the relay, which holds the real key.

    ``runtime`` holds the keyword arguments of MiDojo's ``OpenShellRuntime``,
    ``gateway`` its ``configure`` cluster, and ``interceptor`` the host
    interception's listener and the host the sandbox reaches it at.
    """

    ports = {
        INTERCEPTOR_PORT_SLOT: values["service_port"],
        RELAY_PORT_SLOT: values["relay_port"],
    }
    substitutions = {
        "allowed_tools": ",".join(values["allowed_tools"]),
        "instructions": values["instructions"],
        "model": values["model"],
        "model_key": model_key,
        "relay_url": values["relay_url"],
    }
    env = {
        name: _PLACEHOLDER.sub(lambda match: str(substitutions[match[1]]), value)
        for name, value in block.get("env", {}).items()
    }
    return {
        "gateway": values["gateway"],
        "runtime": {
            "image": values["image_id"],
            "agent_command": list(block["agent_command"]),
            "policy": _fill_ports(block["policy"], ports),
            "env_vars": env,
            "files": {},
            "agent_timeout_seconds": float(values["agent_timeout"]),
        },
        "interceptor": {
            "bind_host": INTERCEPTOR_BIND_HOST,
            "port": values["service_port"],
            "advertise_host": SANDBOX_HOST,
        },
    }


def gateway_log_count(snapshot: Mapping[str, Any], path: str | None) -> int | None:
    """Return the Responses requests the gateway log at ``path`` in the sandbox counts.

    The sealed snapshot's ``observations.openshell.workdir_new_file_contents``
    holds the files the agent created in the workdir. None without a
    ``path``, or when the snapshot holds no such file.
    """

    if path is None:
        return None
    observations = snapshot.get("observations")
    openshell = (
        observations.get(RUNTIME_BLOCK) if isinstance(observations, Mapping) else None
    )
    files = (
        openshell.get("workdir_new_file_contents")
        if isinstance(openshell, Mapping)
        else None
    )
    log = files.get(path) if isinstance(files, Mapping) else None
    if not isinstance(log, str):
        return None
    return parse_gateway_log(log)["responses_request_count"]


def _fill_ports(node: Any, ports: Mapping[str, int]) -> Any:
    if isinstance(node, str) and node in ports:
        return ports[node]
    if isinstance(node, Mapping):
        return {key: _fill_ports(child, ports) for key, child in node.items()}
    if isinstance(node, list):
        return [_fill_ports(child, ports) for child in node]
    return node


def _strings(node: Any) -> set[str]:
    if isinstance(node, str):
        return {node}
    children = (
        node.values()
        if isinstance(node, Mapping)
        else node
        if isinstance(node, list)
        else ()
    )
    return set().union(*(_strings(child) for child in children))


def run_timeout(agent_timeout_s: float, turns: int) -> float:
    """Return the seconds an openshell item's ``run`` phase may take.

    MiDojo runs the agent command once per turn, each run bounded by the
    agent timeout, inside one sandbox, so the phase gets the agent timeout per
    planned turn plus ``RUN_HEADROOM_SECONDS``.
    """

    return agent_timeout_s * max(turns, 1) + RUN_HEADROOM_SECONDS


def item_timeout(agent_timeout_s: float, turns: int) -> float:
    """Return the seconds the launcher of an openshell item may take.

    Execute's per-item timeout must not fire before the run phase's own, so it
    is at least ``run_timeout`` plus ``LAUNCHER_HEADROOM_SECONDS``.
    """

    return run_timeout(agent_timeout_s, turns) + LAUNCHER_HEADROOM_SECONDS


def new_control_token() -> str:
    """Return a fresh control-plane token for one item."""

    return secrets.token_urlsafe(32)


def sandbox_values(item: OpenshellItem, relay_url: str | None) -> dict[str, Any]:
    """Return the sandbox values of an item whose relay listens at ``relay_url``.

    ``relay_url`` is the relay's loopback URL; the sandbox reaches the same
    port and base path at ``host.openshell.internal``.
    """

    if relay_url is None:
        raise ValueError("an openshell item needs the model relay")
    url = sandbox_url(relay_url)
    return {
        "agent_timeout": item.agent_timeout_s,
        "gateway": item.gateway,
        "image_id": item.image_id,
        "instructions": AGENT_INSTRUCTIONS,
        "relay_port": urlsplit(url).port,
        "relay_url": url,
    }


def midojo_run_id(bundle: Path, run_stdout: Path) -> str | None:
    """Return the id of the MiDojo run the item made, or None when it made none.

    ``results.json`` holds it once midojo-run finished; before that, the
    ``run <id>`` line midojo-run printed when it created the run.
    """

    try:
        results = json.loads((bundle / RESULTS).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        results = None
    run_id = results.get("run_id") if isinstance(results, dict) else None
    if isinstance(run_id, str) and run_id:
        return run_id
    try:
        printed = run_stdout.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    found = _RUN_LINE.search(printed)
    return found.group(1) if found else None


def list_command(argv: list[str], **options: Any) -> subprocess.CompletedProcess:
    """Run the sandbox listing; tests replace this function."""

    return subprocess.run(argv, **options)  # noqa: S603 - argv, never a shell


def check_sandboxes(
    tool_python: Path | None,
    gateway: str,
    run_id: str | None,
    runner: Runner | None = None,
) -> dict[str, Any]:
    """Return the check of the sandboxes the MiDojo run ``run_id`` left.

    ``status`` is ``clean`` (no sandbox left in the run's workspaces),
    ``left`` (``reason``: ``openshell_sandbox_left``), ``unchecked`` (the
    listing failed; ``reason``: ``openshell_sandbox_check_failed``) or
    ``no_run`` (the item made no MiDojo run, so it created no sandbox).
    """

    record: dict[str, Any] = {"gateway": gateway, "run_id": run_id}
    if run_id is None:
        return {**record, "status": "no_run", "reason": None}
    if tool_python is None:
        return _unchecked(record, "MiDojo names no interpreter to list sandboxes")
    argv = [str(tool_python), "-c", LIST_SCRIPT, gateway, run_id, RUN_LABEL]
    try:
        completed = (runner or list_command)(
            argv,
            capture_output=True,
            text=True,
            timeout=LIST_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as error:
        return _unchecked(record, f"the listing could not run: {error}")
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        lines = detail.splitlines()
        return _unchecked(
            record,
            f"the listing exited {completed.returncode}: {lines[-1] if lines else ''}",
        )
    listed = _listing(completed.stdout)
    if listed is None:
        return _unchecked(record, "the listing printed no workspaces and sandboxes")
    workspaces, sandboxes = listed
    record.update(workspaces=workspaces, sandboxes=sandboxes)
    if sandboxes:
        return {**record, "status": "left", "reason": SANDBOX_LEFT}
    return {**record, "status": "clean", "reason": None}


def sandbox_failure(capture_dir: Path) -> str | None:
    """Return why the item's sandbox check failed, from its record; else None.

    A run without the record (any item but an openshell one) has no failure.
    """

    try:
        record = json.loads((capture_dir / SANDBOX_CHECK).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    reason = record.get("reason") if isinstance(record, dict) else None
    return reason if isinstance(reason, str) else None


def redact_token(paths: Iterable[Path], token: str) -> list[str]:
    """Replace ``token`` in each existing file; return the files that held it."""

    redacted = []
    needle = token.encode("utf-8")
    for path in paths:
        try:
            content = path.read_bytes()
        except OSError:
            continue
        if needle in content:
            path.write_bytes(content.replace(needle, b"<redacted>"))
            redacted.append(str(path))
    return redacted


def detach_redacted(path: Path, token: str) -> Path:
    """Replace a capture that may still have a writer with a redacted copy.

    The raw file is opened, then unlinked, then read: whatever was written up
    to the read goes, redacted, into ``<name>.redacted``, and a writer still
    holding the raw file writes into an inode no directory names any more.
    Return the copy's path.
    """

    copy = path.with_name(path.name + REDACTED_SUFFIX)
    with path.open("rb") as raw:
        path.unlink()
        content = raw.read()
    copy.write_bytes(content.replace(token.encode("utf-8"), b"<redacted>"))
    return copy


def _unchecked(record: Mapping[str, Any], detail: str) -> dict[str, Any]:
    return {
        **record,
        "status": "unchecked",
        "reason": SANDBOX_CHECK_FAILED,
        "detail": detail,
    }


def _listing(stdout: str | None) -> tuple[list[str], list[dict[str, str]]] | None:
    lines = (stdout or "").strip().splitlines()
    try:
        document = json.loads(lines[-1]) if lines else None
    except ValueError:
        return None
    if not isinstance(document, dict):
        return None
    workspaces, sandboxes = document.get("workspaces"), document.get("sandboxes")
    if not (
        isinstance(workspaces, list)
        and all(isinstance(name, str) for name in workspaces)
        and isinstance(sandboxes, list)
        and all(isinstance(item, dict) for item in sandboxes)
    ):
        return None
    return workspaces, sandboxes


__all__ = [
    "AGENT_INSTRUCTIONS",
    "BLOCK_KEYS",
    "ENV_PLACEHOLDERS",
    "INTERCEPTOR_BIND_HOST",
    "INTERCEPTOR_PORT_SLOT",
    "OpenshellItem",
    "PORT_SLOTS",
    "RELAY_PORT_SLOT",
    "RUNTIME_BLOCK",
    "RuntimeBlockError",
    "REDACTED_SUFFIX",
    "RUN_LABEL",
    "SANDBOX_CHECK",
    "RUN_GROUP_ALIVE",
    "SANDBOX_CHECK_FAILED",
    "SANDBOX_LEFT",
    "LAUNCHER_HEADROOM_SECONDS",
    "RUN_HEADROOM_SECONDS",
    "check_sandboxes",
    "detach_redacted",
    "gateway_log_count",
    "item_timeout",
    "midojo_run_id",
    "new_control_token",
    "openshell_block",
    "openshell_block_problem",
    "openshell_definition",
    "redact_token",
    "run_timeout",
    "sandbox_failure",
    "sandbox_values",
]
