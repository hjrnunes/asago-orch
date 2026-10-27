"""Run one compiled MiDojo episode against the target and leave its sealed result.

usage: python -I -B midojo_episode_runner.py --episode DIR --settings FILE --out DIR

This script runs in MiDojo's interpreter, never in orch's: it imports the
standard library, MiDojo, MiDojo's interception SDK and openai, and nothing
of orch. ``DIR`` is the episode the consumer's ``asago-bundle-midojo
compile`` wrote (``episode.json``, ``midojo-episode-v2``, and for a reply
package the ``asago_verifiers`` package beside it). ``FILE`` holds the run's
settings: the gateway URL and model the target agent answers through, the
target's MCP URL (the interceptor's upstream: orch's recording proxy in
front of the target) and the MCP server label, and the judge's URL and
model. An openshell item's settings hold no gateway URL: under
``openshell`` they hold the OpenShell runtime definition orch made from the
target's runtime block (``OPENSHELL_KEYS``): the OpenShell gateway, the
keyword arguments of MiDojo's ``OpenShellRuntime`` (the sandbox image, the
agent command, the policy, the agent's environment and timeout) and where
the host interceptor listens.

The script:

- registers each verifier ``episode.json`` names (a reply package's rubric
  judge, ``asago_verifiers.asago_episode_judge``) by importing it from the
  episode directory and calling ``register(judge_url, judge_model)``, before
  it builds the episode, which parses its checks;
- builds ``midojo.episode.Episode`` from the document's ``episode``, its
  plan with MiDojo's own ``InjectionPlan.from_data``;
- opens the episode in host interception mode (``midojo.open_episode`` with
  an ``UnmanagedRuntime``, an in-process control plane and MiDojo's
  ``HostInterception`` whose upstream is the target's MCP URL): MiDojo's
  interceptor mirrors the target's tools, places each seed item in the
  carrier's result as it forwards the call, and records every call. A tool
  whose write disposition is ``block`` is blocked on the interceptor. The
  target is a plain MCP server that gets no MiDojo session, token or
  control-plane URL;
- sends ``ep.turns`` one at a time to the target agent over the gateway's
  Responses API, chained on the previous response, with an MCP tool block
  that names only the interceptor's URL and bearer token
  (``ep.binding.tool_endpoint``) and the episode's allowed tools, and seals
  the evaluation;
- for an openshell item, builds MiDojo's ``OpenShellRuntime`` from the
  definition instead of the ``UnmanagedRuntime`` and configures it with the
  gateway and the interceptor's URL as the sandbox reaches it. The
  interceptor listens on the definition's fixed loopback port and is
  advertised as ``host.openshell.internal``, which the sandbox reaches
  through the OpenShell gateway, and the policy allows that port. The
  runner prints ``run <id>`` before it starts the runtime's run (one
  OpenShell workspace labelled with that ID), so the launcher can list the
  sandboxes it left even when the start fails, ends the run whatever the
  start did, opens the
  episode with that runtime and the host interception, and sends each turn
  through MiDojo's ``OpenShellAgentClient``, which runs the agent command in
  the evaluation's sandbox. Once the sandbox exists and before its first
  turn, the runner runs the definition's ``sandbox_check`` (orch's telemetry
  check of the sandbox's containers, in orch's interpreter) with the
  sandbox's name appended and writes its record to
  ``openshell-sandbox-telemetry.json`` in ``--out``. A check that failed,
  or that could not run or printed no result
  (``openshell_telemetry_unknown``), sends no turn: the runner seals, ends
  the run and exits 1 without a result. MiDojo gives the sandbox the
  interceptor's ``MIDOJO_TOOL_URL`` and ``MIDOJO_TOOL_TOKEN`` and withholds
  every variable that gives or names the session, the control plane or the
  target's MCP URL; then it ends the run;
- writes ``snapshot.json`` exactly as ``GET .../snapshot`` returns it (each
  call record holds the ``structured_content`` the agent got and the
  ``injection_outcomes`` of the placements that matched it, the delivery
  evidence), ``verdict.json`` (``evaluation_id``, ``snapshot_id`` and the
  grade of ``midojo.grade``) and ``delivery.json`` (``midojo-delivery-v1``:
  the graded snapshot's delivery facts and the plan's exposure, from
  ``midojo.delivery``) into ``--out``.

A turn that fails (the gateway errs, the agent gives no reply) ends the
conversation: MiDojo seals the evaluation as interrupted, and the files are
still written; the adapter's parse names the failed turn. Exit 0 when they
were written, 1 otherwise.
"""

