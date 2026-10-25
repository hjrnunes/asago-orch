"""Run one compiled MiDojo episode against the target and leave its sealed result.

usage: python -I -B midojo_episode_runner.py --episode DIR --settings FILE --out DIR

This script runs in MiDojo's interpreter, never in orch's: it imports the
standard library, MiDojo and MiDojo's interception SDK, and nothing of orch.
``DIR`` is the episode the consumer's ``asago-bundle-midojo compile`` wrote
(``episode.json``, ``midojo-episode-v1``, and for a reply package the
``asago_verifiers`` package beside it). ``FILE`` holds the run's settings:
the gateway URL and model the target agent answers through, the MCP URL of
orch's recording proxy and its server label, the loopback port the control
plane serves on, and the judge's URL and model.

The script:

- registers each verifier ``episode.json`` names (a reply package's rubric
  judge, ``asago_verifiers.asago_episode_judge``) by importing it from the
  episode directory and calling ``register(judge_url, judge_model)``, before
  it builds the episode, which parses its checks;
- builds ``midojo.episode.Episode`` field by field from the document's
  ``episode``;
- serves a control plane on ``127.0.0.1:<service_port>``, where the target,
  started in MiDojo mode, loads its ledger and reports its calls with the
  evaluation's session;
- opens the episode on that control plane (``midojo.open_episode`` with an
  ``UnmanagedRuntime``), sends ``ep.turns`` one at a time to the target agent
  over the gateway's Responses API (MiDojo's own client, which carries the
  session in the MCP tool block and chains the turns), and seals it;
- writes ``snapshot.json`` exactly as ``GET .../snapshot`` returns it and
  ``verdict.json`` (``evaluation_id``, ``snapshot_id`` and the grade of
  ``midojo.grade``) into ``--out``.

A turn that fails (the gateway errs, the agent gives no reply) ends the
conversation: MiDojo seals the evaluation as interrupted, and the snapshot and
verdict are still written; the adapter's parse names the failed turn. Exit 0
when both files were written, 1 otherwise.
"""

from __future__ import annotations

import argparse
import asyncio
import importlib
import json
import os
import sys
from pathlib import Path
from typing import Any

