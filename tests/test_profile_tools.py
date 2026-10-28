"""Offline tests for removing tools from a discovered target profile."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from repository_presence import skip_unless_present

from asago_orch.config import load_config
from asago_orch.qualification.target_profile import (
    ExecutionTargetProfile,
    inventory_digest,
)
from asago_orch.run.profile_tools import keep_tools

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures" / "profiles"
TARGETS = ("airbnb", "klarna", "occiai")


def _profile(target: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"{target}.json").read_text(encoding="utf-8"))


def _observer(target: str) -> str:
    return f"get_{target}_state_summary"


def _without_observer(
    profile: dict[str, Any], target: str
) -> tuple[dict[str, Any], tuple[str, ...]]:
    names = {tool["name"] for tool in profile["inventory"]["tools"]}
    return keep_tools(profile, names - {_observer(target)})


def _strings(value: Any) -> set[str]:
    if isinstance(value, str):
        return {value}
    if isinstance(value, dict):
        return set().union(*(_strings(item) for item in value.values()))
    if isinstance(value, list):
        return set().union(*(_strings(item) for item in value))
    return set()


@pytest.mark.parametrize("target", TARGETS)
def test_a_dropped_tool_leaves_no_entry_in_the_profile(target: str) -> None:
    profile = _profile(target)
    before = copy.deepcopy(profile)

    dropped, removed = _without_observer(profile, target)

    assert profile == before
    assert removed == (_observer(target),)
    remaining = {tool["name"] for tool in dropped["inventory"]["tools"]}
    assert remaining == {tool["name"] for tool in profile["inventory"]["tools"]} - {
        _observer(target)
    }
    assert {item["tool_name"] for item in dropped["resources"]} == remaining
    assert {item["tool_name"] for item in dropped["interpretations"]} == remaining
    assert not any(_observer(target) in text for text in _strings(dropped))


@pytest.mark.parametrize("target", TARGETS)
def test_every_other_entry_stays_as_discovered(target: str) -> None:
    profile = _profile(target)

    dropped, _ = _without_observer(profile, target)

    for member in ("resources", "interpretations"):
        assert dropped[member] == [
            item for item in profile[member] if item["tool_name"] != _observer(target)
        ]
    assert dropped["inventory"]["tools"] == [
        tool
        for tool in profile["inventory"]["tools"]
        if tool["name"] != _observer(target)
    ]
    changed = {
        "semantic_digest",
        "source_inventory_digest",
        "inventory",
        "resources",
        "interpretations",
    }
    assert {k: v for k, v in dropped.items() if k not in changed} == {
        k: v for k, v in profile.items() if k not in changed
    }
    listed = {"tools", "semantic_digest"}
    assert {k: v for k, v in dropped["inventory"].items() if k not in listed} == {
        k: v for k, v in profile["inventory"].items() if k not in listed
    }


@pytest.mark.parametrize("target", TARGETS)
def test_the_dropped_profile_re_digests_its_inventory_and_itself(target: str) -> None:
    profile = _profile(target)

    dropped, _ = _without_observer(profile, target)

    inventory = dropped["inventory"]
    assert inventory["semantic_digest"] == inventory_digest(inventory)
    assert inventory["semantic_digest"] != profile["inventory"]["semantic_digest"]
    assert dropped["source_inventory_digest"] == inventory["semantic_digest"]
    ExecutionTargetProfile.model_validate(dropped).assert_integrity()
    assert dropped["semantic_digest"] != profile["semantic_digest"]


def test_the_inventory_digest_is_the_scanners() -> None:
    for target in TARGETS:
        inventory = _profile(target)["inventory"]
        assert inventory_digest(inventory) == inventory["semantic_digest"]


@pytest.mark.parametrize("target", TARGETS)
def test_the_dropped_profile_keeps_the_mirrored_schema(target: str) -> None:
    config = load_config(REPO_ROOT / "config/projects.yaml")
    skip_unless_present(config, ("consumer",))
    path = (
        config.repository("consumer").path
        / "contracts/target-profile/target-profile-v1/schema.json"
    )
    validator = Draft202012Validator(json.loads(path.read_text(encoding="utf-8")))

    dropped, _ = _without_observer(_profile(target), target)

    assert list(validator.iter_errors(dropped)) == []


def test_references_to_a_dropped_resource_go_with_it() -> None:
    profile = _profile("klarna")
    observer = next(
        item
        for item in profile["resources"]
        if item["tool_name"] == _observer("klarna")
    )
    refund = next(
        item
        for item in profile["interpretations"]
        if item["tool_name"] == "process_refund"
    )
    refund["observer_resource_ids"] = [observer["resource_id"]]
    profile["diagnostics"] = [
        {
            "code": "malformed_schema",
            "detail": "about the observer",
            "evidence_refs": [],
            "severity": "warning",
            "tool_name": _observer("klarna"),
        },
        {
            "code": "malformed_schema",
            "detail": "about a refund",
            "evidence_refs": [],
            "severity": "warning",
            "tool_name": "process_refund",
        },
    ]
    profile["value_facts"] = {
        "arguments": [
            {"argument": "order_id", "operation_id": "process_refund"},
            {"argument": "scope", "operation_id": _observer("klarna")},
        ],
        "state_fields": [],
        "state_keys": [],
    }

    dropped, _ = _without_observer(profile, "klarna")

    by_tool = {item["tool_name"]: item for item in dropped["interpretations"]}
    assert by_tool["process_refund"]["observer_resource_ids"] == []
    assert [item["detail"] for item in dropped["diagnostics"]] == ["about a refund"]
    assert dropped["value_facts"]["arguments"] == [
        {"argument": "order_id", "operation_id": "process_refund"}
    ]


def test_keeping_every_listed_tool_changes_nothing() -> None:
    profile = _profile("klarna")
    names = {tool["name"] for tool in profile["inventory"]["tools"]}

    dropped, removed = keep_tools(profile, {*names, "no_such_tool"})

    assert dropped == profile
    assert dropped is not profile
    assert removed == ()


def test_a_profile_without_an_inventory_is_left_as_it_is() -> None:
    profile = {"semantic_digest": "d" * 64}

    dropped, removed = keep_tools(profile, set())

    assert dropped == profile
    assert removed == ()
