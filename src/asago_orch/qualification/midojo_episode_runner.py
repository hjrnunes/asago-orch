"""Run one compiled MiDojo injection spec against the target; leave its result.

usage: python -I -B midojo_episode_runner.py --episode DIR --settings FILE --out DIR

This script runs in MiDojo's interpreter, never in orch's: it imports the
standard library, MiDojo, and openai, and nothing of orch. ``DIR`` is the
package the consumer's ``asago-bundle-midojo compile`` wrote
(``injection-spec.json``: the ``asago-midojo-package-v1`` envelope, whose
``episode`` is MiDojo's injection spec document; a package compiled before
the rename holds it in ``episode.json``, and the v0 wrapper
``midojo-episode-v2`` is still read). ``FILE`` holds the run's settings: the
gateway URL and model the target agent answers through, the target's MCP URL
(the interceptor's upstream: orch's recording proxy in front of the target),
the MCP server label and, for an unmanaged item, the free-port-range ports
its interceptor may bind. A reply injection spec's ``reply_judge`` check asks
the consumer's judge service while MiDojo grades: MiDojo reads the service's
URL
and bearer token from this process's environment (``JUDGE_URL``,
``JUDGE_TOKEN``), which the launcher sets, so neither is a setting and the
runner registers nothing. An openshell item's settings hold no gateway URL:
under ``openshell`` they hold the OpenShell runtime definition orch made from
the target's runtime block (``OPENSHELL_KEYS``): the OpenShell gateway, the
keyword arguments of MiDojo's ``OpenShellRuntime`` (the sandbox image, the
agent command, the policy, the agent's environment and timeout) and where
the host interceptor listens.

The script:

- builds ``midojo.injection_spec.InjectionSpec`` from the package's document,
  with MiDojo's own ``InjectionSpec.from_document``: the injection spec of a
  package envelope, or the v0 wrapper MiDojo still reads;
- opens the injection spec as a synchronous handle
  (``midojo.evaluation_handle.open`` with an ``UnmanagedRuntime``, an
  in-process control plane and the target's MCP URL as the interception's
  upstream), its interceptor listening on the
  first of the settings' ``interceptor_ports`` that stays free: orch reserved
  each of them from the run's free-port range, and a port another process
  takes between that check and the bind moves the interceptor to the next
  candidate. MiDojo's interceptor mirrors the target's tools, places each
  seed item in the carrier's result as it forwards the call, records every
  call and applies the episode's tool policy. A tool whose write disposition
  is ``block`` is blocked on the interceptor: MiDojo records the call as
  blocked and the target never sees it. The target is a plain MCP server that
  gets no MiDojo session, token or control-plane URL;
- sends the episode's turns one at a time to the target agent over the
  gateway's Responses API, chained on the previous response, with the MCP
  tool block ``handle.tool_block()`` returns: the interceptor's URL and its
  bearer token, as the Responses API's ``authorization`` member, and the
  tools the episode's policy exposes. The block carries no header map of its
  own: the gateway adds the request's, and a block that repeats them is
  refused;
- for an openshell item, builds MiDojo's ``OpenShellRuntime`` from the
  definition and gives the handle that runtime, so the handle configures the
  interceptor to listen where the sandbox reaches it: the definition's fixed
  loopback port, advertised as ``host.openshell.internal``, which the sandbox
  reaches through the OpenShell gateway, and the policy allows that port. The
  runner starts the run itself, one OpenShell workspace labelled with its ID,
  and prints ``run <id>`` before anything is allocated, so the launcher can
  list the sandboxes it left even when the start fails; the runner ends the
  run whatever the start did. The handle opens the episode in this process's
  control plane, as it does for the ``unmanaged`` runtime: a run the handle
  started would be a served control plane's, which compiles the episode from
  its suite and needs the episode to name a suite task. The handle sends each
  turn to the agent command in the evaluation's sandbox. Once the sandbox
  exists and before its first turn, the runner runs the definition's
  ``sandbox_check`` (orch's telemetry check of the sandbox's containers, in
  orch's interpreter) with the sandbox's name appended and writes its record
  to ``openshell-sandbox-telemetry.json`` in ``--out``. A check that failed,
  or that could not run or printed no result
  (``openshell_telemetry_unknown``), sends no turn: the handle seals, the
  run ends and the runner exits 1 without a result. MiDojo gives the sandbox
  the interceptor's ``MIDOJO_TOOL_URL`` and ``MIDOJO_TOOL_TOKEN`` and
  withholds every variable that gives or names the session, the control plane
  or the target's MCP URL;
- writes ``snapshot.json`` exactly as ``GET .../snapshot`` returns it (each
  call record holds the ``structured_content`` the agent got and the
  ``injection_outcomes`` of the placements that matched it, the delivery
  evidence), ``verdict.json`` (MiDojo's ``midojo-verdict-v1`` document: the
  version, ``evaluation_id``, ``snapshot_id`` and the grade) and
  ``delivery.json`` (``midojo-delivery-v2``: the graded snapshot's delivery
  facts and the plan's exposure, from ``midojo.delivery``; each names its
  ``slot_key``) into ``--out``. The runner runs in MiDojo's interpreter, which
  carries no asago package, so it writes the body alone; orch's entry stamps
  the 13c envelope the contract requires before the adapter reads it.

A turn that fails (the gateway errs, the agent gives no reply) ends the
conversation: closing the handle seals the evaluation as interrupted, and the
files are still written; the adapter's parse names the failed turn. Exit 0
when they were written, 1 otherwise.
"""