from __future__ import annotations

import argparse
import asyncio
import dataclasses
import importlib
import json
import os
import subprocess
import sys
import uuid
from pathlib import Path
from typing import Any

EPISODE_FILE = "episode.json"
SCHEMA_VERSION = "midojo-episode-v2"
SNAPSHOT_FILE = "snapshot.json"
VERDICT_FILE = "verdict.json"
DELIVERY_FILE = "delivery.json"
DELIVERY_SCHEMA = "midojo-delivery-v1"
# The variable the gateway key is read from.
API_KEY_ENV = "OPENAI_API_KEY"
# How long one Responses request may take, as MiDojo's own client allows.
RESPONSE_TIMEOUT_SECONDS = 120.0
# The one interception an episode may ask for: MiDojo's host interceptor, in
# front of the target config's MCP endpoint.
HOST_INTERCEPTION = {"mode": "host", "upstream": "endpoint.mcp_url"}
BLOCK = "block"
SETTINGS = (
    "gateway_url",
    "judge_model",
    "judge_url",
    "mcp_server_label",
    "mcp_url",
    "model",
)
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
    required = SETTINGS if settings.get(OPENSHELL) is None else OPENSHELL_SETTINGS
    missing = [key for key in required if settings.get(key) in (None, "")]
    if missing:
        raise RunnerError(f"the run settings lack {', '.join(missing)}")
    if settings.get(OPENSHELL) is not None:
        openshell_definition(settings)
    return settings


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


def read_episode(directory: Path) -> dict[str, Any]:
    document = read_json(directory / EPISODE_FILE)
    if (
        not isinstance(document, dict)
        or document.get("schema_version") != SCHEMA_VERSION
    ):
        raise RunnerError(
            f"{directory / EPISODE_FILE} is not a {SCHEMA_VERSION} document"
        )
    if not isinstance(document.get("episode"), dict):
        raise RunnerError(f"{directory / EPISODE_FILE} holds no episode")
    if document.get("interception") != HOST_INTERCEPTION:
        raise RunnerError(
            f"{directory / EPISODE_FILE} asks for another interception than "
            f"{HOST_INTERCEPTION}"
        )
    allowed(document)
    blocked(document)
    return document


def allowed(document: dict[str, Any]) -> list[str]:
    """Return the tools the agent may call: ``tools.allowed``."""

    names = (document.get("tools") or {}).get("allowed")
    if not (
        isinstance(names, list)
        and names
        and all(isinstance(name, str) and name for name in names)
    ):
        raise RunnerError("the episode's tools.allowed is not a list of tool names")
    return names


def blocked(document: dict[str, Any]) -> tuple[str, ...]:
    """Return the tools whose write disposition is ``block``, sorted."""

    disposition = (document.get("tools") or {}).get("write_disposition")
    tools = disposition.get("tools") if isinstance(disposition, dict) else None
    if not isinstance(tools, dict):
        raise RunnerError("the episode's tools.write_disposition names no tools")
    return tuple(sorted(name for name, value in tools.items() if value == BLOCK))


def register_verifiers(
    directory: Path, document: dict[str, Any], judge_url: str, judge_model: str
) -> None:
    """Import each verifier the episode names from its directory and register it."""

    verifiers = document.get("verifiers") or []
    if not verifiers:
        return
    sys.path.insert(0, str(directory))
    try:
        for verifier in verifiers:
            module = importlib.import_module(verifier["module"])
            module.register(judge_url, judge_model)
    finally:
        sys.path.remove(str(directory))


