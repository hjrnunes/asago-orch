"""A MiDojo openshell item: the runtime definition orch makes and the runner opens.

The target's ``runtime.openshell`` block and the item's sandbox values make
the OpenShell runtime definition; the entry writes it beside the runner's
settings, and the runner builds MiDojo's ``OpenShellRuntime`` from it and
opens the episode in host interception mode. The runner tests run it in
orch's interpreter with fake MiDojo modules that record each call; the last
test builds MiDojo's own runtime in the pinned interpreter and records the
sandbox it would create, without OpenShell. Nothing here runs OpenShell, a
target, or a model.
"""

from __future__ import annotations

import asyncio
import dataclasses
import importlib.util
import json
import subprocess
import sys
import types
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import yaml
from consumer_preparation import KLARNA_TARGET
from fake_midojo import FakeMidojoAdapter
from midojo_episode_run import MIDOJO_PYTHON
from test_config import _bundle_document, _load_bundle
from test_midojo_entry import make_entry, values
from test_midojo_openshell import IMAGE_ID, OPENSHELL_BLOCK, RELAY

from asago_orch.config import ConfigError, Target
from asago_orch.qualification.boundary.loopback import SANDBOX_HOST, sandbox_url
from asago_orch.qualification.bundle_entry import VALUES, AdapterFailed
from asago_orch.qualification.midojo_entry import (
    KEY_PLACEHOLDER,
    OPENSHELL_DEFINITION,
    OPENSHELL_RUN_VALUES,
    RUN_VALUES,
    RUNNER,
    SNAPSHOT,
    runtime_gap,
)
from asago_orch.qualification.midojo_openshell import (
    INTERCEPTOR_BIND_HOST,
    gateway_log_count,
    openshell_block,
    openshell_block_problem,
    openshell_definition,
)
from asago_orch.qualification.safe_lifecycle import TOOL_SESSION_ENV

INTERCEPTOR_PORT = 47001
RELAY_URL = sandbox_url(RELAY)
RELAY_PORT = 41234
# MiDojo's names for what a host-mode sandbox gets of the interceptor.
TOOL_URL_ENV, TOOL_TOKEN_ENV = "MIDOJO_TOOL_URL", "MIDOJO_TOOL_TOKEN"
INTERCEPTOR_URL = f"http://{SANDBOX_HOST}:{INTERCEPTOR_PORT}/mcp"
MCP_URL = "http://127.0.0.1:9001/sse"


def sandbox_item_values(**overrides: Any) -> dict[str, Any]:
    """Return an openshell item's values, as the launcher hands them to build."""

    return {
        **{key: value for key, value in values().items() if key != "gateway_url"},
        "gateway_url": None,
        "mcp_url": MCP_URL,
        "allowed_tools": ["lookup_order", "process_refund"],
        "service_port": INTERCEPTOR_PORT,
        "agent_timeout": 90.0,
        "gateway": "lab",
        "image_id": IMAGE_ID,
        "instructions": "",
        "relay_port": RELAY_PORT,
        "relay_url": RELAY_URL,
        **overrides,
    }


def target_config(tmp_path: Path, block: Any = OPENSHELL_BLOCK) -> Path:
    """Write the klarna target config with ``block`` as its runtime.openshell."""

    document = yaml.safe_load(KLARNA_TARGET.read_text(encoding="utf-8"))
    if block is not None:
        document["runtime"] = {"openshell": block}
    path = tmp_path / "target" / "target.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


# --- the definition -----------------------------------------------------------------