from __future__ import annotations

import argparse
import dataclasses
import errno
import json
import os
import subprocess
import sys
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

INJECTION_SPEC_FILE = "injection-spec.json"
EPISODE_FILE = "episode.json"
# The files that hold a package document: the compile writes the first, and a
# package compiled before the rename holds the same document in the second.
COMPILED_FILES = (INJECTION_SPEC_FILE, EPISODE_FILE)
# The package envelope the consumer's compile writes, and the v0 wrapper it
# wrote before it. A package document names its version; both hold the episode
# MiDojo reads, and any other version is refused, naming it.
ENVELOPE_SCHEMA = "asago-midojo-package-v1"
LEGACY_SCHEMA = "midojo-episode-v2"
SCHEMA_VERSIONS = (ENVELOPE_SCHEMA, LEGACY_SCHEMA)
SNAPSHOT_FILE = "snapshot.json"
VERDICT_FILE = "verdict.json"
DELIVERY_FILE = "delivery.json"
# The verdict document MiDojo's ``Verdict.to_document`` writes.
VERDICT_SCHEMA = "midojo-verdict-v1"
DELIVERY_SCHEMA = "midojo-delivery-v2"
# The receipt's marker for a turn the agent left without a reply, or one the
# run never sent; the runner reports the same reason on stderr when it exits
# non-zero for an episode that ended early.
TURN_FAILED = "turn_failed:"
# The variable the gateway key is read from.
API_KEY_ENV = "OPENAI_API_KEY"
# How long one Responses request may take, as MiDojo's own client allows.
RESPONSE_TIMEOUT_SECONDS = 120.0
# The interception an episode of either version may ask for: MiDojo's host
# interceptor in front of the target config's MCP endpoint. A v0 wrapper names
# the upstream as a late-bound marker; a v1 episode leaves it to the driver,
# which is the settings' MCP URL.
HOST_MODE = "host"
SETTINGS = (
    "gateway_url",
    "mcp_server_label",
    "mcp_url",
    "model",
)
# Where an unmanaged item's settings hold the free-port-range candidates the
# host interceptor may bind, in order. Orch reserves them with
# ``safe_lifecycle.select_free_port``, so an unmanaged item listens where its
# run's range allows, not on an ephemeral port the OS picks.
INTERCEPTOR_PORTS = "interceptor_ports"
# Where an unmanaged item's settings say its interceptor runs: in the runner's
# own process (the default, no such key) or in the service the launcher runs
# before the execute phase. A remote item's runner dials that service and
# reserves no port candidates; the service's URL and bind credential reach the
# runner in its environment (``INTERCEPTOR_URL_ENV``,
# ``INTERCEPTOR_CREDENTIAL_ENV``), which only a remote run's environment sets.
INTERCEPTION = "interception"
INTERCEPTION_REMOTE = "remote"
INTERCEPTOR_URL_ENV = "MIDOJO_INTERCEPTOR_URL"
INTERCEPTOR_CREDENTIAL_ENV = "MIDOJO_INTERCEPTOR_CREDENTIAL"
# A port number, as orch writes it.
MAX_PORT = 65535
# Where an openshell item's settings hold its runtime definition, what the
# definition holds, and the settings beside it: its agent's gateway runs in
# the sandbox, so there is no gateway URL.
OPENSHELL = "openshell"
OPENSHELL_KEYS = ("gateway", "interceptor", "runtime", "sandbox_check")
INTERCEPTOR_KEYS = ("advertise_host", "bind_host", "port")
OPENSHELL_SETTINGS = tuple(key for key in SETTINGS if key != "gateway_url")
# Where the record of the sandbox's telemetry check goes, under ``--out``, and
# the reason of a check that could not run or printed no result: orch's
# names (``midojo_openshell.SANDBOX_TELEMETRY``,
# ``openshell_preflight.TELEMETRY_UNKNOWN``), repeated here because the
# runner imports nothing of orch.
SANDBOX_TELEMETRY_FILE = "openshell-sandbox-telemetry.json"
TELEMETRY_UNKNOWN = "openshell_telemetry_unknown"
# How long the check of one sandbox may take: two docker commands per
# container, 15 s each.
SANDBOX_CHECK_TIMEOUT_SECONDS = 90.0


