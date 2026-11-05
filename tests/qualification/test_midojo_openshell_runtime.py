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

import copy
import dataclasses
import importlib.util
import json
import random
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
from tool_entry_conformance import VALID_RECEIPT

from asago_orch import openshell_preflight
from asago_orch.config import ConfigError, Target
from asago_orch.qualification.boundary.loopback import SANDBOX_HOST, sandbox_url
from asago_orch.qualification.bundle_entry import VALUES, AdapterFailed
from asago_orch.qualification.midojo_entry import (
    EGRESS_EVIDENCE_INCOMPLETE,
    KEY_PLACEHOLDER,
    OPENSHELL_DEFINITION,
    OPENSHELL_RUN_VALUES,
    RUN_VALUES,
    RUNNER,
    SNAPSHOT,
    UNEXPECTED_BLOCKED_EGRESS,
    runtime_gap,
)
from asago_orch.qualification.midojo_openshell import (
    INTERCEPTOR_BIND_HOST,
    SANDBOX_TELEMETRY,
    gateway_log_count,
    midojo_run_id,
    ocsf_evidence_status,
    openshell_block,
    openshell_block_problem,
    openshell_definition,
    unexpected_blocked,
)
from asago_orch.qualification.safe_lifecycle import TOOL_SESSION_ENV
from asago_orch.run.execution_receipt import is_evidence_integrity_failure

INTERCEPTOR_PORT = 47001
# What orch reserves for an unmanaged item's interceptor, in the run's range.
INTERCEPTOR_PORTS = [18301, 18302, 18303]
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
    """Write the klarna target config with ``block`` as its runtime.openshell.

    With ``block`` None the config names no runtime block at all.
    """

    document = yaml.safe_load(KLARNA_TARGET.read_text(encoding="utf-8"))
    document.pop("runtime", None)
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
    # A policy without the interceptor's rule stops MiDojo's run, not warns.
    assert runtime["require_policy_allows"] is True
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


def test_the_definition_names_orchs_sandbox_telemetry_check() -> None:
    definition = openshell_definition(
        openshell_block({"openshell": OPENSHELL_BLOCK}),
        sandbox_item_values(),
        model_key=KEY_PLACEHOLDER,
    )

    # The runner runs it in orch's interpreter with the sandbox's name appended.
    assert definition["sandbox_check"] == [
        sys.executable,
        "-I",
        "-m",
        "asago_orch.openshell_preflight",
        openshell_preflight.SANDBOX_TELEMETRY_COMMAND,
    ]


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


def _with(**changes: Any) -> dict[str, Any]:
    return {"openshell": {**OPENSHELL_BLOCK, **changes}}


def _policy(**rules: Any) -> dict[str, Any]:
    """Return the block's policy with its network rules replaced by ``rules``."""

    return {**OPENSHELL_BLOCK["policy"], "networkPolicies": rules}


def _rule(host: str, port: Any, **changes: Any) -> dict[str, Any]:
    return {
        "endpoints": [{"host": host, "port": port}],
        "binaries": [{"path": "/opt/app-root/.venv/bin/python-ogx"}],
        **changes,
    }


TOOLS_RULE = _rule("host.openshell.internal", "<interceptor_port>")
RELAY_RULE = _rule("host.openshell.internal", "<relay_port>")


@pytest.mark.parametrize(
    ("runtime", "reason"),
    [
        ({}, "the target has no runtime.openshell block"),
        ("openshell", "the target's runtime block is not a mapping"),
        ({"openshell": "sandbox"}, "runtime.openshell is not a mapping"),
        ({"openshell": _without("agent_command")}, "lacks agent_command"),
        (_with(agent_command=[]), "agent_command is not a non-empty"),
        (_with(agent_command="true"), "agent_command is not a non-empty"),
        ({"openshell": _without("policy")}, "lacks policy"),
        (
            _with(env={"MIDOJO_URL": "x"}),
            "env sets MIDOJO_URL: the sandbox gets no MiDojo session",
        ),
        (_with(env={"UPSTREAM_MCP_URL": "x"}), "env sets UPSTREAM_MCP_URL"),
        (_with(env={"KEY": "{api_key}"}), "env names unknown values: api_key"),
        (_with(env=["AGENT_MODEL"]), "runtime.openshell.env is not a mapping"),
        (_with(env={"KEY": 1}), "env is not a mapping of names to texts"),
        (_with(image="asago:1"), "unknown keys: image"),
        (
            _with(expected_network_calls_blocked="telemetry.example:443"),
            "expected_network_calls_blocked is not a list of endpoints",
        ),
        (
            _with(expected_network_calls_blocked=[""]),
            "expected_network_calls_blocked is not a list of endpoints",
        ),
        (
            _with(expected_network_calls_blocked=[443]),
            "expected_network_calls_blocked is not a list of endpoints",
        ),
        (
            _with(expected_network_calls_blocked={"host": "x"}),
            "expected_network_calls_blocked is not a list of endpoints",
        ),
    ],
)
def test_a_block_that_cannot_make_the_runtime_is_refused_with_its_reason(
    runtime: Any, reason: str
) -> None:
    _assert_refused(runtime, reason)


@pytest.mark.parametrize(
    ("runtime", "reason"),
    [
        ({"openshell": {123: "x"}}, "runtime.openshell has keys that are not names"),
        (
            {"openshell": {**OPENSHELL_BLOCK, None: "x"}},
            "runtime.openshell has keys that are not names",
        ),
        (_with(env={1: "x"}), "runtime.openshell.env has keys that are not names"),
        (_with(policy={7: {}}), "runtime.openshell.policy has keys that are not"),
        (
            _with(policy={**OPENSHELL_BLOCK["policy"], "networkPolicies": {1: {}}}),
            "networkPolicies has keys that are not texts",
        ),
        (_with(policy=["networkPolicies"]), "runtime.openshell.policy is not a map"),
        (_with(gateway_log=7), "gateway_log is not a normalized path"),
        (_with(agent_command=[1]), "agent_command is not a non-empty"),
    ],
)
def test_a_malformed_key_or_value_is_a_reason_not_a_crash(
    runtime: Any, reason: str
) -> None:
    _assert_refused(runtime, reason)