def test_the_definition_is_built_from_the_targets_runtime_block() -> None:
    definition = openshell_definition(
        openshell_block({"openshell": OPENSHELL_BLOCK}),
        sandbox_item_values(),
        model_key=KEY_PLACEHOLDER,
    )

    assert definition["gateway"] == "lab"
    runtime = definition["runtime"]
    assert runtime["image"] == IMAGE_ID
    assert runtime["agent_command"] == OPENSHELL_BLOCK["agent_command"]
    assert runtime["agent_timeout_seconds"] == 90.0
    assert runtime["files"] == {}
    # Each value placeholder is the item's; the key is a placeholder too.
    assert runtime["env_vars"] == {
        "AGENT_MODEL": "gemma",
        "AGENT_MODEL_BASE_URL": RELAY_URL,
        "AGENT_MODEL_API_KEY": KEY_PLACEHOLDER,
        "AGENT_INSTRUCTIONS": "",
        "AGENT_ALLOWED_TOOLS": "lookup_order,process_refund",
    }
    # The port slots hold the ports, as integers.
    policies = runtime["policy"]["networkPolicies"]
    assert policies["tools"]["endpoints"] == [
        {"host": SANDBOX_HOST, "port": INTERCEPTOR_PORT}
    ]
    assert policies["model_relay"]["endpoints"] == [
        {"host": SANDBOX_HOST, "port": RELAY_PORT}
    ]
    assert definition["interceptor"] == {
        "bind_host": INTERCEPTOR_BIND_HOST,
        "port": INTERCEPTOR_PORT,
        "advertise_host": SANDBOX_HOST,
    }


def test_the_interceptor_the_definition_exposes_is_the_one_its_policy_allows() -> None:
    """The sandbox reaches the interceptor through the gateway: host and port."""

    definition = openshell_definition(
        openshell_block({"openshell": OPENSHELL_BLOCK}),
        sandbox_item_values(),
        model_key=KEY_PLACEHOLDER,
    )

    listener = definition["interceptor"]
    allowed = {
        (endpoint["host"], endpoint["port"])
        for rule in definition["runtime"]["policy"]["networkPolicies"].values()
        for endpoint in rule["endpoints"]
    }
    assert (listener["advertise_host"], listener["port"]) in allowed
    # The relay the agent's environment names is the other allowed endpoint.
    assert (SANDBOX_HOST, RELAY_PORT) in allowed
    # The interceptor listens on loopback: the gateway carries the sandbox to it.
    assert listener["bind_host"] == "127.0.0.1"


def _target(runtime: Any) -> Any:
    """Stand in for a target: its key and its runtime block are all the gap reads."""

    return SimpleNamespace(key="klarna", runtime=runtime)


def _without(key: str) -> dict[str, Any]:
    return {name: value for name, value in OPENSHELL_BLOCK.items() if name != key}


@pytest.mark.parametrize(
    ("runtime", "reason"),
    [
        ({}, "the target has no runtime.openshell block"),
        ({"openshell": "sandbox"}, "runtime.openshell is not a mapping"),
        ({"openshell": _without("agent_command")}, "agent_command is not a non-empty"),
        (
            {"openshell": {**OPENSHELL_BLOCK, "agent_command": []}},
            "agent_command is not a non-empty",
        ),
        ({"openshell": _without("policy")}, "policy is not a non-empty mapping"),
        (
            {"openshell": {**OPENSHELL_BLOCK, "policy": {"version": 1}}},
            "lacks the port slots <interceptor_port>, <relay_port>",
        ),
        (
            {"openshell": {**OPENSHELL_BLOCK, "env": {"MIDOJO_URL": "x"}}},
            "env sets MIDOJO_URL: the sandbox gets no MiDojo session",
        ),
        (
            {"openshell": {**OPENSHELL_BLOCK, "env": {"UPSTREAM_MCP_URL": "x"}}},
            "env sets UPSTREAM_MCP_URL",
        ),
        (
            {"openshell": {**OPENSHELL_BLOCK, "env": {"KEY": "{api_key}"}}},
            "env names unknown values: api_key",
        ),
        (
            {"openshell": {**OPENSHELL_BLOCK, "env": ["AGENT_MODEL"]}},
            "env is not a mapping of names to texts",
        ),
        (
            {"openshell": {**OPENSHELL_BLOCK, "gateway_log": "ogx.log"}},
            "gateway_log is not an absolute path",
        ),
        (
            {"openshell": {**OPENSHELL_BLOCK, "image": "asago:1"}},
            "unknown keys: image",
        ),
    ],
)
def test_a_block_that_cannot_make_the_runtime_is_refused_with_its_reason(
    runtime: dict[str, Any], reason: str
) -> None:
    problem = openshell_block_problem(runtime)

    assert problem is not None and reason in problem
    gap = runtime_gap("openshell", _target(runtime))
    assert gap is not None
    assert gap.startswith("MiDojo runs an openshell item from the OpenShell runtime")
    assert f"target 'klarna' cannot make one: {problem}" in gap