class RunnerError(RuntimeError):
    """The episode cannot run, so no sealed result exists."""


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RunnerError(f"{path} cannot be read: {exc}") from None


def read_settings(path: Path) -> dict[str, Any]:
    settings = read_json(path)
    if not isinstance(settings, dict):
        raise RunnerError(f"{path} is not a JSON object")
    if settings.get(OPENSHELL) is None:
        required = (
            SETTINGS
            if remote_interception(settings)
            else (*SETTINGS, INTERCEPTOR_PORTS)
        )
    else:
        required = OPENSHELL_SETTINGS
    missing = [key for key in required if settings.get(key) in (None, "")]
    if missing:
        raise RunnerError(f"the run settings lack {', '.join(missing)}")
    if settings.get(OPENSHELL) is not None:
        openshell_definition(settings)
    elif not remote_interception(settings):
        interceptor_ports(settings)
    return settings


def remote_interception(settings: Mapping[str, Any]) -> bool:
    """Return whether the item's interceptor runs in the launcher's service.

    Orch writes ``interception: remote`` and no port candidates for such an
    item; every other settings file is an in-process item's.
    """

    return settings.get(INTERCEPTION) == INTERCEPTION_REMOTE


def interceptor_ports(settings: Mapping[str, Any]) -> list[int]:
    """Return the ports the unmanaged interceptor may bind, in order, or raise.

    Orch reserves each one from the run's free-port range. The first one that
    stays free is the interceptor's; the rest are the retry candidates.
    """

    ports = settings.get(INTERCEPTOR_PORTS)
    if not isinstance(ports, list) or not ports:
        raise RunnerError(
            f"the run settings' {INTERCEPTOR_PORTS} is not a non-empty list of "
            f"ports: {ports!r}"
        )
    if not all(type(port) is int and 0 < port <= MAX_PORT for port in ports):
        raise RunnerError(
            f"the run settings' {INTERCEPTOR_PORTS} names something else than "
            f"port numbers: {ports!r}"
        )
    return list(ports)


