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
model.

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
import sys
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
    missing = [key for key in SETTINGS if settings.get(key) in (None, "")]
    if missing:
        raise RunnerError(f"the run settings lack {', '.join(missing)}")
    return settings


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


def interception(document: dict[str, Any], upstream: str) -> Any:
    """Return MiDojo's host interception in front of ``upstream``.

    Its interceptors block each tool whose write disposition is ``block``:
    MiDojo records the call as blocked and the target never sees it.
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

    return BlockingInterception(upstream=upstream, blocked=blocked(document))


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
    built: Any, document: dict[str, Any], settings: dict[str, Any]
) -> Any:
    """Run the episode once against the target; return its context once sealed.

    A failed turn ends the conversation; the context seals the evaluation
    with what it holds, and the error is reported on stderr.
    """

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
        context = asyncio.run(run_episode(built, document, settings))
        write_result(built, context, args.out)
    except Exception as exc:  # every failure is reported, then exit 1
        print(f"midojo-episode-runner: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