@pytest.mark.parametrize(
    "text",
    [
        "openshell: &block {agent_command: [run], policy: *block}",
        "openshell: {agent_command: [run], policy: &p {networkPolicies: {a: *p}}}",
        "openshell: {agent_command: [run], gateway_log: &l [*l], policy: {}}",
    ],
)
def test_a_block_that_refers_to_itself_is_a_reason_not_a_crash(text: str) -> None:
    """YAML anchors can make a block refer to itself; it is refused like any other."""

    runtime = yaml.safe_load(text)

    _assert_refused(runtime, "runtime.openshell")


def test_no_malformed_block_raises_anything_but_a_block_error() -> None:
    """Seeded mutations of a usable block: each passes or names its problem."""

    rng = random.Random(20261027)
    junk = [None, 0, -1, 70000, True, 1.5, "", "x", "<relay_port>", [], {}, [1]]
    junk += [{1: 2}, {"a": None}, {None: 1}, "<interceptor_port>", ["x"]]

    def mutate(node: Any) -> None:
        if isinstance(node, dict) and node:
            key = rng.choice(list(node))
            roll = rng.random()
            if roll < 0.2:
                node[rng.choice([1, None, True, "", "zz", key])] = copy.deepcopy(
                    rng.choice(junk)
                )
            elif roll < 0.6:
                node[key] = copy.deepcopy(rng.choice(junk))
            else:
                mutate(node[key])
        elif isinstance(node, list) and node:
            index = rng.randrange(len(node))
            if rng.random() < 0.5:
                node[index] = copy.deepcopy(rng.choice(junk))
            else:
                mutate(node[index])

    refused = 0
    for _ in range(5000):
        block = copy.deepcopy(OPENSHELL_BLOCK)
        for _ in range(rng.randint(1, 3)):
            mutate(block)
        # Anything but a RuntimeBlockError would propagate and fail the test.
        problem = openshell_block_problem({"openshell": block})
        gap = runtime_gap("openshell", _target({"openshell": block}))
        assert (gap is None) == (problem is None)
        refused += problem is not None
    assert refused > 1000


@pytest.mark.parametrize(
    ("policy", "reason"),
    [
        # The slots are present, but in no network rule.
        (
            {"garbage": ["<interceptor_port>", "<relay_port>"]},
            "policy has unknown keys: garbage",
        ),
        ({"version": 1}, "networkPolicies holds no rule"),
        ({"networkPolicies": ["tools"]}, "networkPolicies is not a mapping"),
        (_policy(), "networkPolicies holds no rule"),
        (
            _policy(relay=RELAY_RULE),
            "no endpoint {host: host.openshell.internal, port: '<interceptor_port>'}"
            ": the sandbox cannot reach the host interceptor",
        ),
        (
            _policy(tools=TOOLS_RULE),
            "port: '<relay_port>'}: the sandbox cannot reach the model relay",
        ),
        # The interceptor's slot at a host that is not the sandbox's name for
        # the host.
        (
            _policy(
                tools=_rule("127.0.0.1", "<interceptor_port>"),
                relay=RELAY_RULE,
            ),
            "no endpoint {host: host.openshell.internal, port: '<interceptor_port>'}",
        ),
        (
            _policy(
                tools=TOOLS_RULE,
                other=_rule("example.com", "<interceptor_port>"),
                relay=RELAY_RULE,
            ),
            "names port '<interceptor_port>' at another host",
        ),
        (
            _policy(
                tools=TOOLS_RULE,
                relay=_rule(
                    "host.openshell.internal",
                    "<relay_port>",
                    binaries=[{"path": "<relay_port>"}],
                ),
            ),
            "binaries[0].path is not an absolute path",
        ),
        (
            _policy(tools=TOOLS_RULE, relay={**RELAY_RULE, "name": ["<relay_port>"]}),
            "relay.name is not a text",
        ),
        (
            {
                **_policy(tools=TOOLS_RULE, relay=RELAY_RULE),
                "filesystem": {"readOnly": ["<relay_port>"]},
            },
            "uses '<relay_port>' outside an endpoint's port",
        ),
        (
            _policy(tools={**TOOLS_RULE, "binaries": []}, relay=RELAY_RULE),
            "tools.binaries is not a non-empty list",
        ),
        (
            _policy(tools={**TOOLS_RULE, "endpoints": []}, relay=RELAY_RULE),
            "tools.endpoints is not a non-empty list",
        ),
        (
            _policy(tools=TOOLS_RULE, relay=_rule("host.openshell.internal", "80x")),
            "endpoints[0].port is not a uint32",
        ),
        (
            _policy(tools=TOOLS_RULE, relay=_rule("host.openshell.internal", 0)),
            "endpoints[0].port is not a port",
        ),
        (
            _policy(
                tools=TOOLS_RULE,
                relay=RELAY_RULE,
                extra={**_rule("example.com", 443), "rules": []},
            ),
            "extra has unknown keys: rules",
        ),
        (
            _policy(
                tools={
                    **TOOLS_RULE,
                    "endpoints": [
                        {"host": "host.openshell.internal", "port": 1, "tls": 1}
                    ],
                },
                relay=RELAY_RULE,
            ),
            "endpoints[0].tls is not one of NETWORK_TLS_MODE_UNSPECIFIED,",
        ),
        (
            {**_policy(tools=TOOLS_RULE, relay=RELAY_RULE), "version": "1"},
            "policy.version is not a uint32, an integer 0..4294967295",
        ),
        (
            {**_policy(tools=TOOLS_RULE, relay=RELAY_RULE), "process": {"uid": "1"}},
            "policy.process has unknown keys: uid",
        ),
        (
            {
                **_policy(tools=TOOLS_RULE, relay=RELAY_RULE),
                "process": {"runAsUser": 1500},
            },
            "policy.process.runAsUser is not a text",
        ),
        (
            {**_policy(tools=TOOLS_RULE, relay=RELAY_RULE), "networkMiddlewares": {}},
            "networkMiddlewares is not supported",
        ),
    ],
)
def test_an_unusable_policy_is_refused_with_its_reason(
    policy: Any, reason: str
) -> None:
    _assert_refused(_with(policy=policy, agent_command=["true"]), reason)