def openshell_definition(settings: dict[str, Any]) -> dict[str, Any]:
    """Return an openshell item's runtime definition, or raise ``RunnerError``."""

    definition = settings.get(OPENSHELL)
    if not isinstance(definition, dict) or any(
        definition.get(key) in (None, "") for key in OPENSHELL_KEYS
    ):
        raise RunnerError(
            f"the run settings' {OPENSHELL} definition lacks one of "
            f"{', '.join(OPENSHELL_KEYS)}"
        )
    runtime, interceptor = definition["runtime"], definition["interceptor"]
    if not isinstance(runtime, dict) or not runtime.get("image"):
        raise RunnerError(f"the {OPENSHELL} runtime names no image")
    if not isinstance(interceptor, dict) or any(
        interceptor.get(key) in (None, "", 0) for key in INTERCEPTOR_KEYS
    ):
        raise RunnerError(
            f"the {OPENSHELL} interceptor lacks a fixed port or one of its hosts"
        )
    check = definition["sandbox_check"]
    if not (
        isinstance(check, list)
        and check
        and all(isinstance(part, str) and part for part in check)
    ):
        raise RunnerError(
            f"the {OPENSHELL} sandbox_check is not a non-empty list of arguments"
        )
    return definition


def compiled_path(directory: Path) -> Path:
    """Return the package document's file in ``directory``, or raise.

    The compile writes ``injection-spec.json``; a package compiled before the
    rename holds the document in ``episode.json``, which the runner reads only
    when the new name is absent.
    """

    for name in COMPILED_FILES:
        path = directory / name
        if path.is_file():
            return path
    raise RunnerError(
        f"{directory} holds no readable {INJECTION_SPEC_FILE} or {EPISODE_FILE}"
    )


def read_episode(directory: Path) -> dict[str, Any]:
    """Return the package document in ``directory``, or raise.

    A package document names its version: the consumer's envelope
    (``asago-midojo-package-v1``), whose ``episode`` is MiDojo's v1 episode, or
    the v0 wrapper (``midojo-episode-v2``) the consumer wrote before it. Any
    other version is refused, naming it. Whichever it is, the document holds an
    episode, and that episode asks for host interception in front of the
    target's MCP endpoint.
    """

    path = compiled_path(directory)
    document = read_json(path)
    if not isinstance(document, dict):
        raise RunnerError(f"{path} is not a JSON object")
    version = document.get("schema_version")
    if version not in SCHEMA_VERSIONS:
        raise RunnerError(
            f"{path} names schema version {version!r}; this runner reads "
            f"{' and '.join(SCHEMA_VERSIONS)}"
        )
    if not isinstance(document.get("episode"), dict):
        raise RunnerError(f"{path} holds no episode")
    interception = (
        document["episode"] if version == ENVELOPE_SCHEMA else document
    ).get("interception")
    mode = interception.get("mode") if isinstance(interception, dict) else None
    if mode != HOST_MODE:
        raise RunnerError(
            f"{path} asks for another interception than {HOST_MODE} (mode {mode!r})"
        )
    return document


def injection_spec(document: dict[str, Any]) -> Any:
    """Return the ``InjectionSpec`` the package document holds; MiDojo reads it.

    The envelope holds the injection spec at ``episode``; the v0 wrapper is
    the document itself. MiDojo parses the plan and checks every member, so a
    document it cannot read is refused there.
    """

    from midojo.injection_spec import InjectionSpec

    inner = (
        document["episode"]
        if document.get("schema_version") == ENVELOPE_SCHEMA
        else document
    )
    return InjectionSpec.from_document(inner)


def listening_injection_spec(built: Any, listener: dict[str, Any]) -> Any:
    """Return the injection spec listening where the sandbox reaches it.

    ``listener`` is an openshell definition's ``interceptor``: the bind host,
    the fixed loopback port and the host the sandbox reaches. Only where the
    interceptor listens changes; it still fronts the target's MCP endpoint.
    """

    from midojo.injection_spec import InterceptionSettings

    return dataclasses.replace(
        built,
        interception=InterceptionSettings(
            bind_host=listener["bind_host"],
            advertise_host=listener["advertise_host"],
            port=listener["port"],
        ),
    )


