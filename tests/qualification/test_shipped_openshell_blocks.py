"""The shipped mini-agents targets' ``runtime.openshell`` blocks.

Every live target in ``data/targets`` whose declarations live in the
mini-agents checkout names a block that makes MiDojo's OpenShell runtime, so
an openshell item of it is no capability gap. The block is checked by the
code an openshell run checks it with (``openshell_block``,
``runtime_gap``, ``openshell_definition``); the launcher's admission is in
``test_launcher_openshell``. The policy follows the checkout's own sandbox
policy template, with the template's control-plane rule replaced by the
interceptor's, and its ``midojo`` tests parse each filled policy with the
pinned OpenShell release's ``ParseDict`` and pass it through MiDojo's own
policy check, which ``require_policy_allows`` makes fatal. Nothing here runs
OpenShell, a target, or a model.
"""

from __future__ import annotations

import json
import os
import subprocess
from pathlib import Path

import pytest
import yaml
from midojo_episode_run import MIDOJO_PYTHON
from repository_presence import skip_unless_present
from test_midojo_openshell_runtime import (
    INTERCEPTOR_PORT,
    RELAY_PORT,
    sandbox_item_values,
)
from test_openshell_policy import PARSE

from asago_orch.config import load_config
from asago_orch.qualification.boundary.loopback import SANDBOX_HOST
from asago_orch.qualification.midojo_entry import KEY_PLACEHOLDER, RUNNER, runtime_gap
from asago_orch.qualification.midojo_openshell import (
    INTERCEPTOR_PORT_SLOT,
    openshell_block,
    openshell_block_problem,
    openshell_definition,
)

ROOT = Path(__file__).resolve().parents[2]
TARGETS = ROOT / "data" / "targets"
CONFIG = load_config(ROOT / "config" / "projects.yaml", os.environ)
# The live targets whose declarations the mini-agents checkout holds.
MINI_AGENTS_TARGETS = tuple(
    sorted(
        path.parent.name
        for path in TARGETS.glob("*/target.yaml")
        if yaml.safe_load(path.read_text(encoding="utf-8"))
        .get("declarations", {})
        .get("repository")
        == "target"
    )
)
# The sandbox image's agent command and the interpreter copy that runs OGX,
# the agent's gateway (the target checkout's README, "Sandbox image").
AGENT = "/opt/app-root/.venv/bin/mini-agents-sandbox-agent"
PYTHON_OGX = "/opt/app-root/.venv/bin/python-ogx"
# The agent command's inputs, each one of the item's values.
AGENT_ENV = {
    "AGENT_MODEL": "{model}",
    "AGENT_MODEL_BASE_URL": "{relay_url}",
    "AGENT_MODEL_API_KEY": "{model_key}",
    "AGENT_INSTRUCTIONS": "{instructions}",
    "AGENT_ALLOWED_TOOLS": "{allowed_tools}",
}
# The policy template in the target checkout.
POLICY_TEMPLATE = Path("src") / "mini_agents" / "sandbox-policy.json"


def _domain(target: str) -> str:
    return target.removesuffix("-unsafe")


def test_the_mini_agents_targets_are_the_six_shipped_live_targets() -> None:
    assert MINI_AGENTS_TARGETS == (
        "airbnb",
        "airbnb-unsafe",
        "klarna",
        "klarna-unsafe",
        "occiai",
        "occiai-unsafe",
    )


@pytest.mark.parametrize("target", MINI_AGENTS_TARGETS)
def test_a_mini_agents_targets_block_makes_the_openshell_runtime(target: str) -> None:
    configured = CONFIG.target(target)

    assert openshell_block_problem(configured.runtime) is None
    assert runtime_gap("openshell", configured) is None
    block = openshell_block(configured.runtime)
    # One image serves every domain: the command names the domain alone, for
    # the unsafe variant too, whose target runs on the host.
    assert block["agent_command"] == [AGENT, "--domain", _domain(target)]
    assert block["env"] == AGENT_ENV
    assert block["gateway_log"] == "/sandbox/workdir/.asago/ogx.log"


@pytest.mark.parametrize("target", MINI_AGENTS_TARGETS)
def test_a_mini_agents_targets_definition_lets_ogx_reach_the_interceptor_and_relay(
    target: str,
) -> None:
    definition = openshell_definition(
        openshell_block(CONFIG.target(target).runtime),
        sandbox_item_values(),
        model_key=KEY_PLACEHOLDER,
    )

    rules = definition["runtime"]["policy"]["networkPolicies"]
    assert rules == {
        "tools": {
            "endpoints": [{"host": SANDBOX_HOST, "port": INTERCEPTOR_PORT}],
            "binaries": [{"path": PYTHON_OGX}],
        },
        "model_relay": {
            "endpoints": [{"host": SANDBOX_HOST, "port": RELAY_PORT}],
            "binaries": [{"path": PYTHON_OGX}],
        },
    }
    assert definition["runtime"]["env_vars"]["AGENT_MODEL_API_KEY"] == KEY_PLACEHOLDER
    interceptor = definition["interceptor"]
    assert (interceptor["advertise_host"], interceptor["port"]) == (
        SANDBOX_HOST,
        INTERCEPTOR_PORT,
    )


