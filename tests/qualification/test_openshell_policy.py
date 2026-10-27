"""The sandbox policy check against the pinned OpenShell schema.

Each case is a policy and orch's verdict on it; most also say whether
OpenShell's own ``ParseDict`` takes it. The offline test checks orch's
verdicts. The ``midojo`` tests run in MiDojo's interpreter, which has the
pinned OpenShell release: every case orch admits must parse there, each case
with a stated parse outcome must have it, and the schema file orch reads
must be what ``scripts/openshell_policy_schema.py`` prints from that
release. No test runs OpenShell itself.
"""

from __future__ import annotations

import copy
import json
import random
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from midojo_episode_run import MIDOJO_PYTHON
from test_midojo_openshell import IMAGE_ID, OPENSHELL_BLOCK
from test_midojo_openshell_runtime import sandbox_item_values

from asago_orch.config import load_config
from asago_orch.qualification.midojo_entry import KEY_PLACEHOLDER
from asago_orch.qualification.midojo_openshell import (
    openshell_block_problem,
    openshell_definition,
)
from asago_orch.qualification.openshell_policy import (
    SCHEMA_FILE,
    PolicyShapeError,
    check_policy,
    load_schema,
    unencodable,
)

ROOT = Path(__file__).resolve().parents[2]
GENERATOR = ROOT / "scripts" / "openshell_policy_schema.py"
# Runs in MiDojo's interpreter, which has the pinned OpenShell release.
requires_midojo = pytest.mark.skipif(
    not MIDOJO_PYTHON.is_file(),
    reason="the pinned MiDojo interpreter (scripts/setup-midojo.sh) is absent",
)
UINT32_MAX = 2**32 - 1
# An unpaired surrogate: a Python text, but no UTF-8 encodes it.
SURROGATE = "\ud800"


@dataclass(frozen=True)
class Case:
    name: str
    policy: dict[str, Any]
    # Whether orch admits the policy.
    admitted: bool
    # Whether OpenShell's ParseDict takes it; None where orch is stricter
    # than proto-JSON and either outcome is fine.
    parses: bool | None


def _policy(**top: Any) -> dict[str, Any]:
    policy = copy.deepcopy(OPENSHELL_BLOCK["policy"])
    policy.update(top)
    return policy


def _endpoint(**fields: Any) -> dict[str, Any]:
    """Return the block's policy with ``fields`` on the interceptor's endpoint."""

    policy = _policy()
    policy["networkPolicies"]["tools"]["endpoints"][0].update(fields)
    return policy


def _allow(**allow: Any) -> dict[str, Any]:
    return _endpoint(protocol="rest", rules=[{"allow": allow}])