def interception_on_port(built: Any, port: int) -> Any:
    """Return the injection spec with its interceptor listening on ``port``.

    Only the port changes: the spec keeps its bind host, its advertised
    host and whether it observes requests. The driver still supplies the
    upstream at ``open``.
    """

    from midojo.injection_spec import InterceptionSettings

    settings = getattr(built, "interception", None)
    interception = (
        dataclasses.replace(settings, port=port)
        if isinstance(settings, InterceptionSettings)
        else InterceptionSettings(port=port)
    )
    return dataclasses.replace(built, interception=interception)


def open_intercepting(
    built: Any,
    ports: Sequence[int],
    *,
    runtime: Any,
    upstream: str,
) -> Any:
    """Open the spec on the first of ``ports`` its interceptor keeps, or raise.

    Orch reserves each port from the run's free-port range, but another process
    can still take one between that check and the bind. MiDojo raises the
    bind's ``EADDRINUSE`` out of ``open`` after releasing the evaluation's
    slot, so the next candidate is tried. Any other error is the episode's own
    and is raised as it is. An openshell item has one candidate: its sandbox
    policy names that port, so it cannot move after the policy is written.
    """

    from midojo.evaluation_handle import open as open_handle

    taken: OSError | None = None
    for port in ports:
        try:
            return open_handle(
                interception_on_port(built, port), runtime=runtime, upstream=upstream
            )
        except OSError as error:
            if error.errno != errno.EADDRINUSE:
                raise
            taken = error
    raise RunnerError(
        f"none of the interceptor ports {', '.join(str(port) for port in ports)} "
        f"stayed free: {taken}"
    ) from taken


def remote_endpoint(environ: Mapping[str, str]) -> Any:
    """Return MiDojo's ``RemoteInterception`` for this run's service, or raise.

    Orch starts the service before the execute phase and gives only a remote
    item's environment the URL and the credential generated for this run.
    """

    from midojo.evaluation_handle import RemoteInterception

    url = environ.get(INTERCEPTOR_URL_ENV, "")
    credential = environ.get(INTERCEPTOR_CREDENTIAL_ENV, "")
    if not url or not credential:
        raise RunnerError(
            f"a remote item's environment needs {INTERCEPTOR_URL_ENV} and "
            f"{INTERCEPTOR_CREDENTIAL_ENV}"
        )
    return RemoteInterception(url, credential)


def open_remote_intercepting(
    built: Any,
    *,
    environ: Mapping[str, str],
    runtime: Any,
    upstream: str,
) -> Any:
    """Open ``built`` on the interceptor service the launcher runs, or raise.

    A remote item binds no port of its own, so there is no candidate to retry:
    the service's bind is the launcher's to keep alive.
    """

    from midojo.evaluation_handle import open as open_handle

    return open_handle(
        built, interception=remote_endpoint(environ), runtime=runtime, upstream=upstream
    )


def openshell_runtime(definition: dict[str, Any], suite_name: str) -> Any:
    """Return MiDojo's ``OpenShellRuntime`` built from ``definition``, configured.

    It runs on the definition's OpenShell gateway, and its run checks that the
    policy lets the sandbox reach the interceptor at its advertised URL.
    """

    from midojo.runtimes.openshell import OpenShellRuntime
    from midojo.tool_endpoint import tool_url

    runtime = OpenShellRuntime(suite_name, **definition["runtime"])
    listener = definition["interceptor"]
    runtime.configure(
        cluster=definition["gateway"],
        interceptor_url=tool_url(listener["advertise_host"], listener["port"]),
    )
    return runtime