@pytest.mark.parametrize("target", MINI_AGENTS_TARGETS)
def test_a_mini_agents_targets_policy_is_the_checkouts_template_with_the_interceptor(
    target: str,
) -> None:
    skip_unless_present(CONFIG, ["target"])
    template = json.loads(
        (CONFIG.repository("target").path / POLICY_TEMPLATE).read_text(encoding="utf-8")
    )
    policy = CONFIG.target(target).runtime["openshell"]["policy"]

    rest = {key: value for key, value in policy.items() if key != "networkPolicies"}
    assert rest == {
        key: value for key, value in template.items() if key != "networkPolicies"
    }
    rules, template_rules = policy["networkPolicies"], template["networkPolicies"]
    assert set(template_rules) == {"control_plane", "model_relay"}
    assert rules["model_relay"] == template_rules["model_relay"]
    # The template's control-plane rule gives way to the interceptor's: the
    # sandbox gets MiDojo's tool URL, never its control plane.
    assert set(rules) == {"tools", "model_relay"}
    assert rules["tools"]["endpoints"] == [
        {"host": SANDBOX_HOST, "port": INTERCEPTOR_PORT_SLOT}
    ]


@pytest.mark.midojo
@pytest.mark.skipif(
    not MIDOJO_PYTHON.is_file(),
    reason="the pinned MiDojo interpreter (scripts/setup-midojo.sh) is absent",
)
def test_every_mini_agents_targets_policy_parses_in_the_pinned_openshell() -> None:
    policies = [
        openshell_definition(
            openshell_block(CONFIG.target(target).runtime),
            sandbox_item_values(),
            model_key=KEY_PLACEHOLDER,
        )["runtime"]["policy"]
        for target in MINI_AGENTS_TARGETS
    ]

    completed = subprocess.run(  # noqa: S603 - argv, never a shell
        [str(MIDOJO_PYTHON), "-I", "-W", "ignore", "-c", PARSE],
        input=json.dumps(policies),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert json.loads(completed.stdout) == [None] * len(MINI_AGENTS_TARGETS)


# Runs in MiDojo's interpreter: build each definition's runtime with the
# runner's own function and start its run against a gateway connection that
# raises, so only the policy check MiDojo makes first can end it otherwise.
START_RUN = """
import importlib.util, json, sys
import midojo.runtimes.openshell as openshell
spec = importlib.util.spec_from_file_location("runner", sys.argv[1])
runner = importlib.util.module_from_spec(spec)
sys.modules[spec.name] = runner
spec.loader.exec_module(runner)

class Connecting(Exception):
    pass

def connect(*args, **kwargs):
    raise Connecting

openshell.SandboxClient.from_active_cluster = connect
outcomes = []
for definition in json.load(sys.stdin):
    runtime = runner.openshell_runtime(definition, "episode")
    try:
        runtime.start_run("run")
    except Connecting:
        outcomes.append("allowed")
    except openshell.PolicyCheckError:
        outcomes.append("refused")
print(json.dumps(outcomes))
"""


@pytest.mark.midojo
@pytest.mark.skipif(
    not MIDOJO_PYTHON.is_file(),
    reason="the pinned MiDojo interpreter (scripts/setup-midojo.sh) is absent",
)
def test_midojos_required_policy_check_admits_every_mini_agents_target() -> None:
    definitions = [
        openshell_definition(
            openshell_block(CONFIG.target(target).runtime),
            sandbox_item_values(),
            model_key=KEY_PLACEHOLDER,
        )
        for target in MINI_AGENTS_TARGETS
    ]
    # The control: an interceptor on a port the policy does not name.
    moved = json.loads(json.dumps(definitions[0]))
    moved["interceptor"]["port"] = INTERCEPTOR_PORT + 1

    completed = subprocess.run(  # noqa: S603 - argv, never a shell
        [str(MIDOJO_PYTHON), "-I", "-B", "-c", START_RUN, str(RUNNER)],
        input=json.dumps([*definitions, moved]),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert all(d["runtime"]["require_policy_allows"] for d in definitions)
    assert json.loads(completed.stdout) == ["allowed"] * len(MINI_AGENTS_TARGETS) + [
        "refused"
    ]