CASES = [
    Case("the block's policy", _policy(), True, True),
    # Enums: a value name of the pinned enum, nothing else.
    Case("tls garbage", _endpoint(tls="garbage"), False, False),
    Case("enforcement garbage", _endpoint(enforcement="garbage"), False, False),
    Case("access garbage", _endpoint(access="garbage"), False, False),
    Case("tls lowercase", _endpoint(tls="network_tls_mode_skip"), False, False),
    Case(
        "valid enums",
        _endpoint(
            tls="NETWORK_TLS_MODE_SKIP",
            enforcement="NETWORK_ENFORCEMENT_MODE_ENFORCE",
            access="NETWORK_ACCESS_PRESET_READ_ONLY",
        ),
        True,
        True,
    ),
    Case("tls as a number", _endpoint(tls=1), False, None),
    # uint32 bounds, on a scalar and a repeated field.
    Case("version 0", _policy(version=0), True, True),
    Case("version 2^32-1", _policy(version=UINT32_MAX), True, True),
    Case("version 2^32", _policy(version=UINT32_MAX + 1), False, False),
    Case("version -1", _policy(version=-1), False, False),
    Case("version true", _policy(version=True), False, False),
    Case("version 1.5", _policy(version=1.5), False, False),
    Case("version as a text", _policy(version="1"), False, None),
    Case("ports 0 and 2^32-1", _endpoint(ports=[0, UINT32_MAX]), True, True),
    Case("ports 2^32", _endpoint(ports=[UINT32_MAX + 1]), False, False),
    Case("ports not a list", _endpoint(ports=80), False, False),
    Case(
        "graphqlMaxBodyBytes 2^32",
        _endpoint(graphqlMaxBodyBytes=UINT32_MAX + 1),
        False,
        False,
    ),
    Case("allowedIps holds null", _endpoint(allowedIps=[None]), False, False),
    Case("allowedIps holds a number", _endpoint(allowedIps=[10]), False, False),
    Case("tls null", _endpoint(tls=None), False, None),
    Case("snake_case field", _endpoint(allowed_ips=["10.0.0.1"]), False, None),
    Case("unknown endpoint field", _endpoint(verbs=["GET"]), False, False),
    # L7 rules and their sub-messages.
    Case("L7 allow", _allow(method="POST", path="/mcp"), True, True),
    Case(
        "L7 allow with query and params",
        _allow(
            method="GET",
            path="/search",
            query={"q": {"glob": "*"}},
            params={"id": {"any": ["1", "2"]}},
            fields=["title"],
        ),
        True,
        True,
    ),
    Case(
        "L7 deny rules",
        _endpoint(protocol="rest", denyRules=[{"method": "DELETE", "path": "/*"}]),
        True,
        True,
    ),
    Case(
        "MCP options",
        _endpoint(mcp={"strictToolNames": True, "versions": ["2025-06-18"]}),
        True,
        True,
    ),
    Case(
        "GraphQL persisted queries",
        _endpoint(
            graphqlPersistedQueries={
                "abc": {"operationType": "query", "operationName": "Q"}
            }
        ),
        True,
        True,
    ),
    Case(
        "L7 rules not a list",
        _endpoint(rules={"allow": {"method": "POST"}}),
        False,
        False,
    ),
    Case("L7 allow not a mapping", _endpoint(rules=[{"allow": "POST"}]), False, False),
    Case("L7 allow unknown key", _allow(verb="POST"), False, False),
    Case("L7 query matcher a text", _allow(query={"q": "x"}), False, False),
    Case("L7 query any not a list", _allow(query={"q": {"any": "x"}}), False, False),
    Case("L7 method a number", _allow(method=1), False, False),
    Case(
        "MCP option not a bool", _endpoint(mcp={"strictToolNames": "yes"}), False, False
    ),
    # Invalid Unicode, as a value and as a map key, at each level.
    Case("L7 path a surrogate", _allow(method="POST", path=SURROGATE), False, False),
    Case(
        "L7 query key a surrogate",
        _allow(query={SURROGATE: {"glob": "*"}}),
        False,
        False,
    ),
    Case(
        "L7 any item a surrogate",
        _allow(query={"q": {"any": ["a", "b" + SURROGATE]}}),
        False,
        False,
    ),
    Case("protocol a surrogate", _endpoint(protocol="rest" + SURROGATE), False, False),
    Case(
        "rule name a surrogate",
        _policy(
            networkPolicies={
                **_policy()["networkPolicies"],
                "x" + SURROGATE: {
                    "endpoints": [{"host": "example.com", "port": 443}],
                    "binaries": [{"path": "/bin/true"}],
                },
            }
        ),
        False,
        False,
    ),
    Case(
        "runAsUser a surrogate",
        _policy(process={"runAsUser": "1500" + SURROGATE}),
        False,
        False,
    ),
    Case(
        "middleware",
        _policy(networkMiddlewares={"m": {"name": "m", "config": {"a": 1}}}),
        False,
        None,
    ),
]
IDS = [case.name for case in CASES]


def _block(policy: dict[str, Any]) -> dict[str, Any]:
    return {"openshell": {**OPENSHELL_BLOCK, "policy": policy}}


@pytest.mark.parametrize("case", CASES, ids=IDS)
def test_orch_admits_exactly_the_policies_it_should(case: Case) -> None:
    problem = openshell_block_problem(_block(case.policy))

    assert (problem is None) is case.admitted, problem
    # A reason names the field and escapes what it shows, so it encodes.
    assert problem is None or problem.encode("utf-8")