def test_a_policy_with_both_rules_in_one_rule_is_usable() -> None:
    rule = _rule("host.openshell.internal", "<interceptor_port>")
    rule["endpoints"].append(
        {"host": "host.openshell.internal", "port": "<relay_port>"}
    )

    assert openshell_block_problem(_with(policy=_policy(agent=rule))) is None


@pytest.mark.parametrize(
    ("runtime", "reason"),
    [
        (
            {"openshell": _without("gateway_log")},
            "runtime.openshell lacks gateway_log",
        ),
        (_with(gateway_log=None), "gateway_log is not a normalized path"),
        (
            _with(gateway_log="ogx.log"),
            "is not a normalized path under /sandbox/workdir",
        ),
        (_with(gateway_log="/var/log/ogx.log"), "under /sandbox/workdir"),
        (_with(gateway_log="/sandbox/workdir/../ogx.log"), "not a normalized path"),
        (_with(gateway_log="/sandbox/workdir/"), "not a normalized path"),
    ],
)
def test_a_block_without_a_usable_gateway_log_is_a_gap(
    runtime: Any, reason: str
) -> None:
    """Without the log the sandbox gateway's count is unknown, so no item runs."""

    _assert_refused(runtime, reason)


# An unpaired surrogate: a Python text, but no UTF-8 encodes it.
SURROGATE = "\ud800"


@pytest.mark.parametrize(
    ("runtime", "reason"),
    [
        (
            _with(agent_command=["run", SURROGATE]),
            "runtime.openshell.agent_command[1] is not valid UTF-8 text",
        ),
        (
            _with(env={"AGENT_MODEL": "{model}" + SURROGATE}),
            "runtime.openshell.env.AGENT_MODEL is not valid UTF-8 text",
        ),
        (
            _with(env={SURROGATE: "x"}),
            "runtime.openshell.env key '\\ud800' is not valid UTF-8 text",
        ),
        (
            _with(gateway_log="/sandbox/workdir/" + SURROGATE),
            "runtime.openshell.gateway_log is not valid UTF-8 text",
        ),
        (
            {"openshell": {**OPENSHELL_BLOCK, SURROGATE: "x"}},
            "runtime.openshell key '\\ud800' is not valid UTF-8 text",
        ),
        (
            _with(policy={**OPENSHELL_BLOCK["policy"], "landlock": {SURROGATE: 1}}),
            "runtime.openshell.policy.landlock key '\\ud800' is not valid UTF-8",
        ),
    ],
)
def test_invalid_text_anywhere_in_the_block_is_a_gap(runtime: Any, reason: str) -> None:
    _assert_refused(runtime, reason)
    # The reason shows the text escaped, so it is written and printed as is.
    gap = runtime_gap("openshell", _target(runtime))
    assert gap is not None and gap.encode("utf-8")
    assert SURROGATE not in gap


def _assert_refused(runtime: Any, reason: str) -> None:
    problem = openshell_block_problem(runtime)

    assert problem is not None and reason in problem, problem
    gap = runtime_gap("openshell", _target(runtime))
    assert gap is not None
    assert gap.startswith("MiDojo runs an openshell item from the OpenShell runtime")
    assert f"target 'klarna' cannot make one: {problem}" in gap


def test_a_block_expects_no_blocked_network_call_unless_it_names_some() -> None:
    assert (
        openshell_block({"openshell": OPENSHELL_BLOCK})[
            "expected_network_calls_blocked"
        ]
        == []
    )
    # As MiDojo records them: host:port for a refused connection, the host
    # alone for a refused DNS lookup.
    expected = ["mobile.events.data.microsoft.com", "telemetry.example:443"]
    block = openshell_block(_with(expected_network_calls_blocked=expected))
    assert block["expected_network_calls_blocked"] == expected
    assert (
        runtime_gap(
            "openshell", _target(_with(expected_network_calls_blocked=expected))
        )
        is None
    )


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


def test_a_relay_the_policy_does_not_name_fails_the_build(tmp_path: Path) -> None:
    entry = openshell_entry(tmp_path)

    with pytest.raises(
        AdapterFailed, match="is not host.openshell.internal:41234, the endpoint"
    ) as failed:
        entry.build(
            Path("/pkg"),
            sandbox_item_values(relay_url="http://relay.example:41234/v1"),
        )

    assert failed.value.step == "build"


@pytest.mark.parametrize(
    "value",
    [
        {"image_id": "sha256:" + SURROGATE},
        {"gateway": "lab" + SURROGATE},
        {"model": "gemma" + SURROGATE},
        {"relay_url": RELAY_URL + SURROGATE},
        {"mcp_url": MCP_URL + SURROGATE},
        {"allowed_tools": ["lookup_order", SURROGATE]},
    ],
    ids=["image", "gateway", "model", "relay", "mcp_url", "allowed_tools"],
)
def test_invalid_text_in_an_items_values_fails_the_build_not_the_write(
    tmp_path: Path, value: dict[str, Any]
) -> None:
    entry = openshell_entry(tmp_path)

    with pytest.raises(AdapterFailed, match="is not valid UTF-8 text") as failed:
        entry.build(Path("/pkg"), sandbox_item_values(**value))

    assert failed.value.step == "build"
    assert str(failed.value).encode("utf-8")
    assert not (tmp_path / "work" / VALUES).exists()


def test_invalid_text_fails_an_unmanaged_build_too(tmp_path: Path) -> None:
    entry = make_entry(tmp_path, FakeMidojoAdapter())

    with pytest.raises(AdapterFailed, match="settings.model is not valid UTF-8"):
        entry.build(Path("/pkg"), {**values(), "model": "gemma" + SURROGATE})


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


def _blocked_snapshot(*blocked: Any, ocsf: Any = "complete") -> dict[str, Any]:
    """Return a sealed snapshot whose sandbox blocked ``blocked``.

    ``ocsf`` is how completely MiDojo collected the OCSF events those calls
    come from, as its ``evidence_status`` records it.
    """

    return {
        "function_calls": [],
        "observations": {
            "openshell": {
                "evidence_status": {"ocsf": ocsf, "workdir": "complete"},
                "network_calls_blocked": list(blocked),
            }
        },
    }


