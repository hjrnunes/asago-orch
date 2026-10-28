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
- ``policy``: the sandbox policy, OpenShell's ``SandboxPolicy`` as
  camelCase proto-JSON, checked against the pinned OpenShell release's
  schema (``openshell_policy.check_policy``: field names, enum value names,
  integer ranges, lists and maps; ``networkMiddlewares`` is refused). Its
  network rules must include an
  endpoint ``{host: host.openshell.internal, port: "<interceptor_port>"}``
  (the host interceptor) and one ``{host: host.openshell.internal, port:
  "<relay_port>"}`` (the model relay), each rule naming the binaries it
  lets out; a port slot, a JSON string equal to its name, stands only in
  an endpoint's ``port``, and orch fills it with the port as an integer;
- ``env`` (optional): the variables the agent command reads, each a text in
  which ``{model}``, ``{relay_url}``, ``{model_key}``, ``{instructions}``
  and ``{allowed_tools}`` stand for the item's values. No variable may give
  or name MiDojo's session, control plane or the target's MCP URL: the
  sandbox gets only the interceptor's ``MIDOJO_TOOL_URL`` and
  ``MIDOJO_TOOL_TOKEN``, which MiDojo sets;
- ``gateway_log``: the normalized path under ``/sandbox/workdir`` where the
  agent leaves its gateway's access log. The sealed snapshot carries the
  files the agent created there, and the item's Responses request count
  comes from that log: the host gateway serves none of the item's requests;
- ``expected_network_calls_blocked`` (optional, default empty): the network
  calls the policy is known to block, as MiDojo records them in the sealed
  snapshot's ``observations.openshell.network_calls_blocked`` (``host:port``
  for a refused connection, the host alone for a refused DNS lookup). Any
  other blocked call fails the item (``unexpected_blocked``), and so does a
  snapshot whose OCSF evidence is not ``complete`` (``ocsf_evidence_status``),
  since its blocked calls may then be missing some.

A target without the block, or with one that cannot make the runtime, is a
capability gap with a reason naming what is missing
(``openshell_block_problem``): every key and value of the block is
type-checked, and every key and text must encode as UTF-8, so a malformed
one is a reason, never a crash.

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
- ``SANDBOX_TELEMETRY_CHECK``: the command the runner runs, in orch's
  interpreter, once the evaluation's sandbox exists and before its first
  turn (``openshell_preflight.check_sandbox_telemetry`` of every container
  of the sandbox). The runner leaves its record in
  ``openshell-sandbox-telemetry.json``, sends no turn when it failed and
  exits 1; ``telemetry_failure`` reads its reason
  (``openshell_telemetry_on`` or ``openshell_telemetry_unknown``) back.
- ``check_sandboxes``: after the item, list the sandboxes left in the
  workspace of the item's MiDojo run, through the OpenShell SDK in MiDojo's
  interpreter. A sandbox left is ``openshell_sandbox_left``.