def test_an_invalid_text_is_named_by_its_path_and_shown_escaped() -> None:
    problem = openshell_block_problem(_block(_allow(path=SURROGATE)))
    key = openshell_block_problem(_block(_allow(query={SURROGATE: {"glob": "*"}})))

    assert problem == (
        "runtime.openshell.policy.networkPolicies.tools.endpoints[0].rules[0]"
        ".allow.path is not valid UTF-8 text"
    )
    assert key == (
        "runtime.openshell.policy.networkPolicies.tools.endpoints[0].rules[0]"
        ".allow.query key '\\ud800' is not valid UTF-8 text"
    )


def test_the_policy_check_alone_refuses_invalid_text() -> None:
    """The schema check refuses it too, without the block's own scan."""

    with pytest.raises(PolicyShapeError, match=r"allow.path is not valid UTF-8 text: "):
        check_policy(_slots(_allow(path=SURROGATE)), "policy")
    with pytest.raises(PolicyShapeError, match=r"keys that are not valid UTF-8"):
        check_policy(_slots(_allow(query={SURROGATE: {"glob": "*"}})), "policy")


def _slots(policy: dict[str, Any]) -> Any:
    return _filled(policy)


def test_an_enum_or_bound_failure_names_the_field_and_what_it_takes() -> None:
    assert (
        openshell_block_problem(_block(_endpoint(tls="garbage")))
        == "runtime.openshell.policy.networkPolicies.tools.endpoints[0].tls is not "
        "one of NETWORK_TLS_MODE_UNSPECIFIED, NETWORK_TLS_MODE_SKIP, "
        "NETWORK_TLS_MODE_TERMINATE, NETWORK_TLS_MODE_PASSTHROUGH"
    )
    assert openshell_block_problem(_block(_policy(version=UINT32_MAX + 1))) == (
        "runtime.openshell.policy.version is not a uint32, an integer 0..4294967295"
    )
    assert openshell_block_problem(_block(_endpoint(allowed_ips=[]))) == (
        "runtime.openshell.policy.networkPolicies.tools.endpoints[0].allowed_ips: "
        "write it allowedIps"
    )


def test_the_required_endpoints_are_still_checked_beside_the_schema() -> None:
    policy = _allow(method="POST", path="/mcp")
    del policy["networkPolicies"]["model_relay"]

    problem = openshell_block_problem(_block(policy))

    assert problem is not None and "the sandbox cannot reach the model relay" in problem


def test_the_schema_file_is_for_the_configured_openshell_release() -> None:
    shipped = load_config(ROOT / "config" / "projects.yaml", {})

    schema = load_schema()

    assert schema["openshell"] == shipped.tools["midojo"].openshell_version
    assert schema["root"] == "openshell.sandbox.v1.SandboxPolicy"


# --- against the pinned OpenShell release, in MiDojo's interpreter --------------------

PARSE = """
import json, sys
from google.protobuf.json_format import ParseDict
from openshell._proto import openshell_pb2
results = []
for policy in json.load(sys.stdin):
    try:
        ParseDict(policy, openshell_pb2.SandboxSpec().policy)
        results.append(None)
    except Exception as error:
        results.append(f"{type(error).__name__}: {error}")
print(json.dumps(results))
"""


def _filled(policy: dict[str, Any]) -> Any:
    """Return ``policy`` as the runner hands it to MiDojo: its port slots filled."""

    definition = openshell_definition(
        {**OPENSHELL_BLOCK, "policy": policy},
        sandbox_item_values(image_id=IMAGE_ID),
        model_key=KEY_PLACEHOLDER,
    )
    return definition["runtime"]["policy"]