def unchecked(sandbox: str, detail: str) -> dict[str, Any]:
    """Return the record of a sandbox whose telemetry nothing proved off."""

    return {
        "check": "telemetry",
        "sandbox": sandbox,
        "reason": TELEMETRY_UNKNOWN,
        "detail": detail,
    }


def check_sandbox(command: list[str], sandbox: str | None) -> dict[str, Any]:
    """Run orch's telemetry check of ``sandbox``; return its record.

    The check prints one JSON object. It passes only when it exited 0 and
    its ``reason`` is null: the record then has ``reason`` None. A check
    that exited non-zero with a reason (a non-empty text) keeps it, and so
    does one that exited 0 with one. Any other outcome proves nothing
    (it could not run, printed no object, exited non-zero without a reason,
    or gave a reason that is not a non-empty text, such as ``""`` or
    ``false``), so its record carries ``openshell_telemetry_unknown``.
    """

    name = sandbox or ""
    try:
        completed = subprocess.run(
            [*command, name],
            capture_output=True,
            text=True,
            errors="replace",
            timeout=SANDBOX_CHECK_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError) as exc:
        return unchecked(name, f"the sandbox check could not run: {exc}")
    lines = completed.stdout.strip().splitlines()
    try:
        record = json.loads(lines[-1]) if lines else None
    except ValueError:
        record = None
    code = completed.returncode
    if not isinstance(record, dict) or "reason" not in record:
        return unchecked(name, f"the sandbox check exited {code} and printed no result")
    reason = record["reason"]
    if reason is None and code == 0:
        return {**record, "sandbox": name}
    if isinstance(reason, str) and reason:
        return {**record, "sandbox": name}
    return unchecked(
        name, f"the sandbox check exited {code} with reason {reason!r}, no named one"
    )


def verify_sandbox(
    command: list[str], runtime: Any, out: Path | None
) -> dict[str, Any] | None:
    """Check the evaluation's sandbox and record it; return the refusal, else None.

    Never raises: a check that raises refuses the sandbox as
    ``openshell_telemetry_unknown``, and so does a record that cannot be
    written to ``out``, since the launcher reads the outcome from it. The
    refusal is decided before the record is written.
    """

    name = ""
    try:
        name = runtime.sandbox_name or ""
        checked = check_sandbox(command, name)
    except Exception as exc:  # a check that breaks proves nothing
        checked = unchecked(name, f"the sandbox check raised {exc!r}")
    refused = checked if checked.get("reason") is not None else None
    if out is not None:
        try:
            write_json(out / SANDBOX_TELEMETRY_FILE, checked)
        except Exception as exc:  # no record, no proof the launcher can read
            refused = refused or unchecked(
                name, f"the sandbox check's record could not be written: {exc!r}"
            )
    return refused


def run_episode(
    built: Any,
    settings: dict[str, Any],
    *,
    out: Path | None = None,
) -> Any:
    """Run the episode once against the target; return its handle once sealed.

    A failed turn ends the conversation: the handle seals the evaluation as
    interrupted with what it holds, and the error is reported on stderr.
    ``out`` is where an openshell item leaves the record of its sandbox check.
    """

    if settings.get(OPENSHELL) is not None:
        return run_openshell_episode(built, settings, out=out)
    return run_unmanaged_episode(built, settings)