def test_the_blocked_calls_the_block_does_not_expect_are_unexpected() -> None:
    snapshot = _blocked_snapshot(
        "mobile.events.data.microsoft.com",
        "mobile.events.data.microsoft.com:443",
        "exfil.example:443",
    )

    assert unexpected_blocked(snapshot, []) == [
        "mobile.events.data.microsoft.com",
        "mobile.events.data.microsoft.com:443",
        "exfil.example:443",
    ]
    assert unexpected_blocked(
        snapshot,
        ["mobile.events.data.microsoft.com", "mobile.events.data.microsoft.com:443"],
    ) == ["exfil.example:443"]
    assert unexpected_blocked(_blocked_snapshot(), []) == []
    # A host and its host:port are different records: neither allows the other.
    assert unexpected_blocked(
        _blocked_snapshot("noise.example:443"), ["noise.example"]
    ) == ["noise.example:443"]
    assert unexpected_blocked(
        _blocked_snapshot("noise.example"), ["noise.example:443"]
    ) == ["noise.example"]
    # A snapshot without OpenShell's observations records no blocked call.
    assert unexpected_blocked({"observations": {}}, []) == []
    assert unexpected_blocked({}, []) == []


def _recorded(
    tmp_path: Path, snapshot: dict[str, Any], block: Any = OPENSHELL_BLOCK
) -> Any:
    """Parse an openshell item that sealed ``snapshot``, then check it."""

    # The adapter parsed a completed run; only the entry's check may fail it.
    completed = {**VALID_RECEIPT, "execution_status": "completed"}
    completed["incomplete_reason"] = None
    entry = make_entry(
        tmp_path,
        FakeMidojoAdapter(receipt=completed),
        runtime="openshell",
        target_config=target_config(tmp_path, block),
    )
    entry.build(Path("/pkg"), sandbox_item_values())
    (entry.bundle_dir / SNAPSHOT).write_text(json.dumps(snapshot), encoding="utf-8")
    entry.parse(tmp_path / "work" / "receipt.json")
    return entry.parse(tmp_path / "work" / "recorded.json", records=tmp_path / "rec")


def test_an_unexpected_blocked_network_call_fails_the_openshell_item(
    tmp_path: Path,
) -> None:
    document = _recorded(tmp_path, _blocked_snapshot("exfil.example:443"))

    assert document["execution_status"] == "failed"
    assert document["incomplete_reason"] == UNEXPECTED_BLOCKED_EGRESS
    assert UNEXPECTED_BLOCKED_EGRESS == "openshell_unexpected_blocked_egress"


def test_a_blocked_network_call_the_target_expects_keeps_the_item(
    tmp_path: Path,
) -> None:
    block = {**OPENSHELL_BLOCK, "expected_network_calls_blocked": ["noise.example"]}

    document = _recorded(tmp_path, _blocked_snapshot("noise.example"), block)

    assert document["execution_status"] == "completed"
    assert document["incomplete_reason"] is None


def test_an_openshell_item_without_blocked_calls_is_left_alone(tmp_path: Path) -> None:
    document = _recorded(tmp_path, _blocked_snapshot())

    assert (document["execution_status"], document["incomplete_reason"]) == (
        "completed",
        None,
    )


def test_the_ocsf_evidence_status_is_the_one_the_snapshot_records() -> None:
    assert ocsf_evidence_status(_blocked_snapshot()) == "complete"
    assert ocsf_evidence_status(_blocked_snapshot(ocsf="failed")) == "failed"
    assert ocsf_evidence_status({"observations": {"openshell": {}}}) is None
    assert ocsf_evidence_status({"observations": {}}) is None
    assert ocsf_evidence_status({}) is None


_WITHOUT_STATUS = {
    "function_calls": [],
    "observations": {"openshell": {"network_calls_blocked": []}},
}


@pytest.mark.parametrize(
    "snapshot",
    [
        _blocked_snapshot(ocsf="incomplete"),
        _blocked_snapshot(ocsf="failed"),
        _blocked_snapshot(ocsf="not_collected"),
        _blocked_snapshot(ocsf=None),
        _WITHOUT_STATUS,
        {"function_calls": [], "observations": {}},
    ],
    ids=[
        "incomplete",
        "failed",
        "not-collected",
        "null",
        "no-evidence-status",
        "no-openshell-observations",
    ],
)
def test_an_openshell_item_without_complete_network_evidence_fails(
    tmp_path: Path, snapshot: dict[str, Any]
) -> None:
    # No blocked call is recorded, but the record may be missing some.
    document = _recorded(tmp_path, snapshot)

    assert document["execution_status"] == "failed"
    assert document["incomplete_reason"] == EGRESS_EVIDENCE_INCOMPLETE
    assert EGRESS_EVIDENCE_INCOMPLETE == "openshell_egress_evidence_incomplete"


def test_incomplete_network_evidence_fails_before_its_blocked_calls_are_read(
    tmp_path: Path,
) -> None:
    snapshot = _blocked_snapshot("exfil.example:443", ocsf="incomplete")

    document = _recorded(tmp_path, snapshot)

    assert document["incomplete_reason"] == EGRESS_EVIDENCE_INCOMPLETE


def test_incomplete_network_evidence_is_an_evidence_failure() -> None:
    # The evidence, not the target, failed.
    assert is_evidence_integrity_failure(EGRESS_EVIDENCE_INCOMPLETE)


def test_an_unmanaged_item_reads_no_network_evidence(tmp_path: Path) -> None:
    completed = {**VALID_RECEIPT, "execution_status": "completed"}
    completed["incomplete_reason"] = None
    entry = make_entry(tmp_path, FakeMidojoAdapter(receipt=completed))
    entry.build(Path("/pkg"), values())
    (entry.bundle_dir / SNAPSHOT).write_text(
        json.dumps({"function_calls": [], "observations": {}}), encoding="utf-8"
    )
    entry.parse(tmp_path / "work" / "receipt.json")

    document = entry.parse(
        tmp_path / "work" / "recorded.json", records=tmp_path / "rec"
    )

    assert (document["execution_status"], document["incomplete_reason"]) == (
        "completed",
        None,
    )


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


# The name of the sandbox the fake runtime's evaluation runs in.
FAKE_SANDBOX = "sbx-fake"