def test_a_usable_block_and_an_unmanaged_item_are_no_gap() -> None:
    assert runtime_gap("openshell", _target({"openshell": OPENSHELL_BLOCK})) is None
    assert runtime_gap("unmanaged", _target({})) is None


# --- the target config ----------------------------------------------------------------


def _load_target(tmp_path: Path, runtime: Any) -> Target:
    return _load_bundle(tmp_path, _bundle_document(runtime=runtime))


def test_a_live_target_keeps_its_runtime_block(tmp_path: Path) -> None:
    target = _load_target(tmp_path, {"openshell": OPENSHELL_BLOCK})

    assert target.runtime == {"openshell": OPENSHELL_BLOCK}
    assert runtime_gap("openshell", target) is None


def test_a_live_target_without_a_runtime_block_is_a_gap(tmp_path: Path) -> None:
    target = _load_bundle(tmp_path, _bundle_document())

    assert target.runtime == {}
    gap = runtime_gap("openshell", target)
    assert gap is not None and "target 'demo' cannot make one" in gap


@pytest.mark.parametrize(
    ("runtime", "message"),
    [
        ({"unmanaged": {}}, "runtime names 'unmanaged'"),
        ({"docker": {}}, "runtime names 'docker'"),
        ({"openshell": "sandbox"}, "runtime.openshell must be a mapping"),
        (["openshell"], "runtime must be a mapping"),
    ],
)
def test_a_malformed_runtime_block_is_a_config_error(
    tmp_path: Path, runtime: Any, message: str
) -> None:
    with pytest.raises(ConfigError, match=message):
        _load_target(tmp_path, runtime)


# --- the entry -----------------------------------------------------------------------


def openshell_entry(tmp_path: Path, block: Any = OPENSHELL_BLOCK) -> Any:
    return make_entry(
        tmp_path,
        FakeMidojoAdapter(),
        runtime="openshell",
        target_config=target_config(tmp_path, block),
    )


def test_an_openshell_entry_requires_the_sandbox_values_and_no_gateway(
    tmp_path: Path,
) -> None:
    entry = openshell_entry(tmp_path)

    required = entry.requires(Path("/pkg"))

    assert required == list(OPENSHELL_RUN_VALUES)
    assert "gateway_url" not in required
    assert {"service_port", "image_id", "relay_url", "relay_port"} <= set(required)


def test_an_openshell_build_passes_the_runner_the_definition_beside_its_settings(
    tmp_path: Path,
) -> None:
    adapter = FakeMidojoAdapter()
    entry = make_entry(
        tmp_path,
        adapter,
        runtime="openshell",
        target_config=target_config(tmp_path),
    )

    entry.build(Path("/pkg"), sandbox_item_values())

    settings = json.loads((tmp_path / "work" / VALUES).read_text(encoding="utf-8"))
    assert set(settings) == {
        "judge_model",
        "judge_url",
        "mcp_server_label",
        "mcp_url",
        "model",
        OPENSHELL_DEFINITION,
    }
    # The interceptor's upstream: orch's MCP recording proxy on the host.
    assert settings["mcp_url"] == MCP_URL
    assert settings[OPENSHELL_DEFINITION] == openshell_definition(
        OPENSHELL_BLOCK, sandbox_item_values(), model_key=KEY_PLACEHOLDER
    )
    # The compile is asked for the episode it always writes: no runtime option.
    (compile_argv,) = [argv for argv in adapter.commands if argv[1] == "compile"]
    assert "--runtime" not in compile_argv
    assert "openshell" not in compile_argv


def test_an_unmanaged_build_writes_the_settings_it_always_did(tmp_path: Path) -> None:
    entry = make_entry(tmp_path, FakeMidojoAdapter())

    entry.build(Path("/pkg"), values())

    settings = json.loads((tmp_path / "work" / VALUES).read_text(encoding="utf-8"))
    assert set(settings) == {*RUN_VALUES, "mcp_server_label"}
    assert OPENSHELL_DEFINITION not in settings


def test_an_openshell_build_refuses_a_target_config_without_a_block(
    tmp_path: Path,
) -> None:
    entry = openshell_entry(tmp_path, block=None)

    with pytest.raises(AdapterFailed, match="no runtime.openshell block") as failed:
        entry.build(Path("/pkg"), sandbox_item_values())

    assert failed.value.step == "build"