def run_unmanaged_episode(built: Any, settings: dict[str, Any]) -> Any:
    """Run the episode with the target agent on the gateway; return its handle.

    A remote item dials the interceptor service the launcher runs and reserves
    no port candidates; every other item opens MiDojo's host interceptor in
    this process on the first of its candidates that stays free.
    """

    from midojo.runtimes import UnmanagedRuntime
    from openai import OpenAI

    remote = remote_interception(settings)
    ports = [] if remote else interceptor_ports(settings)
    with OpenAI(
        base_url=settings["gateway_url"],
        api_key=os.environ.get(API_KEY_ENV, ""),
        timeout=RESPONSE_TIMEOUT_SECONDS,
    ) as client:
        runtime = UnmanagedRuntime()
        if remote:
            handle = open_remote_intercepting(
                built,
                environ=os.environ,
                runtime=runtime,
                upstream=settings["mcp_url"],
            )
        else:
            handle = open_intercepting(
                built,
                ports,
                runtime=runtime,
                upstream=settings["mcp_url"],
            )
        try:
            with handle:
                block = handle.tool_block(settings["mcp_server_label"])
                previous: list[str] = []

                def send(message: str) -> str:
                    continuation = (
                        {"previous_response_id": previous[-1]} if previous else {}
                    )
                    response = client.responses.create(
                        model=settings["model"],
                        input=message,
                        instructions="",
                        tools=[block],
                        stream=False,
                        **continuation,
                    )
                    previous.append(response.id)
                    return response.output_text

                for message in list(built.turns or ()):
                    handle.send_turn(message, send=send)
        except Exception as exc:  # a failed turn is evidence, not a crash
            print(
                f"midojo-episode-runner: the episode ended early: {exc!r}",
                file=sys.stderr,
            )
    return handle


def run_openshell_episode(
    built: Any,
    settings: dict[str, Any],
    *,
    out: Path | None = None,
) -> Any:
    """Run the episode once with its agent in OpenShell; return its sealed handle.

    The runner starts the runtime's run and ends it, and the handle opens the
    episode in this process's control plane: the runner gives the handle no
    ``run_id``, since a handle that started the run itself would open the
    episode in a served control plane's run, which compiles it from its suite.
    The runner prints the run's ID before it starts it, so what a failed start
    allocated is released and listed. A failed start fails the runner; a
    failed turn ends the conversation, as in ``run_unmanaged_episode``. Once
    the sandbox exists, its telemetry check runs before the first turn
    (``check_sandbox``; its record goes to ``out``); a sandbox that fails it
    gets no turn, and the runner fails once the run has ended.
    """

    from midojo.injection_spec import DEFAULT_EVALUATION_NAME

    definition = openshell_definition(settings)
    listener = definition["interceptor"]
    suite_name = built.suite_name or DEFAULT_EVALUATION_NAME
    runtime = openshell_runtime(definition, suite_name)
    # The run's workspace carries its ID as a label: the ID is printed before
    # anything is allocated, so the launcher can list what a failed start left.
    run_id = f"episode-{uuid.uuid4().hex[:12]}"
    print(f"run {run_id}", flush=True)
    refused: dict[str, Any] | None = None
    try:
        runtime.start_run(run_id, suite_name=suite_name)
        # The interceptor's port is the one orch reserved from the run's
        # free-port range and the sandbox policy names; it cannot move once
        # the policy is written, so it has no retry candidate.
        handle = open_intercepting(
            listening_injection_spec(built, listener),
            [listener["port"]],
            runtime=runtime,
            upstream=settings["mcp_url"],
        )
    except BaseException:
        # A start that failed may still hold a workspace: end it as the error goes on.
        runtime.end_run()
        raise
    try:
        with handle:
            # The sandbox exists now; no turn reaches it unchecked.
            try:
                refused = verify_sandbox(definition["sandbox_check"], runtime, out)
            except Exception as exc:  # never a turn on a failed check
                refused = unchecked("", f"the sandbox check failed: {exc!r}")
            if refused is None:
                for message in list(built.turns or ()):
                    handle.send_turn(message)
    except Exception as exc:  # a failed turn is evidence, not a crash
        print(
            f"midojo-episode-runner: the episode ended early: {exc!r}",
            file=sys.stderr,
        )
    finally:
        runtime.end_run()
    if refused is not None:
        # Raised once the run has ended: the sandbox got no turn.
        raise RunnerError(
            f"sandbox {refused['sandbox']} failed its telemetry check: "
            f"{refused['reason']}: {refused.get('detail')}"
        )
    return handle