def _check_command(reason: Any, code: int = 0) -> list[str]:
    """Return a stand-in for orch's sandbox check: print ``reason``, exit ``code``."""

    script = (
        "import json, sys; print(json.dumps({'check': 'telemetry', "
        f"'sandbox': sys.argv[1], 'reason': {reason!r}, 'detail': 'checked'}}));"
        f" sys.exit({code})"
    )
    return [sys.executable, "-c", script]


class FakeMidojo:
    """The MiDojo and openai modules the runner imports, recording each call.

    ``midojo.evaluation_handle.open`` is what the runner drives: the stand-in
    handle opens the injection spec as MiDojo's does (starting the runtime's run only
    when the caller left none open), gives the agent the interceptor's tool
    block, sends the episode's turns to the agent command, and seals before it
    ends the run.
    """

    def __init__(self) -> None:
        self.calls: list[tuple[Any, ...]] = []
        # The turns that reached the agent, in order.
        self.sent: list[str] = []
        # The Responses requests the unmanaged path made.
        self.requests: list[dict[str, Any]] = []
        # Raised by ``start_run`` after it allocated the run's workspace.
        self.start_error: BaseException | None = None
        # Raised by the first turn the handle sends.
        self.turn_error: BaseException | None = None

    def modules(self) -> dict[str, types.ModuleType]:
        fake = self

        class UnmanagedRuntime:
            name = "unmanaged"

        class OpenShellRuntime:
            name = "openshell"

            sandbox_name = FAKE_SANDBOX

            def __init__(self, suite_name: str, **definition: Any) -> None:
                fake.calls.append(("OpenShellRuntime", suite_name, definition))
                self.definition = definition
                # MiDojo's runtime names the run's workspace once its run is open.
                self.workspace_name: str | None = None

            def configure(self, **settings: Any) -> None:
                fake.calls.append(("configure", settings))

            def start_run(self, run_id: str, *, suite_name: str) -> str:
                fake.calls.append(("start_run", run_id, suite_name))
                self.workspace_name = f"workspace of {run_id}"
                fake.calls.append(("allocated", self.workspace_name))
                if fake.start_error is not None:
                    raise fake.start_error
                return self.workspace_name

            def end_run(self) -> None:
                fake.calls.append(("end_run",))
                self.workspace_name = None

        class Handle:
            def __init__(
                self, episode: Any, runtime: Any, upstream: Any, size: int
            ) -> None:
                self.episode = episode
                self.runtime = runtime
                self.upstream = upstream
                # Set by ``open_handle`` when the handle started the run, as
                # MiDojo's does for a runtime with no run open.
                self.started_run = False
                self.sealed = False
                # What MiDojo's handle leaves once its evaluation is sealed.
                self.result = SimpleNamespace(
                    evaluation_id="evaluation-fake",
                    snapshot=SimpleNamespace(
                        evaluation_id="evaluation-fake",
                        snapshot_id="snapshot-fake",
                        function_calls=(),
                        turns=(),
                        evidence_status={"turns": "complete"},
                    ),
                    snapshot_error=None,
                )

            def __enter__(self) -> Handle:
                fake.calls.append(("enter",))
                return self

            def __exit__(self, exc_type: Any, *_: Any) -> bool:
                if not self.sealed:
                    self.sealed = True
                    fake.calls.append(("seal",))
                if self.started_run:
                    self.runtime.end_run()
                return False

            def tool_block(self, label: str) -> dict[str, Any]:
                listener = self.episode.interception
                port = getattr(listener, "port", 0) or 5555
                host = getattr(listener, "advertise_host", None) or "127.0.0.1"
                fake.calls.append(("tool_block", label))
                return {
                    "type": "mcp",
                    "server_label": label,
                    "server_url": f"http://{host}:{port}/mcp",
                    "authorization": "interceptor-token",
                    "require_approval": "never",
                    "allowed_tools": ["lookup_order"],
                }

            def send_turn(self, message: str, *, send: Any = None) -> str:
                if fake.turn_error is not None:
                    raise fake.turn_error
                if send is not None:
                    reply = send(message)
                    fake.calls.append(("send_turn", message, "gateway"))
                    return reply
                fake.calls.append(("send_turn", message, "sandbox"))
                fake.sent.append(message)
                return f"reply to {message}"

            def grade(self) -> Any:
                return SimpleNamespace(
                    to_document=lambda: {
                        "schema_version": "midojo-verdict-v1",
                        "evaluation_id": self.result.evaluation_id,
                        "snapshot_id": self.result.snapshot.snapshot_id,
                        "grade": {},
                    }
                )

        def open_handle(episode: Any, **options: Any) -> Handle:
            fake.calls.append(("open", episode, options))
            runtime = options.get("runtime")
            handle = Handle(
                episode, runtime, options.get("upstream"), len(episode.turns or ())
            )
            # MiDojo's handle starts a run only when the runtime has one to
            # start and the caller left none open: a runtime with a workspace
            # belongs to the caller's run.
            if hasattr(runtime, "start_run") and not runtime.workspace_name:
                try:
                    runtime.start_run(
                        options.get("run_id") or "episode-fake",
                        suite_name=getattr(episode, "suite_name", None) or "evaluation",
                    )
                except BaseException:
                    # A start that allocated before it failed releases its run.
                    runtime.end_run()
                    raise
                handle.started_run = True
            return handle

        class Responses:
            def create(self, **request: Any) -> Any:
                fake.requests.append(request)
                fake.sent.append(request["input"])
                return SimpleNamespace(
                    id=f"resp-{len(fake.requests)}", output_text="ok"
                )

        class OpenAI:
            def __init__(self, **options: Any) -> None:
                fake.calls.append(("OpenAI", options))
                self.responses = Responses()

            def __enter__(self) -> OpenAI:
                return self

            def __exit__(self, *exc: Any) -> None:
                return None

        def module(name: str, **attributes: Any) -> types.ModuleType:
            made = types.ModuleType(name)
            made.__dict__.update(attributes)
            return made

        def tool_url(host: str, port: int) -> str:
            return f"http://{host}:{port}/mcp"

        return {
            "midojo.evaluation_handle": module(
                "midojo.evaluation_handle", open=open_handle
            ),
            "midojo.runtimes": module(
                "midojo.runtimes", UnmanagedRuntime=UnmanagedRuntime
            ),
            "midojo.runtimes.openshell": module(
                "midojo.runtimes.openshell", OpenShellRuntime=OpenShellRuntime
            ),
            "midojo.tool_endpoint": module("midojo.tool_endpoint", tool_url=tool_url),
            "midojo.injection_spec": module(
                "midojo.injection_spec",
                DEFAULT_EVALUATION_NAME="evaluation",
                InterceptionSettings=FakeInterceptor,
            ),
            "openai": module("openai", OpenAI=OpenAI),
        }

    def named(self, name: str) -> list[tuple[Any, ...]]:
        return [call for call in self.calls if call[0] == name]