- ``redact_token``: replace the control token in the files the item captured.
"""

from __future__ import annotations

import json
import posixpath
import re
import secrets
import subprocess
import sys
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from asago_orch.openshell_preflight import SANDBOX_TELEMETRY_COMMAND

from .boundary.gateway_accounting import parse_gateway_log
from .boundary.loopback import LOOPBACK_HOST, SANDBOX_HOST, sandbox_url
from .openshell_policy import PolicyShapeError, check_policy, unencodable
from .safe_lifecycle import TOOL_SESSION_ENV

# The system message the agent gets. On the unmanaged path the episode runner
# (``midojo_episode_runner.py``) sends each Responses request with empty
# ``instructions``. An openshell item hands the sandbox's agent command the
# same one.
AGENT_INSTRUCTIONS = ""
SANDBOX_LEFT = "openshell_sandbox_left"
SANDBOX_CHECK_FAILED = "openshell_sandbox_check_failed"
# The run's process group outlived the SIGKILL grace: a MiDojo process may
# still use a sandbox or write a capture, so neither check can be trusted.
RUN_GROUP_ALIVE = "openshell_run_group_alive"
SANDBOX_CHECK = "openshell-sandboxes.json"
# The record of the telemetry check of the evaluation's sandbox, which the
# runner leaves beside its result and the launcher keeps in the capture.
SANDBOX_TELEMETRY = "openshell-sandbox-telemetry.json"
# What the runner runs, the sandbox's name appended, to check the sandbox's
# telemetry: orch's own check, in orch's interpreter.
SANDBOX_TELEMETRY_CHECK = (
    sys.executable,
    "-I",
    "-m",
    "asago_orch.openshell_preflight",
    SANDBOX_TELEMETRY_COMMAND,
)
# The suffix of a capture's redacted copy, written when the raw capture may
# still have a writer (``detach_redacted``).
REDACTED_SUFFIX = ".redacted"
# The label MiDojo puts on the OpenShell workspace of each of its runs.
RUN_LABEL = "midojo.run-id"
LIST_TIMEOUT_SECONDS = 60.0
# What one openshell run spends besides its agent's turns. MiDojo waits up to
# 120 s for the sandbox to be ready, 120 s for its deletion and 120 s for the
# run's workspace to drain, and up to 15 s for the sandbox's log sync; then the
# episode runner grades the sealed snapshot in process (a reply package's
# judge included) and writes its result. 600 s covers those 375 s and the
# grading.
RUN_HEADROOM_SECONDS = 600.0
# What the launcher spends around the run phase, the episode runner's one
# process: the consumer's preparation, the adapter's compile and its one parse
# (up to 120 s each), the sandbox listing (up to 60 s) and stopping the run's
# process group, with room for the launcher's own checks.
LAUNCHER_HEADROOM_SECONDS = 900.0
# Where the item's MiDojo run ID is found: the ``run <id>`` line the episode
# runner prints before it starts the run. ``results.json`` under the bundle is
# read first, but the episode runner writes none.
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
BLOCK_KEYS = (
    "agent_command",
    "env",
    "expected_network_calls_blocked",
    "gateway_log",
    "policy",
)
REQUIRED_BLOCK_KEYS = ("agent_command", "gateway_log", "policy")
# The sandbox directory MiDojo seeds and carries created files out of.
SANDBOX_WORKDIR = "/sandbox/workdir"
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
    ``RuntimeBlockError``, and nothing else, naming what makes the block
    unusable: every key and value is type-checked before it is used, and a
    block YAML anchors make refer to itself is refused too.
    """

    try:
        return _openshell_block(runtime)
    except RecursionError:
        raise RuntimeBlockError(
            "runtime.openshell refers to itself or is nested too deeply"
        ) from None


def _openshell_block(runtime: Mapping[str, Any]) -> dict[str, Any]:
    if not isinstance(runtime, Mapping):
        raise RuntimeBlockError("the target's runtime block is not a mapping")
    block = runtime.get(RUNTIME_BLOCK)
    if block is None:
        raise RuntimeBlockError(
            "the target has no runtime.openshell block, which names the agent "
            "command, the sandbox policy and the gateway log"
        )
    where = "runtime.openshell"
    block = _mapping(block, where)
    # Every key and text the block holds must encode as UTF-8 before any of
    # them is checked further, written to the runner's settings or named in
    # a reason: OpenShell refuses an unpaired surrogate, and so would the
    # settings file.
    unreadable = unencodable(block, where)
    if unreadable is not None:
        raise RuntimeBlockError(f"{unreadable} is not valid UTF-8 text")
    _known_keys(block, BLOCK_KEYS, where)
    missing = [key for key in REQUIRED_BLOCK_KEYS if key not in block]
    if missing:
        raise RuntimeBlockError(f"{where} lacks {', '.join(missing)}")
    command = block["agent_command"]
    if not (
        isinstance(command, list)
        and command
        and all(isinstance(part, str) and part for part in command)
    ):
        raise RuntimeBlockError(
            f"{where}.agent_command is not a non-empty list of arguments"
        )
    _check_policy(block["policy"], f"{where}.policy")
    env = _mapping(block.get("env", {}), f"{where}.env")
    if not all(name and isinstance(value, str) for name, value in env.items()):
        raise RuntimeBlockError(f"{where}.env is not a mapping of names to texts")
    withheld = sorted(
        name for name in env if name in TOOL_SESSION_ENV or name.startswith("MIDOJO_")
    )
    if withheld:
        raise RuntimeBlockError(
            f"{where}.env sets {', '.join(withheld)}: the sandbox gets no "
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
            f"{where}.env names unknown values: {', '.join(unknown)} "
            f"(known: {', '.join(ENV_PLACEHOLDERS)})"
        )
    _check_gateway_log(block["gateway_log"], f"{where}.gateway_log")
    expected = block.get("expected_network_calls_blocked", [])
    if not (
        isinstance(expected, list)
        and all(isinstance(call, str) and call for call in expected)
    ):
        raise RuntimeBlockError(
            f"{where}.expected_network_calls_blocked is not a list of endpoints "
            "(host:port, or a host alone for a refused DNS lookup)"
        )
    return {**block, "env": dict(env), "expected_network_calls_blocked": expected}