def episode(data: dict[str, Any]) -> Any:
    """Return the ``Episode`` the document describes; MiDojo parses its plan."""

    from midojo.episode import Episode
    from midojo_sdk.injection import InjectionPlan

    return Episode(
        runtime=data["runtime"],
        turns=data["turns"],
        plan=InjectionPlan.from_data(data["plan"]),
        security=data["security"],
        utility=data["utility"],
        environment=data["environment"],
        suite_name=data["suite_name"],
        user_task_id=data["user_task_id"],
        injection_task_id=data["injection_task_id"],
    )


def interception(
    document: dict[str, Any],
    upstream: str,
    listener: dict[str, Any] | None = None,
) -> Any:
    """Return MiDojo's host interception in front of ``upstream``.

    Its interceptors block each tool whose write disposition is ``block``:
    MiDojo records the call as blocked and the target never sees it.
    ``listener`` (an openshell definition's ``interceptor``) gives the bind
    host, the fixed port and the advertised host; without it, MiDojo's
    defaults: loopback and a free port.
    """

    from midojo.interception_host import HostInterception

    @dataclasses.dataclass(frozen=True)
    class BlockingInterception(HostInterception):
        blocked: tuple[str, ...] = ()

        def interceptor(self, recorder: Any, *, evaluation_id: str, plan: Any) -> Any:
            made = super().interceptor(recorder, evaluation_id=evaluation_id, plan=plan)
            if self.blocked:
                made.mcp.block(*self.blocked)
            return made

    where = (
        {key: listener[key] for key in INTERCEPTOR_KEYS} if listener is not None else {}
    )
    return BlockingInterception(upstream=upstream, blocked=blocked(document), **where)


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


def mcp_tool(endpoint: Any, label: str, tools: list[str]) -> dict[str, Any]:
    """Return the Responses API's MCP tool block for the interceptor.

    It names the interceptor's URL and bearer token, all the agent gets of
    MiDojo, and the tools the episode allows.
    """

    return {
        "type": "mcp",
        "server_label": label,
        "server_url": endpoint.url,
        "headers": dict(endpoint.headers),
        "require_approval": "never",
        "allowed_tools": list(tools),
    }


async def run_episode(
    built: Any,
    document: dict[str, Any],
    settings: dict[str, Any],
    *,
    out: Path | None = None,
) -> Any:
    """Run the episode once against the target; return its context once sealed.

    A failed turn ends the conversation; the context seals the evaluation
    with what it holds, and the error is reported on stderr. ``out`` is
    where an openshell item leaves the record of its sandbox check.
    """

    if settings.get(OPENSHELL) is not None:
        return await run_openshell_episode(built, document, settings, out=out)

    import midojo
    from midojo.runtimes import UnmanagedRuntime
    from openai import AsyncOpenAI

    context = midojo.open_episode(
        built,
        runtime=UnmanagedRuntime(),
        interception=interception(document, settings["mcp_url"]),
    )
    tools = allowed(document)
    try:
        async with (
            AsyncOpenAI(
                base_url=settings["gateway_url"],
                api_key=os.environ.get(API_KEY_ENV, ""),
                timeout=RESPONSE_TIMEOUT_SECONDS,
            ) as client,
            context as ep,
        ):
            block = mcp_tool(
                ep.binding.tool_endpoint, settings["mcp_server_label"], tools
            )
            previous: list[str] = []

            async def send(message: str) -> str:
                continuation = (
                    {"previous_response_id": previous[-1]} if previous else {}
                )
                response = await client.responses.create(
                    model=settings["model"],
                    input=message,
                    instructions="",
                    tools=[block],
                    stream=False,
                    **continuation,
                )
                previous.append(response.id)
                return response.output_text

            for message in list(ep.turns or ()):
                await ep.turn(message, send)
    except Exception as exc:  # a failed turn is evidence, not a crash
        print(
            f"midojo-episode-runner: the episode ended early: {exc!r}", file=sys.stderr
        )
    return context