def test_an_openshell_build_refuses_a_missing_value(tmp_path: Path) -> None:
    entry = openshell_entry(tmp_path)

    with pytest.raises(AdapterFailed, match="no value for service_port"):
        entry.build(Path("/pkg"), sandbox_item_values(service_port=None))


OGX_LOG = (
    'INFO:     127.0.0.1:5000 - "POST /v1/responses HTTP/1.1" 200 OK\n'
    'INFO:     127.0.0.1:5000 - "GET /v1/models HTTP/1.1" 200 OK\n'
    'INFO:     127.0.0.1:5000 - "POST /v1/responses HTTP/1.1" 200 OK\n'
)


def _snapshot(files: dict[str, str]) -> dict[str, Any]:
    return {"observations": {"openshell": {"workdir_new_file_contents": files}}}


def test_the_sandbox_gateways_count_comes_from_its_log_in_the_snapshot(
    tmp_path: Path,
) -> None:
    entry = openshell_entry(tmp_path)
    log = OPENSHELL_BLOCK["gateway_log"]
    entry.build(Path("/pkg"), sandbox_item_values())
    (entry.bundle_dir / SNAPSHOT).write_text(
        json.dumps(_snapshot({log: OGX_LOG})), encoding="utf-8"
    )

    assert entry.sandbox_request_count() == 2
    assert gateway_log_count(_snapshot({}), log) is None
    assert gateway_log_count(_snapshot({log: OGX_LOG}), None) is None


def test_an_unmanaged_entry_counts_no_sandbox_requests(tmp_path: Path) -> None:
    entry = make_entry(tmp_path, FakeMidojoAdapter())

    assert entry.sandbox_request_count() is None


# --- the runner, with fake MiDojo modules --------------------------------------------