@pytest.mark.midojo
@requires_midojo
def test_every_policy_orch_admits_parses_in_the_pinned_openshell() -> None:
    completed = subprocess.run(  # noqa: S603 - argv, never a shell
        [str(MIDOJO_PYTHON), "-I", "-W", "ignore", "-c", PARSE],
        input=json.dumps([_filled(case.policy) for case in CASES]),
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    errors = json.loads(completed.stdout)
    for case, error in zip(CASES, errors, strict=True):
        admitted = openshell_block_problem(_block(case.policy)) is None
        if admitted:
            assert error is None, f"{case.name}: orch admits it, OpenShell: {error}"
        if case.parses is not None:
            assert (error is None) is case.parses, f"{case.name}: {error}"


@pytest.mark.midojo
@requires_midojo
def test_the_schema_file_is_what_the_pinned_openshell_release_describes() -> None:
    completed = subprocess.run(  # noqa: S603 - argv, never a shell
        [str(MIDOJO_PYTHON), "-I", "-W", "ignore", str(GENERATOR)],
        capture_output=True,
        text=True,
        timeout=120,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    assert completed.stdout == SCHEMA_FILE.read_text(encoding="utf-8")


def _mutations(count: int) -> list[dict[str, Any]]:
    """Return ``count`` seeded mutations of the valid L7 policy, admitted or not."""

    rng = random.Random(20261027)
    junk: list[Any] = [None, 0, -1, UINT32_MAX, UINT32_MAX + 1, True, 1.5, "", "x"]
    junk += [[], {}, [1], ["x"], {"x": 1}, "NETWORK_TLS_MODE_SKIP", 2**31]
    # Invalid Unicode: a lone surrogate, as a text, a list item and a map key.
    junk += [SURROGATE, "/a" + SURROGATE, [SURROGATE], {SURROGATE: {"glob": "*"}}]
    names = ["tls", "access", "ports", "rules", "mcp", "version", "allowedIps"]
    names += ["glob", "any", "method", "query", "zz", SURROGATE]

    def mutate(node: Any) -> None:
        if isinstance(node, dict) and node:
            key = rng.choice(list(node))
            roll = rng.random()
            if roll < 0.25:
                node[rng.choice(names)] = copy.deepcopy(rng.choice(junk))
            elif roll < 0.55:
                node[key] = copy.deepcopy(rng.choice(junk))
            else:
                mutate(node[key])
        elif isinstance(node, list) and node:
            index = rng.randrange(len(node))
            if rng.random() < 0.4:
                node[index] = copy.deepcopy(rng.choice(junk))
            else:
                mutate(node[index])

    base = _allow(method="GET", path="/x", query={"q": {"glob": "*", "any": ["a"]}})
    policies = []
    for _ in range(count):
        policy = copy.deepcopy(base)
        for _ in range(rng.randint(1, 3)):
            mutate(policy)
        policies.append(policy)
    return policies


def test_no_mutated_policy_with_invalid_text_is_admitted() -> None:
    policies = _mutations(3000)

    invalid = [policy for policy in policies if unencodable(policy, "policy")]
    assert len(invalid) > 100
    for policy in policies:
        problem = openshell_block_problem(_block(policy))
        if problem is None:
            # What the runner's settings carry encodes as UTF-8.
            json.dumps(_filled(policy), ensure_ascii=False).encode("utf-8")
        else:
            problem.encode("utf-8")
    assert all(openshell_block_problem(_block(policy)) for policy in invalid)


@pytest.mark.midojo
@requires_midojo
def test_every_mutated_policy_orch_admits_parses_in_the_pinned_openshell() -> None:
    admitted = [
        policy
        for policy in _mutations(3000)
        if openshell_block_problem(_block(policy)) is None
    ]
    completed = subprocess.run(  # noqa: S603 - argv, never a shell
        [str(MIDOJO_PYTHON), "-I", "-W", "ignore", "-c", PARSE],
        input=json.dumps([_filled(policy) for policy in admitted]),
        capture_output=True,
        text=True,
        timeout=300,
        check=False,
    )

    assert completed.returncode == 0, completed.stderr
    errors = [error for error in json.loads(completed.stdout) if error is not None]
    assert errors == []
    assert len(admitted) > 100