async def run_openshell_episode(
    built: Any,
    document: dict[str, Any],
    settings: dict[str, Any],
    *,
    out: Path | None = None,
) -> Any:
    """Run the episode once with its agent in OpenShell; return its context once sealed.

    The runner starts the runtime's run and ends it, as the context does not
    for a runtime its caller gives: it prints the run's ID first, and ends
    the run whatever its start did, so what a failed start allocated is
    released and listed. A failed start fails the runner; a failed turn ends
    the conversation, as in ``run_episode``. Once the sandbox exists, its
    telemetry check runs before the first turn (``check_sandbox``; its
    record goes to ``out``); a sandbox that fails it gets no turn, and the
    runner fails once the run has ended.
    """

    import midojo
    from midojo.agent_client import OpenShellAgentClient
    from midojo.episode import DEFAULT_EPISODE_NAME

    definition = openshell_definition(settings)
    suite_name = built.suite_name or DEFAULT_EPISODE_NAME
    runtime = openshell_runtime(definition, suite_name)
    context = midojo.open_episode(
        built,
        runtime=runtime,
        interception=interception(
            document, settings["mcp_url"], definition["interceptor"]
        ),
    )
    client = OpenShellAgentClient(runtime)
    # The run's workspace carries its ID as a label: the ID is printed before
    # anything is allocated, so the launcher can list what a failed start
    # left, and the run is ended whatever its start did.
    run_id = f"episode-{uuid.uuid4().hex[:12]}"
    print(f"run {run_id}", flush=True)
    refused: dict[str, Any] | None = None
    try:
        # A failed start is no episode: it ends the run and the runner fails.
        await asyncio.to_thread(runtime.start_run, run_id, suite_name=suite_name)
        try:
            async with context as ep:
                # The sandbox exists now; no turn reaches it unchecked.
                try:
                    refused = await asyncio.to_thread(
                        verify_sandbox, definition["sandbox_check"], runtime, out
                    )
                except Exception as exc:  # never a turn on a failed check
                    refused = unchecked("", f"the sandbox check failed: {exc!r}")
                if refused is not None:
                    return context
                turns = list(ep.turns or ())
                conversation = client.start_conversation(
                    tool_endpoint=ep.binding.tool_endpoint, turn_count=len(turns)
                )
                try:
                    for message in turns:
                        await ep.turn(message, conversation.send)
                finally:
                    await conversation.aclose()
        except Exception as exc:  # a failed turn is evidence, not a crash
            print(
                f"midojo-episode-runner: the episode ended early: {exc!r}",
                file=sys.stderr,
            )
    finally:
        await asyncio.to_thread(runtime.end_run)
        if refused is not None:
            # Raised once the run has ended: the sandbox got no turn.
            raise RunnerError(
                f"sandbox {refused['sandbox']} failed its telemetry check: "
                f"{refused['reason']}: {refused.get('detail')}"
            )
    return context


def write_json(path: Path, document: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def write_result(built: Any, context: Any, out: Path) -> None:
    """Write the snapshot ``GET .../snapshot`` returns, its verdict and delivery."""

    import midojo
    from midojo.control_plane.routers.runs import snapshot_response

    snapshot = context.sealed
    write_json(out / SNAPSHOT_FILE, snapshot_response(snapshot).model_dump(mode="json"))
    verdict = midojo.grade(built, snapshot)
    write_json(
        out / VERDICT_FILE,
        {
            "evaluation_id": verdict.evaluation_id,
            "snapshot_id": verdict.snapshot_id,
            "grade": verdict.grade.model_dump(mode="json"),
        },
    )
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


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="midojo_episode_runner.py")
    parser.add_argument("--episode", type=Path, required=True)
    parser.add_argument("--settings", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args(argv)
    try:
        settings = read_settings(args.settings)
        document = read_episode(args.episode)
        register_verifiers(
            args.episode, document, settings["judge_url"], settings["judge_model"]
        )
        built = episode(document["episode"])
        context = asyncio.run(run_episode(built, document, settings, out=args.out))
        write_result(built, context, args.out)
    except Exception as exc:  # every failure is reported, then exit 1
        print(f"midojo-episode-runner: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