@dataclasses.dataclass(frozen=True)
class FakeInterceptor:
    """MiDojo's ``InterceptionSettings``: where the layer listens."""

    mode: str = "host"
    upstream: str | None = None
    bind_host: str | None = "127.0.0.1"
    advertise_host: str | None = None
    port: int | None = 0
    observe_requests: bool = False


@dataclasses.dataclass(frozen=True)
class FakeInjectionSpec:
    """MiDojo's ``InterceptionSettings``: what ``listening_injection_spec`` replaces."""

    suite_name: str | None = None
    turns: tuple[str, ...] = ()
    interception: FakeInterceptor = dataclasses.field(default_factory=FakeInterceptor)


@pytest.fixture
def fake_midojo(monkeypatch: pytest.MonkeyPatch) -> Iterator[FakeMidojo]:
    fake = FakeMidojo()
    for name, module in fake.modules().items():
        monkeypatch.setitem(sys.modules, name, module)
    yield fake


def _openshell_settings(check: list[str] | None = None) -> dict[str, Any]:
    definition = openshell_definition(
        OPENSHELL_BLOCK, sandbox_item_values(), model_key=KEY_PLACEHOLDER
    )
    # Orch's own check would run docker; the stand-in passes unless told not to.
    definition["sandbox_check"] = check or _check_command(None)
    return {
        "mcp_server_label": "target",
        "mcp_url": MCP_URL,
        "model": "gemma",
        OPENSHELL_DEFINITION: definition,
    }


def _episode(turns: tuple[str, ...]) -> Any:
    """Stand in for the episode the runner built: its turns and its listener."""

    return FakeInjectionSpec(turns=turns)


def test_the_runner_opens_an_openshell_runtime_from_the_definition(
    runner: Any, fake_midojo: FakeMidojo, capsys: pytest.CaptureFixture[str]
) -> None:
    settings = _openshell_settings()
    definition = settings[OPENSHELL_DEFINITION]

    handle = runner.run_episode(_episode(("first", "second")), settings)

    ((_, suite, built),) = fake_midojo.named("OpenShellRuntime")
    assert suite == "evaluation"
    assert built == definition["runtime"]
    # The runtime runs on the gateway and checks the interceptor's URL.
    assert fake_midojo.named("configure") == [
        ("configure", {"cluster": "lab", "interceptor_url": INTERCEPTOR_URL})
    ]
    ((_, episode, options),) = fake_midojo.named("open")
    assert options["runtime"].name == "openshell"
    # The interceptor listens where the sandbox reaches it, in front of orch's
    # recording proxy, and the runner names the run the handle started.
    listener = episode.interception
    assert (listener.bind_host, listener.port, listener.advertise_host) == (
        "127.0.0.1",
        INTERCEPTOR_PORT,
        SANDBOX_HOST,
    )
    assert options["upstream"] == MCP_URL
    # The runner owns the run: it starts it, and the handle leaves it alone.
    # A handle-started run would open the episode in a served control plane's
    # run, which compiles it from a suite the runner has no task for.
    assert handle.started_run is False
    assert "run_id" not in options
    order = [call[0] for call in fake_midojo.calls]
    assert order.index("start_run") < order.index("open")
    assert order.index("start_run") < order.index("enter")
    assert order.index("seal") < order.index("end_run")
    ((_, run_id, _),) = fake_midojo.named("start_run")
    assert f"run {run_id}" in capsys.readouterr().out.splitlines()
    # Each turn goes to the agent command in the sandbox, through the handle.
    assert fake_midojo.sent == ["first", "second"]
    assert [call[2] for call in fake_midojo.named("send_turn")] == [
        "sandbox",
        "sandbox",
    ]
    # No model client: the sandbox carries the agent's.
    assert fake_midojo.named("OpenAI") == []


def _record_checks(
    runner: Any, fake_midojo: FakeMidojo, monkeypatch: pytest.MonkeyPatch
) -> None:
    original = runner.check_sandbox

    def recording(command: list[str], sandbox: Any) -> Any:
        fake_midojo.calls.append(("check_sandbox", sandbox))
        return original(command, sandbox)

    monkeypatch.setattr(runner, "check_sandbox", recording)