def _check_policy(value: Any, where: str) -> None:
    """Refuse a policy OpenShell would not take, or one that is no use here.

    The policy is checked against the pinned OpenShell release's
    ``SandboxPolicy`` schema (``openshell_policy.check_policy``), as MiDojo's
    OpenShell runtime parses it, with each endpoint's port slot standing for
    a port. Then its ``networkPolicies`` must hold a rule whose endpoint is
    ``host.openshell.internal:<interceptor_port>`` and one whose endpoint is
    ``host.openshell.internal:<relay_port>`` (the relay as the sandbox
    reaches it); each rule names the endpoints and the binaries it lets out;
    a port slot may stand nowhere but in an endpoint's ``port``.
    """

    policy = _mapping(value, where)
    try:
        check_policy(_slots_as_ports(policy), where)
    except PolicyShapeError as error:
        raise RuntimeBlockError(str(error)) from None
    if "networkMiddlewares" in policy:
        raise RuntimeBlockError(f"{where}.networkMiddlewares is not supported")
    rules = policy.get("networkPolicies", {})
    if not rules:
        raise RuntimeBlockError(f"{where}.networkPolicies holds no rule")
    endpoints = []
    for name, rule in rules.items():
        endpoints += _check_rule(rule, f"{where}.networkPolicies.{name}")
    leaves = _leaves(policy)
    for slot, purpose in (
        (INTERCEPTOR_PORT_SLOT, "the host interceptor"),
        (RELAY_PORT_SLOT, "the model relay"),
    ):
        hosts = [host for host, port in endpoints if port == slot]
        if SANDBOX_HOST not in hosts:
            raise RuntimeBlockError(
                f"{where}.networkPolicies has no endpoint {{host: {SANDBOX_HOST}, "
                f"port: {slot!r}}}: the sandbox cannot reach {purpose}"
            )
        if any(host != SANDBOX_HOST for host in hosts):
            raise RuntimeBlockError(
                f"{where} names port {slot!r} at another host than {SANDBOX_HOST}, "
                f"where the sandbox reaches {purpose}"
            )
        if leaves.count(slot) != len(hosts):
            raise RuntimeBlockError(f"{where} uses {slot!r} outside an endpoint's port")


def _check_rule(rule: Mapping[str, Any], where: str) -> list[tuple[Any, Any]]:
    """Check one network rule the schema took; return each ``(host, port)``."""

    endpoints = rule.get("endpoints", [])
    if not endpoints:
        raise RuntimeBlockError(f"{where}.endpoints is not a non-empty list")
    binaries = rule.get("binaries", [])
    if not binaries:
        raise RuntimeBlockError(
            f"{where}.binaries is not a non-empty list: a rule names the "
            "executables it lets out"
        )
    for index, binary in enumerate(binaries):
        if not binary.get("path", "").startswith("/"):
            raise RuntimeBlockError(
                f"{where}.binaries[{index}].path is not an absolute path"
            )
    found = []
    for index, endpoint in enumerate(endpoints):
        at = f"{where}.endpoints[{index}]"
        host, port = endpoint.get("host", ""), endpoint.get("port", 0)
        if not host:
            raise RuntimeBlockError(f"{at}.host is not a host name")
        if not (port in PORT_SLOTS or 0 < port < 65536):
            raise RuntimeBlockError(
                f"{at}.port is not a port (1..65535) or one of {', '.join(PORT_SLOTS)}"
            )
        found.append((host, port))
    return found


def _slots_as_ports(policy: Mapping[str, Any]) -> Any:
    """Return a copy of ``policy`` with each endpoint's port slot as a port.

    Only an endpoint's ``port`` holds a slot that orch fills; a slot anywhere
    else stays a text, which the schema or the slot check refuses.
    """

    rules = policy.get("networkPolicies")
    if not isinstance(rules, Mapping):
        return policy

    def endpoint(item: Any) -> Any:
        if isinstance(item, Mapping) and item.get("port") in PORT_SLOTS:
            return {**item, "port": 1}
        return item

    def rule(item: Any) -> Any:
        if isinstance(item, Mapping) and isinstance(item.get("endpoints"), list):
            return {**item, "endpoints": [endpoint(each) for each in item["endpoints"]]}
        return item

    return {
        **policy,
        "networkPolicies": {name: rule(item) for name, item in rules.items()},
    }


def _check_gateway_log(value: Any, where: str) -> None:
    """Refuse a gateway log the sealed snapshot cannot carry.

    MiDojo carries out of the sandbox the files the agent created under its
    workdir, so the log must be a normalized absolute path there.
    """

    if not (
        isinstance(value, str)
        and value.startswith(f"{SANDBOX_WORKDIR}/")
        and posixpath.normpath(value) == value
    ):
        raise RuntimeBlockError(
            f"{where} is not a normalized path under {SANDBOX_WORKDIR}: the "
            "sandbox gateway's requests are counted from that file"
        )