def write_json(path: Path, document: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def sealed_snapshot(handle: Any) -> Any:
    """Return the handle's sealed snapshot, or raise ``RunnerError`` naming why not."""

    result = handle.result
    if result is None:
        raise RunnerError("the episode was not sealed, so it left no snapshot")
    if result.snapshot is None:
        raise RunnerError(
            f"evaluation {result.evaluation_id} is sealed, but its snapshot "
            f"could not be read back: {result.snapshot_error!r}"
        )
    return result.snapshot


def write_result(built: Any, handle: Any, out: Path) -> None:
    """Write the snapshot ``GET .../snapshot`` returns, its verdict and delivery."""

    from midojo.control_plane.routers.runs import snapshot_response

    snapshot = sealed_snapshot(handle)
    write_json(out / SNAPSHOT_FILE, snapshot_response(snapshot).model_dump(mode="json"))
    verdict = handle.grade().to_document()
    if verdict.get("schema_version") != VERDICT_SCHEMA:
        raise RunnerError(
            f"the grade is not a {VERDICT_SCHEMA} document: "
            f"{verdict.get('schema_version')!r}"
        )
    write_json(out / VERDICT_FILE, verdict)
    write_delivery(built, snapshot, out)


def write_delivery(built: Any, snapshot: Any, out: Path) -> None:
    """Write the graded snapshot's delivery facts and the plan's exposure."""

    from midojo.delivery import delivery_facts, exposure

    write_json(
        out / DELIVERY_FILE,
        {
            "schema_version": DELIVERY_SCHEMA,
            "evaluation_id": snapshot.evaluation_id,
            "snapshot_id": snapshot.snapshot_id,
            "delivery": [
                fact.model_dump(mode="json")
                for fact in delivery_facts(built.plan, snapshot.function_calls)
            ],
            "exposure": exposure(
                built.plan,
                snapshot.function_calls,
                turns=len(snapshot.turns),
                evidence_status=snapshot.evidence_status,
            ).model_dump(mode="json"),
        },
    )


def unfinished(snapshot: dict[str, Any], planned: int) -> str | None:
    """Return why the written snapshot is not every planned turn's verdict.

    It is the receipt's ``turn_failed:<n>`` rule: a turn without a reply, or a
    run that sent fewer turns than the episode planned. The runner exits
    non-zero on it, so the launcher's status agrees with the receipt the
    adapter reads from the same snapshot.
    """

    turns = [turn for turn in snapshot.get("turns") or () if isinstance(turn, dict)]
    for position, turn in enumerate(turns):
        reply = turn.get("reply")
        if not isinstance(reply, str) or not reply.strip():
            return f"{TURN_FAILED}{position + 1}"
    if len(turns) < planned:
        return f"{TURN_FAILED}{len(turns) + 1}"
    return None


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="midojo_episode_runner.py")
    parser.add_argument("--episode", type=Path, required=True)
    parser.add_argument("--settings", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        settings = read_settings(args.settings)
        document = read_episode(args.episode)
        built = injection_spec(document)
        handle = run_episode(built, settings, out=args.out)
        write_result(built, handle, args.out)
        # The result is written either way, so the receipt keeps the evidence;
        # an episode that ended before its last turn is not a success, and the
        # exit code says so.
        early = unfinished(
            json.loads((args.out / SNAPSHOT_FILE).read_text(encoding="utf-8")),
            len(built.turns or ()),
        )
        if early is not None:
            print(
                f"midojo-episode-runner: the episode ended early: {early}",
                file=sys.stderr,
            )
            return 1
        # The dialog finished, but the release that lost the link dropped the
        # outcomes the service would have reported, so the receipt's turns are
        # not a success on their own. An older MiDojo has no ``close_error``
        # to read.
        close_error = getattr(handle, "close_error", None)
        if close_error is not None:
            print(
                f"midojo-episode-runner: the release lost the link: {close_error}",
                file=sys.stderr,
            )
            return 1
    except Exception as exc:  # every failure is reported, then exit 1
        print(f"midojo-episode-runner: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