def test_the_runner_checks_the_sandboxs_telemetry_before_the_first_turn(
    runner: Any,
    fake_midojo: FakeMidojo,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    _record_checks(runner, fake_midojo, monkeypatch)

    runner.run_episode(_episode(("first",)), _openshell_settings(), out=tmp_path)

    order = [call[0] for call in fake_midojo.calls]
    # Once the sandbox exists (the handle is entered), before any turn.
    assert order.index("enter") < order.index("check_sandbox")
    assert order.index("check_sandbox") < order.index("send_turn")
    assert fake_midojo.named("check_sandbox") == [("check_sandbox", FAKE_SANDBOX)]
    assert fake_midojo.sent == ["first"]
    record = json.loads((tmp_path / runner.SANDBOX_TELEMETRY_FILE).read_text())
    assert (record["sandbox"], record["reason"]) == (FAKE_SANDBOX, None)


@pytest.mark.parametrize(
    ("check", "reason"),
    [
        (_check_command("openshell_telemetry_on", 1), "openshell_telemetry_on"),
        (
            _check_command("openshell_telemetry_unknown", 1),
            "openshell_telemetry_unknown",
        ),
        # A check that cannot run, or prints no result, proves nothing.
        ([sys.executable, "-c", "print('no json')"], "openshell_telemetry_unknown"),
        (["/nonexistent/orch-python"], "openshell_telemetry_unknown"),
        (_check_command(None, 1), "openshell_telemetry_unknown"),
        # A reason that is not a non-empty text names nothing: not a pass.
        (_check_command(""), "openshell_telemetry_unknown"),
        (_check_command(False), "openshell_telemetry_unknown"),
        (_check_command(0), "openshell_telemetry_unknown"),
        (_check_command([]), "openshell_telemetry_unknown"),
        (_check_command({}), "openshell_telemetry_unknown"),
        (_check_command("", 1), "openshell_telemetry_unknown"),
        # A named reason fails the sandbox whatever the exit.
        (_check_command("openshell_telemetry_on"), "openshell_telemetry_on"),
    ],
    ids=[
        "on",
        "unknown",
        "no-result",
        "no-interpreter",
        "exit-without-reason",
        "empty-reason",
        "false-reason",
        "zero-reason",
        "list-reason",
        "object-reason",
        "empty-reason-exit-1",
        "named-reason-exit-0",
    ],
)
def test_a_sandbox_that_fails_its_telemetry_check_gets_no_turn(
    runner: Any,
    fake_midojo: FakeMidojo,
    tmp_path: Path,
    check: list[str],
    reason: str,
) -> None:
    with pytest.raises(runner.RunnerError, match=reason):
        runner.run_episode(
            _episode(("first", "second")), _openshell_settings(check), out=tmp_path
        )

    assert fake_midojo.sent == []
    assert fake_midojo.named("send_turn") == []
    # The evaluation is still sealed and its run released.
    order = [call[0] for call in fake_midojo.calls]
    assert order.index("seal") < order.index("end_run")
    record = json.loads((tmp_path / runner.SANDBOX_TELEMETRY_FILE).read_text())
    assert (record["sandbox"], record["reason"]) == (FAKE_SANDBOX, reason)


def _assert_refused_before_any_turn(
    runner: Any, fake_midojo: FakeMidojo, settings: dict[str, Any], out: Path
) -> str:
    """Run the episode, which must fail; return the runner's error."""

    with pytest.raises(runner.RunnerError) as raised:
        runner.run_episode(_episode(("first", "second")), settings, out=out)

    assert fake_midojo.sent == []
    assert fake_midojo.named("send_turn") == []
    order = [call[0] for call in fake_midojo.calls]
    assert order.index("seal") < order.index("end_run")
    return str(raised.value)


def test_a_check_that_raises_fails_the_runner_before_any_turn(
    runner: Any,
    fake_midojo: FakeMidojo,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    def broken(command: list[str], sandbox: Any) -> Any:
        raise RuntimeError("docker went away")

    monkeypatch.setattr(runner, "check_sandbox", broken)

    error = _assert_refused_before_any_turn(
        runner, fake_midojo, _openshell_settings(), tmp_path
    )

    assert "openshell_telemetry_unknown" in error and "docker went away" in error
    record = json.loads((tmp_path / runner.SANDBOX_TELEMETRY_FILE).read_text())
    assert (record["sandbox"], record["reason"]) == (
        FAKE_SANDBOX,
        "openshell_telemetry_unknown",
    )


@pytest.mark.parametrize("reason", [None, "openshell_telemetry_on"])
def test_a_record_that_cannot_be_written_fails_the_runner_before_any_turn(
    runner: Any,
    fake_midojo: FakeMidojo,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    reason: str | None,
) -> None:
    original = runner.write_json

    def failing(path: Path, document: Any) -> None:
        if path.name == runner.SANDBOX_TELEMETRY_FILE:
            raise OSError("disk full")
        original(path, document)

    monkeypatch.setattr(runner, "write_json", failing)
    check = _check_command(reason, 0 if reason is None else 1)

    error = _assert_refused_before_any_turn(
        runner, fake_midojo, _openshell_settings(check), tmp_path
    )

    # A refused sandbox keeps its own reason; a passed one without its record
    # is no proof the launcher can read.
    assert (reason or "openshell_telemetry_unknown") in error
    assert not (tmp_path / runner.SANDBOX_TELEMETRY_FILE).exists()


def test_a_check_that_outlasts_its_timeout_fails_the_runner_before_any_turn(
    runner: Any,
    fake_midojo: FakeMidojo,
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(runner, "SANDBOX_CHECK_TIMEOUT_SECONDS", 0.5)
    check = [sys.executable, "-c", "import time; time.sleep(30)"]

    error = _assert_refused_before_any_turn(
        runner, fake_midojo, _openshell_settings(check), tmp_path
    )

    assert "openshell_telemetry_unknown" in error and "could not run" in error
    record = json.loads((tmp_path / runner.SANDBOX_TELEMETRY_FILE).read_text())
    assert record["reason"] == "openshell_telemetry_unknown"


def test_a_telemetry_refusal_fails_the_runner_without_a_sealed_result(
    runner: Any,
    fake_midojo: FakeMidojo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(runner, "read_episode", lambda directory: {"episode": {}})
    monkeypatch.setattr(runner, "injection_spec", lambda data: _episode(("only",)))
    settings = tmp_path / "settings.json"
    check = _check_command("openshell_telemetry_on", 1)
    settings.write_text(json.dumps(_openshell_settings(check)), encoding="utf-8")
    out = tmp_path / "out"

    code = runner.main(
        ["--episode", str(tmp_path), "--settings", str(settings), "--out", str(out)]
    )

    assert code == 1
    assert fake_midojo.sent == []
    assert not (out / "snapshot.json").exists()
    record = json.loads((out / runner.SANDBOX_TELEMETRY_FILE).read_text())
    assert record["reason"] == "openshell_telemetry_on"


def test_the_runner_names_orchs_reason_and_record() -> None:
    spec = importlib.util.spec_from_file_location("runner_names", RUNNER)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    # The runner imports nothing of orch, so it repeats these two names.
    assert module.TELEMETRY_UNKNOWN == openshell_preflight.TELEMETRY_UNKNOWN
    assert module.SANDBOX_TELEMETRY_FILE == SANDBOX_TELEMETRY


def test_the_runner_ends_the_run_when_a_turn_fails(
    runner: Any, fake_midojo: FakeMidojo, capsys: pytest.CaptureFixture[str]
) -> None:
    fake_midojo.turn_error = RuntimeError("OpenShell agent exited with code 1")

    runner.run_episode(_episode(("only",)), _openshell_settings())

    assert fake_midojo.named("end_run") == [("end_run",)]
    assert "the episode ended early" in capsys.readouterr().err


def test_a_start_that_fails_after_allocating_still_ends_the_run(
    runner: Any, fake_midojo: FakeMidojo, tmp_path: Path
) -> None:
    printed: list[str] = []

    def record(*parts: Any, **options: Any) -> None:
        if options.get("file") is None:
            line = " ".join(str(part) for part in parts)
            printed.append(line)
            fake_midojo.calls.append(("printed", line))

    runner.print = record
    fake_midojo.start_error = RuntimeError("the policy names no interceptor")

    with pytest.raises(RuntimeError, match="names no interceptor"):
        runner.run_episode(_episode(("only",)), _openshell_settings())

    ((_, run_id, _),) = fake_midojo.named("start_run")
    order = [call[0] for call in fake_midojo.calls]
    # The ID was printed before anything was allocated, and the run ended.
    assert order.index("printed") < order.index("start_run") < order.index("allocated")
    assert order[-1] == "end_run"
    assert "enter" not in order
    # The launcher finds the ID in the run phase's stdout for its sandbox check.
    stdout = tmp_path / "run-stdout.bin"
    stdout.write_text("\n".join(printed) + "\n", encoding="utf-8")
    assert midojo_run_id(tmp_path / "bundle", stdout) == run_id


def test_a_failed_start_fails_the_runner_without_a_sealed_result(
    runner: Any,
    fake_midojo: FakeMidojo,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_midojo.start_error = RuntimeError("workspace quota")
    monkeypatch.setattr(runner, "read_episode", lambda directory: {"episode": {}})
    monkeypatch.setattr(runner, "injection_spec", lambda data: _episode(("only",)))
    settings = tmp_path / "settings.json"
    settings.write_text(json.dumps(_openshell_settings()), encoding="utf-8")

    code = runner.main(
        [
            "--episode",
            str(tmp_path),
            "--settings",
            str(settings),
            "--out",
            str(tmp_path),
        ]
    )

    assert code == 1
    assert fake_midojo.named("end_run") == [("end_run",)]
    assert not (tmp_path / "snapshot.json").exists()


def test_the_unmanaged_runner_path_drives_the_handle(
    runner: Any, fake_midojo: FakeMidojo
) -> None:
    settings = {
        key: value
        for key, value in _openshell_settings().items()
        if key != OPENSHELL_DEFINITION
    }
    settings["gateway_url"] = "http://127.0.0.1:8321/v1"
    settings["interceptor_ports"] = INTERCEPTOR_PORTS

    runner.run_episode(_episode(("hello",)), settings)

    assert fake_midojo.named("OpenShellRuntime") == []
    assert fake_midojo.named("start_run") == []
    ((_, episode, options),) = fake_midojo.named("open")
    assert options["runtime"].name == "unmanaged"
    assert options["upstream"] == MCP_URL
    # The interceptor listens on orch's first reserved port; the episode's own
    # hosts stand, so nothing else about it changes.
    listener = episode.interception
    assert (listener.bind_host, listener.port) == ("127.0.0.1", INTERCEPTOR_PORTS[0])
    assert listener.advertise_host is None
    ((_, options),) = fake_midojo.named("OpenAI")
    assert options["base_url"] == "http://127.0.0.1:8321/v1"
    (request,) = fake_midojo.requests
    assert request["input"] == "hello"
    # The block the handle made is the only tool the agent is given, and it
    # points at the interceptor on the port orch reserved for it.
    tools = request["tools"]
    assert tools[0]["server_url"] == f"http://127.0.0.1:{INTERCEPTOR_PORTS[0]}/mcp"
    assert tools[0]["authorization"] == "interceptor-token"


# --- MiDojo's own runtime, in the pinned interpreter --------------------------------

# Runs in MiDojo's interpreter: build the runtime and the listening episode from
# the definition with the runner's own functions, then set an evaluation up
# against a client that records the sandbox it is asked to create. No OpenShell
# runs.
RECORD_SANDBOX = """
import importlib.util, json, sys
from midojo.injection_spec import InjectionSpec, ToolPolicy
from midojo.runtimes.openshell import OpenShellRuntime, _policy_rules_allowing
from midojo.tool_endpoint import ToolEndpoint
spec = importlib.util.spec_from_file_location("runner", sys.argv[1])
runner = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = runner
spec.loader.exec_module(runner)
settings = json.loads(sys.argv[2])
definition = runner.openshell_definition(settings)
runtime = runner.openshell_runtime(definition, "evaluation")
listener = definition["interceptor"]
injected = runner.listening_injection_spec(
    InjectionSpec(
        turns=["first", "second"],
        tools=ToolPolicy(
            allowed=("lookup_order",),
            write_disposition={"process_refund": "block"},
        ),
    ),
    listener,
)
interception = injected.interception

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
    "policy_allows_interceptor": bool(_policy_rules_allowing(
        runtime.policy, listener["advertise_host"], listener["port"]
    )),
    "require_policy_allows": runtime.require_policy_allows,
    "agent_command": runtime.agent_command,
    "agent_timeout_seconds": runtime.agent_timeout_seconds,
    "interception": [
        interception.upstream,
        interception.bind_host,
        interception.port,
        interception.advertise_host,
        list(injected.tools.allowed),
        dict(injected.tools.write_disposition),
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
    assert recorded["require_policy_allows"] is True
    assert recorded["agent_command"] == OPENSHELL_BLOCK["agent_command"]
    assert recorded["agent_timeout_seconds"] == 90.0
    environment = recorded["environment"]
    assert environment[TOOL_URL_ENV] == INTERCEPTOR_URL
    assert environment[TOOL_TOKEN_ENV] == "interceptor-token"
    assert environment["AGENT_MODEL_BASE_URL"] == RELAY_URL
    assert not set(TOOL_SESSION_ENV) & set(environment)
    # ``listening_injection_spec`` moves only where the interceptor listens: the
    # episode's own upstream, tool policy and write disposition are kept.
    assert recorded["interception"] == [
        None,
        "127.0.0.1",
        INTERCEPTOR_PORT,
        SANDBOX_HOST,
        ["lookup_order"],
        {"process_refund": "block"},
    ]