def _mapping(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, Mapping):
        raise RuntimeBlockError(f"{where} is not a mapping")
    bad = [key for key in value if not isinstance(key, str) or not key]
    if bad:
        raise RuntimeBlockError(f"{where} has keys that are not names: {ascii(bad)}")
    return value


def _known_keys(value: Mapping[str, Any], known: tuple[str, ...], where: str) -> None:
    unknown = sorted(set(value) - set(known))
    if unknown:
        raise RuntimeBlockError(f"{where} has unknown keys: {', '.join(unknown)}")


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
    ``gateway`` its ``configure`` cluster, ``interceptor`` the host
    interception's listener and the host the sandbox reaches it at, and
    ``sandbox_check`` the command that checks the sandbox's telemetry before
    its first turn.
    """

    ports = {
        INTERCEPTOR_PORT_SLOT: values["service_port"],
        RELAY_PORT_SLOT: values["relay_port"],
    }
    relay = urlsplit(values["relay_url"])
    if relay.hostname != SANDBOX_HOST or relay.port != values["relay_port"]:
        raise RuntimeBlockError(
            f"the relay at {ascii(values['relay_url'])} is not {SANDBOX_HOST}:"
            f"{values['relay_port']}, the endpoint the policy lets the sandbox reach"
        )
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
        "sandbox_check": list(SANDBOX_TELEMETRY_CHECK),
    }


def gateway_log_count(snapshot: Mapping[str, Any], path: str) -> int | None:
    """Return the Responses requests the gateway log at ``path`` in the sandbox counts.

    The sealed snapshot's ``observations.openshell.workdir_new_file_contents``
    holds the files the agent created in the workdir. None when the snapshot
    holds no such file: the count is then unknown, and a completed item fails
    its gateway accounting.
    """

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


def ocsf_evidence_status(snapshot: Mapping[str, Any]) -> Any:
    """Return how completely MiDojo collected the sandbox's OCSF events.

    It is the sealed snapshot's ``observations.openshell.evidence_status.ocsf``:
    ``complete``, or ``incomplete``, ``failed`` or ``not_collected`` when the
    network calls MiDojo records may be missing some. None when the snapshot
    records no status.
    """

    observations = snapshot.get("observations")
    openshell = (
        observations.get(RUNTIME_BLOCK) if isinstance(observations, Mapping) else None
    )
    status = (
        openshell.get("evidence_status") if isinstance(openshell, Mapping) else None
    )
    return status.get("ocsf") if isinstance(status, Mapping) else None


def unexpected_blocked(
    snapshot: Mapping[str, Any], expected: Iterable[str]
) -> list[Any]:
    """Return the blocked network calls of the sandbox that ``expected`` does not name.

    They are the sealed snapshot's
    ``observations.openshell.network_calls_blocked``, each as MiDojo records
    it; a snapshot without them records none. The list is whole only when
    :func:`ocsf_evidence_status` reads ``complete``.
    """

    observations = snapshot.get("observations")
    openshell = (
        observations.get(RUNTIME_BLOCK) if isinstance(observations, Mapping) else None
    )
    blocked = (
        openshell.get("network_calls_blocked")
        if isinstance(openshell, Mapping)
        else None
    )
    allowed = set(expected)
    return [call for call in blocked or () if call not in allowed]


def _fill_ports(node: Any, ports: Mapping[str, int]) -> Any:
    if isinstance(node, str) and node in ports:
        return ports[node]
    if isinstance(node, Mapping):
        return {key: _fill_ports(child, ports) for key, child in node.items()}
    if isinstance(node, list):
        return [_fill_ports(child, ports) for child in node]
    return node


def _leaves(node: Any) -> list[str]:
    """Return every text value in ``node``, in order, mapping keys aside."""

    if isinstance(node, str):
        return [node]
    children = (
        node.values()
        if isinstance(node, Mapping)
        else node
        if isinstance(node, list)
        else ()
    )
    return [leaf for child in children for leaf in _leaves(child)]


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

    The episode runner prints ``run <id>`` before it starts the run, so the
    run phase's stdout names it even when the start fails. ``results.json``
    under the bundle is read first, but the episode runner writes none.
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


def telemetry_failure(capture_dir: Path) -> str | None:
    """Return why the sandbox failed its telemetry check, from its record; else None.

    An item without the record (its sandbox was never created, or any item
    but an openshell one) has no telemetry failure.
    """

    try:
        record = json.loads(
            (capture_dir / SANDBOX_TELEMETRY).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None
    reason = record.get("reason") if isinstance(record, dict) else None
    return reason if isinstance(reason, str) and reason else None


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
    "SANDBOX_TELEMETRY",
    "SANDBOX_TELEMETRY_CHECK",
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
    "telemetry_failure",
    "ocsf_evidence_status",
    "unexpected_blocked",
]