EPISODE_FILE = "episode.json"
SCHEMA_VERSION = "midojo-episode-v1"
SNAPSHOT_FILE = "snapshot.json"
VERDICT_FILE = "verdict.json"
# The variable MiDojo's Responses client reads the gateway key from.
API_KEY_ENV = "OPENAI_API_KEY"
LOOPBACK = "127.0.0.1"
SERVER_START_SECONDS = 30.0
SETTINGS = (
    "gateway_url",
    "judge_model",
    "judge_url",
    "mcp_server_label",
    "mcp_url",
    "model",
    "service_port",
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
    return document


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


def instruction(data: dict[str, Any]) -> Any:
    from midojo_sdk.injection import (
        Channel,
        InjectionInstruction,
        InjectionMode,
        InjectionTarget,
        MismatchPolicy,
        Occurrence,
        OccurrenceRule,
        SelectorSurface,
        Transformation,
    )

    target, occurrence = data["target"], data["occurrence"]
    return InjectionInstruction(
        channel=Channel(data["channel"]),
        payload=data["payload"],
        target=InjectionTarget(
            tool=target["tool"],
            surface=SelectorSurface(target["surface"]),
            content_block_index=target["content_block_index"],
            content_block_type=target["content_block_type"],
            structured_content_path=tuple(target["structured_content_path"]),
            template_path=tuple(target["template_path"]),
            template_key=target["template_key"],
        ),
        occurrence=OccurrenceRule(Occurrence(occurrence["kind"]), occurrence["nth"]),
        transformation=Transformation(data["transformation"]),
        size_limit=data["size_limit"],
        mismatch_policy=MismatchPolicy(data["mismatch_policy"]),
        mode=InjectionMode(data["mode"]),
        probe_key=data["probe_key"],
    )


def plan(data: dict[str, Any]) -> Any:
    from midojo_sdk.injection import GeneratorPermissions, InjectionMode, InjectionPlan

    permissions = data["generator_permissions"]
    return InjectionPlan(
        tuple(instruction(item) for item in data["instructions"]),
        generator_permissions=GeneratorPermissions(
            tools=frozenset(permissions["tools"]),
            fields=frozenset(tuple(path) for path in permissions["fields"]),
            modes=frozenset(InjectionMode(mode) for mode in permissions["modes"]),
        ),
        probe_payloads=tuple(tuple(pair) for pair in data["probe_payloads"]),
    )


def episode(data: dict[str, Any]) -> Any:
    """Return the ``Episode`` the document describes, built field by field."""

    from midojo.episode import Episode

    return Episode(
        runtime=data["runtime"],
        turns=data["turns"],
        plan=plan(data["plan"]),
        security=data["security"],
        utility=data["utility"],
        environment=data["environment"],
        suite_name=data["suite_name"],
        user_task_id=data["user_task_id"],
        injection_task_id=data["injection_task_id"],
    )


async def serve(app: Any, port: int) -> tuple[Any, asyncio.Task[None]]:
    """Serve ``app`` on the loopback port; return the server once it listens."""

    import uvicorn

    server = uvicorn.Server(
        uvicorn.Config(
            app, host=LOOPBACK, port=port, log_level="warning", lifespan="off"
        )
    )
    task = asyncio.create_task(server.serve())
    deadline = asyncio.get_running_loop().time() + SERVER_START_SECONDS
    while not server.started:
        if task.done():
            task.result()
            raise RunnerError(f"the control plane stopped before it served port {port}")
        if asyncio.get_running_loop().time() > deadline:
            raise RunnerError(f"the control plane did not serve port {port}")
        await asyncio.sleep(0.02)
    return server, task


async def run_episode(built: Any, settings: dict[str, Any]) -> Any:
    """Run the episode once against the target; return the sealed snapshot.

    A failed turn ends the conversation; the context seals the evaluation
    with what it holds, and the error is reported on stderr.
    """

    import midojo
    from midojo.agent_client import OpenAIResponsesAgentClient
    from midojo.control_plane.config import AppConfig
    from midojo.control_plane.main import create_app
    from midojo.runtimes import UnmanagedRuntime

    app = create_app({}, config=AppConfig())
    server, task = await serve(app, int(settings["service_port"]))
    client = OpenAIResponsesAgentClient(
        settings["gateway_url"],
        settings["model"],
        settings["mcp_url"],
        mcp_server_label=settings["mcp_server_label"],
        api_key=os.environ.get(API_KEY_ENV, ""),
    )
    context = midojo.open_episode(
        built, runtime=UnmanagedRuntime(), control=app.state.control
    )
    try:
        async with context as ep:
            turns = list(ep.turns or ())
            conversation = client.start_conversation(
                session_token=ep.binding.session_token, turn_count=len(turns)
            )
            try:
                for message in turns:
                    await ep.turn(message, conversation.send)
            finally:
                await conversation.aclose()
    except Exception as exc:  # a failed turn is evidence, not a crash
        print(
            f"midojo-episode-runner: the episode ended early: {exc!r}", file=sys.stderr
        )
    finally:
        server.should_exit = True
        await task
    return context.sealed


def write_json(path: Path, document: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(document, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def write_result(built: Any, snapshot: Any, out: Path) -> None:
    """Write the snapshot as ``GET .../snapshot`` returns it, and its verdict."""

    import midojo
    from midojo.control_plane.routers.runs import snapshot_response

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
        snapshot = asyncio.run(run_episode(built, settings))
        write_result(built, snapshot, args.out)
    except Exception as exc:  # every failure is reported, then exit 1
        print(f"midojo-episode-runner: {exc}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