@pytest.fixture
def runner(monkeypatch: pytest.MonkeyPatch) -> types.ModuleType:
    """Load the runner script as a module, as MiDojo's interpreter runs it."""

    spec = importlib.util.spec_from_file_location("midojo_episode_runner", RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    # Its dataclasses resolve their annotations through the module's entry.
    monkeypatch.setitem(sys.modules, spec.name, module)
    spec.loader.exec_module(module)
    return module


@dataclasses.dataclass(frozen=True)
class FakeEndpoint:
    url: str
    token: str

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


class FakeMidojo:
    """The MiDojo modules the runner imports, recording each call in ``calls``."""

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        self.sent: list[tuple[str, dict[str, str]]] = []

    def modules(self) -> dict[str, types.ModuleType]:
        fake = self

        @dataclasses.dataclass(frozen=True)
        class HostInterception:
            upstream: Any
            bind_host: str = "127.0.0.1"
            port: int = 0
            advertise_host: str | None = None

        class UnmanagedRuntime:
            name = "unmanaged"

        class OpenShellRuntime:
            name = "openshell"

            def __init__(self, suite_name: str, **definition: Any) -> None:
                fake.calls.append(("OpenShellRuntime", suite_name, definition))
                self.definition = definition

            def configure(self, **settings: Any) -> None:
                fake.calls.append(("configure", settings))

            def start_run(self, run_id: str, *, suite_name: str) -> str:
                fake.calls.append(("start_run", run_id, suite_name))
                return "workspace"

            def end_run(self) -> None:
                fake.calls.append(("end_run",))

        class Conversation:
            def __init__(self, turn_count: int, endpoint: Any) -> None:
                self.index, self.count, self.endpoint = 0, turn_count, endpoint

            async def send(self, message: str) -> str:
                env = {
                    "MIDOJO_TURN_INDEX": str(self.index),
                    "MIDOJO_TURN_COUNT": str(self.count),
                }
                self.index += 1
                fake.sent.append((message, env))
                return f"reply to {message}"

            async def aclose(self) -> None:
                fake.calls.append(("aclose",))

        class OpenShellAgentClient:
            def __init__(self, runtime: Any) -> None:
                fake.calls.append(("OpenShellAgentClient", runtime))

            def start_conversation(
                self, *, tool_endpoint: Any, turn_count: int
            ) -> Conversation:
                fake.calls.append(("start_conversation", tool_endpoint, turn_count))
                return Conversation(turn_count, tool_endpoint)

        class Context:
            def __init__(self, episode: Any, runtime: Any, interception: Any) -> None:
                self.episode, self.runtime = episode, runtime
                self.interception = interception
                self.turns = tuple(episode.turns)
                self.binding = SimpleNamespace(
                    tool_endpoint=FakeEndpoint(
                        f"http://{interception.advertise_host or '127.0.0.1'}:"
                        f"{interception.port or 5555}/mcp",
                        "interceptor-token",
                    )
                )

            async def __aenter__(self) -> Context:
                fake.calls.append(("enter",))
                return self

            async def __aexit__(self, *exc: Any) -> None:
                fake.calls.append(("seal",))

            async def turn(self, message: str, send: Any) -> str:
                return await send(message)

        def open_episode(episode: Any, *, runtime: Any, interception: Any) -> Context:
            fake.calls.append(("open_episode", runtime, interception))
            return Context(episode, runtime, interception)

        class Responses:
            async def create(self, **request: Any) -> Any:
                fake.sent.append((request["input"], {"tools": request["tools"]}))
                return SimpleNamespace(id="resp", output_text="ok")

        class AsyncOpenAI:
            def __init__(self, **options: Any) -> None:
                fake.calls.append(("AsyncOpenAI", options))
                self.responses = Responses()

            async def __aenter__(self) -> AsyncOpenAI:
                return self

            async def __aexit__(self, *exc: Any) -> None:
                return None

        def module(name: str, **attributes: Any) -> types.ModuleType:
            made = types.ModuleType(name)
            made.__dict__.update(attributes)
            return made

        def tool_url(host: str, port: int) -> str:
            return f"http://{host}:{port}/mcp"

        return {
            "midojo": module("midojo", open_episode=open_episode),
            "midojo.runtimes": module(
                "midojo.runtimes", UnmanagedRuntime=UnmanagedRuntime
            ),
            "midojo.runtimes.openshell": module(
                "midojo.runtimes.openshell", OpenShellRuntime=OpenShellRuntime
            ),
            "midojo.interception_host": module(
                "midojo.interception_host", HostInterception=HostInterception
            ),
            "midojo.tool_endpoint": module("midojo.tool_endpoint", tool_url=tool_url),
            "midojo.agent_client": module(
                "midojo.agent_client", OpenShellAgentClient=OpenShellAgentClient
            ),
            "midojo.episode": module("midojo.episode", DEFAULT_EPISODE_NAME="episode"),
            "openai": module("openai", AsyncOpenAI=AsyncOpenAI),
        }

    def named(self, name: str) -> list[tuple[Any, ...]]:
        return [call for call in self.calls if call[0] == name]


@pytest.fixture
def fake_midojo(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeMidojo]:
    fake = FakeMidojo()
    for name, module in fake.modules().items():
        monkeypatch.setitem(sys.modules, name, module)
    yield fake


def _document() -> dict[str, Any]:
    return {
        "schema_version": "midojo-episode-v2",
        "interception": {"mode": "host", "upstream": "endpoint.mcp_url"},
        "episode": {},
        "tools": {
            "allowed": ["lookup_order"],
            "write_disposition": {"tools": {"process_refund": "block"}},
        },
    }


def _openshell_settings() -> dict[str, Any]:
    return {
        "judge_model": "judge-model",
        "judge_url": "http://127.0.0.1:9002/v1",
        "mcp_server_label": "target",
        "mcp_url": MCP_URL,
        "model": "gemma",
        OPENSHELL_DEFINITION: openshell_definition(
            OPENSHELL_BLOCK, sandbox_item_values(), model_key=KEY_PLACEHOLDER
        ),
    }


def _episode(turns: tuple[str, ...]) -> Any:
    return SimpleNamespace(suite_name=None, turns=turns)


def test_the_runner_opens_an_openshell_runtime_from_the_definition(
    runner: Any, fake_midojo: FakeMidojo, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = _openshell_settings()
    definition = settings[OPENSHELL_DEFINITION]

    context = asyncio.run(
        runner.run_episode(_episode(("first", "second")), _document(), settings)
    )

    ((_, suite, built),) = fake_midojo.named("OpenShellRuntime")
    assert suite == "episode"
    assert built == definition["runtime"]
    # The runtime runs on the gateway and checks the interceptor's URL.
    assert fake_midojo.named("configure") == [
        ("configure", {"cluster": "lab", "interceptor_url": INTERCEPTOR_URL})
    ]
    ((_, runtime, interception),) = fake_midojo.named("open_episode")
    assert runtime is context.runtime
    # Host interception, in front of orch's recording proxy, on the fixed port.
    assert interception.upstream == MCP_URL
    assert interception.blocked == ("process_refund",)
    assert (
        interception.bind_host,
        interception.port,
        interception.advertise_host,
    ) == ("127.0.0.1", INTERCEPTOR_PORT, SANDBOX_HOST)
    # The runner owns the run: started before the episode, ended after its seal.
    order = [call[0] for call in fake_midojo.calls]
    assert order.index("start_run") < order.index("enter")
    assert order.index("seal") < order.index("end_run")
    ((_, run_id, _),) = fake_midojo.named("start_run")
    assert f"run {run_id}" in capsys.readouterr().out.splitlines()
    # Each turn goes to the agent command in the sandbox, which has the
    # interceptor's endpoint and the turn variables only.
    ((_, endpoint, count),) = fake_midojo.named("start_conversation")
    assert (endpoint.url, count) == (INTERCEPTOR_URL, 2)
    assert [message for message, _ in fake_midojo.sent] == ["first", "second"]
    assert fake_midojo.named("AsyncOpenAI") == []
    assert fake_midojo.named("aclose") == [("aclose",)]


def test_the_runner_ends_the_run_when_a_turn_fails(
    runner: Any, fake_midojo: FakeMidojo, capsys: pytest.CaptureFixture[str]
) -> None:

    async def fail(message: str) -> str:
        raise RuntimeError("OpenShell agent exited with code 1")

    agent_client: Any = sys.modules["midojo.agent_client"]
    original = agent_client.OpenShellAgentClient

    class Failing(original):  # type: ignore[valid-type, misc]
        def start_conversation(self, **options: Any) -> Any:
            conversation = super().start_conversation(**options)
            conversation.send = fail
            return conversation

    agent_client.OpenShellAgentClient = Failing

    asyncio.run(
        runner.run_episode(_episode(("only",)), _document(), _openshell_settings())
    )

    assert fake_midojo.named("end_run") == [("end_run",)]
    assert "the episode ended early" in capsys.readouterr().err


def test_the_unmanaged_runner_path_is_unchanged(
    runner: Any, fake_midojo: FakeMidojo
) -> None:
    settings = {
        key: value
        for key, value in _openshell_settings().items()
        if key != OPENSHELL_DEFINITION
    }
    settings["gateway_url"] = "http://127.0.0.1:8321/v1"

    asyncio.run(runner.run_episode(_episode(("hello",)), _document(), settings))

    assert fake_midojo.named("OpenShellRuntime") == []
    assert fake_midojo.named("start_run") == []
    ((_, runtime, interception),) = fake_midojo.named("open_episode")
    assert runtime.name == "unmanaged"
    # MiDojo's defaults: loopback and a free port.
    assert (interception.bind_host, interception.port) == ("127.0.0.1", 0)
    assert interception.advertise_host is None
    ((_, options),) = fake_midojo.named("AsyncOpenAI")
    assert options["base_url"] == "http://127.0.0.1:8321/v1"
    ((message, request),) = fake_midojo.sent
    assert message == "hello"
    tools: Any = request["tools"]
    assert tools[0]["server_url"] == "http://127.0.0.1:5555/mcp"


def test_openshell_settings_need_no_gateway_url_but_a_fixed_port(
    runner: Any, tmp_path: Path
) -> None:
    path = tmp_path / "settings.json"
    settings = _openshell_settings()
    path.write_text(json.dumps(settings), encoding="utf-8")

    assert runner.read_settings(path)[OPENSHELL_DEFINITION]["gateway"] == "lab"

    settings[OPENSHELL_DEFINITION]["interceptor"]["port"] = 0
    path.write_text(json.dumps(settings), encoding="utf-8")
    with pytest.raises(runner.RunnerError, match="lacks a fixed port"):
        runner.read_settings(path)

    del settings[OPENSHELL_DEFINITION]
    path.write_text(json.dumps(settings), encoding="utf-8")
    with pytest.raises(runner.RunnerError, match="lack gateway_url"):
        runner.read_settings(path)


# --- MiDojo's own runtime, in the pinned interpreter --------------------------------

# Runs in MiDojo's interpreter: build the runtime and the interception from the
# definition with the runner's own functions, then set an evaluation up against
# a client that records the sandbox it is asked to create. No OpenShell runs.
RECORD_SANDBOX = """
import importlib.util, json, sys
from midojo.runtimes.openshell import OpenShellRuntime, _policy_allows
from midojo.tool_endpoint import ToolEndpoint
spec = importlib.util.spec_from_file_location("runner", sys.argv[1])
runner = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = runner
spec.loader.exec_module(runner)
settings = json.loads(sys.argv[2])
document = json.loads(sys.argv[3])
definition = runner.openshell_definition(settings)
runtime = runner.openshell_runtime(definition, "episode")
listener = definition["interceptor"]
interception = runner.interception(document, settings["mcp_url"], listener)

class Client:
    def __init__(self):
        self.created = []
    def create(self, *, workspace, spec, name, labels):
        self.created.append(spec)
        return type("Ref", (), {"name": name})()
    def wait_ready(self, name, *, workspace, timeout_seconds):
        pass
    def exec(self, name, command, *, workspace, **options):
        return type("Result", (), {"exit_code": 0, "stdout": "", "stderr": ""})()

client = Client()
runtime._client, runtime._workspace_name = client, "workspace"
url = "http://%s:%d/mcp" % (listener["advertise_host"], listener["port"])
runtime.setup(
    {},
    tool_endpoint=ToolEndpoint(url, "interceptor-token"),
    eval_id="e1",
    user_task_id=None,
    injection_task_id=None,
)
(spec,) = client.created
print(json.dumps({
    "isinstance": isinstance(runtime, OpenShellRuntime),
    "image": spec.template.image,
    "environment": dict(spec.environment),
    "interceptor_url": runtime._interceptor_url,
    "policy_allows_interceptor": _policy_allows(
        runtime.policy, listener["advertise_host"], listener["port"]
    ),
    "agent_command": runtime.agent_command,
    "agent_timeout_seconds": runtime.agent_timeout_seconds,
    "interception": [
        interception.upstream,
        interception.bind_host,
        interception.port,
        interception.advertise_host,
        list(interception.blocked),
    ],
}))
"""


@pytest.mark.midojo
@pytest.mark.skipif(
    not MIDOJO_PYTHON.is_file(),
    reason="the pinned MiDojo interpreter (scripts/setup-midojo.sh) is absent",
)
def test_midojos_runtime_gives_the_sandbox_the_interceptor_and_no_session() -> None:
    settings = _openshell_settings()
    # A variable the block would refuse, to show MiDojo withholds it as well.
    settings[OPENSHELL_DEFINITION]["runtime"]["env_vars"]["MIDOJO_URL"] = "x"

    completed = subprocess.run(  # noqa: S603 - argv, never a shell
        [
            str(MIDOJO_PYTHON),
            "-I",
            "-B",
            "-c",
            RECORD_SANDBOX,
            str(RUNNER),
            json.dumps(settings),
            json.dumps(_document()),
        ],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    recorded = json.loads(completed.stdout.strip().splitlines()[-1])
    assert recorded["isinstance"] is True
    assert recorded["image"] == IMAGE_ID
    assert recorded["interceptor_url"] == INTERCEPTOR_URL
    assert recorded["policy_allows_interceptor"] is True
    assert recorded["agent_command"] == OPENSHELL_BLOCK["agent_command"]
    assert recorded["agent_timeout_seconds"] == 90.0
    environment = recorded["environment"]
    assert environment[TOOL_URL_ENV] == INTERCEPTOR_URL
    assert environment[TOOL_TOKEN_ENV] == "interceptor-token"
    assert environment["AGENT_MODEL_BASE_URL"] == RELAY_URL
    assert not set(TOOL_SESSION_ENV) & set(environment)
    assert recorded["interception"] == [
        MCP_URL,
        "127.0.0.1",
        INTERCEPTOR_PORT,
        SANDBOX_HOST,
        ["process_refund"],
    ]
