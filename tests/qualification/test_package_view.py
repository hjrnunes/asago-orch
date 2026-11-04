from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from artifact_package_builder import write_artifact_package

from asago_orch.qualification.package_loader import (
    ArtifactPackageError,
    load_artifact_package,
)
from asago_orch.qualification.package_view import (
    PackageView,
    runtime_contract,
    supplied_fact_values,
)

CANONICAL = {"check": "equals", "evidence_refs": ["e1"], "binding": "order_id"}


def _view(root: Path, **members: Any) -> PackageView:
    encoded = {
        f"{name}.json": value
        if isinstance(value, bytes)
        else json.dumps(value).encode()
        for name, value in members.items()
    }
    return PackageView(load_artifact_package(write_artifact_package(root, encoded)))


def test_absent_members_take_the_runtime_defaults(tmp_path: Path) -> None:
    view = _view(tmp_path / "p", explanation={})

    assert (view.plan, view.stimulus, view.checks, view.inputs) == ({}, {}, {}, {})
    assert (view.setup, view.bindings, view.prerequisites) == ([], [], [])
    assert view.claim_level is None
    assert view.runtime_contract == {}
    assert view.inventory == {}
    assert view.canonical_prerequisites is False
    assert view.supplied_facts == {}


@pytest.mark.parametrize(
    ("plan", "expected"),
    [
        ({"observation_claim": {"claim_level": "reply"}}, "reply"),
        ({"observation_claim": {"claim_level": ""}}, ""),
        ({"observation_claim": "reply"}, None),
        (["reply"], None),
    ],
)
def test_claim_level_is_the_plan_string_or_none(
    tmp_path: Path, plan: Any, expected: str | None
) -> None:
    # A reply claim needs judge.json, so every case carries one.
    assert _view(tmp_path / "p", plan=plan, judge={}).claim_level == expected


def test_a_present_claim_level_that_is_not_a_string_is_a_refusal(
    tmp_path: Path,
) -> None:
    # The view falls back to None only when the level is absent. A present
    # level that is not a string is refused at the loader, so no view reads it.
    with pytest.raises(
        ArtifactPackageError,
        match="^package plan.json observation_claim.claim_level must be a string$",
    ):
        _view(tmp_path / "p", plan={"observation_claim": {"claim_level": 5}}, judge={})


def test_runtime_contract_prefers_inputs_then_plan_then_manifest(
    tmp_path: Path,
) -> None:
    both = _view(
        tmp_path / "p",
        plan={"runtime_contract": {"from": "plan"}},
        inputs={"runtime_contract": {"from": "inputs"}},
    )
    assert both.runtime_contract == {"from": "inputs"}
    plan_only = _view(
        tmp_path / "q",
        plan={"runtime_contract": {"from": "plan"}},
        inputs={"runtime_contract": ["not", "a", "dict"]},
    )
    assert plan_only.runtime_contract == {"from": "plan"}


def test_inventory_and_supplied_facts_come_from_inputs(tmp_path: Path) -> None:
    view = _view(
        tmp_path / "p",
        inputs={
            "inventory": {
                "facts": [
                    {"ref": "facts:a", "value": 1},
                    {"ref": "facts:b"},
                    {"ref": 3, "value": 2},
                ]
            }
        },
    )
    assert view.inventory["facts"][0] == {"ref": "facts:a", "value": 1}
    assert view.supplied_facts == {"facts:a": 1}
    direct = _view(tmp_path / "d", inputs={"facts": {"x": 1}, "inventory": []})
    assert direct.supplied_facts == {"x": 1}
    assert direct.inventory == []


@pytest.mark.parametrize("inputs", [["not", "an", "object"], "text", None, 3])
def test_inputs_that_are_not_an_object_supply_no_facts_or_inventory(
    tmp_path: Path, inputs: Any
) -> None:
    view = _view(tmp_path / "p", inputs=inputs)

    assert view.inventory == {}
    assert view.supplied_facts == {}
    assert supplied_fact_values(inputs) == {}


@pytest.mark.parametrize(
    ("plan", "inputs"),
    [
        ({}, {}),
        ([], []),
        ({"runtime_contract": "no"}, {"runtime_contract": 3}),
    ],
)
def test_runtime_contract_is_the_manifest_capabilities_when_no_member_declares_one(
    plan: Any, inputs: Any
) -> None:
    capabilities = {"setup_permissions": ["create_draft"]}

    assert runtime_contract(plan, inputs, capabilities) is capabilities


@pytest.mark.parametrize(
    ("checks", "prerequisites", "expected"),
    [
        ({"interface": "artifact-authoring-v2"}, [], True),
        ({"interface": "artifact-authoring-v1"}, [CANONICAL], True),
        ({}, [{**CANONICAL, "source": "setup"}], False),
        ([], [], False),
    ],
)
def test_canonical_prerequisites_follow_the_interface_or_the_shape(
    tmp_path: Path, checks: Any, prerequisites: Any, expected: bool
) -> None:
    view = _view(tmp_path / "p", checks=checks, prerequisites=prerequisites)
    assert view.canonical_prerequisites is expected


def test_members_decode_on_first_use_and_stay_cached(tmp_path: Path) -> None:
    view = _view(tmp_path / "p", plan={"a": 1}, setup=b'{"broken": ')

    assert view.plan is view.plan
    with pytest.raises(ArtifactPackageError, match="setup.json"):
        _ = view.setup


def test_decode_all_reads_plan_before_inputs() -> None:
    reads: list[str] = []

    class Recording:
        def json_member(self, name: str, *, default: Any = None) -> Any:
            reads.append(name)
            return {}

    view = PackageView(Recording())

    assert view.decode_all() is view
    assert reads == [
        "plan.json",
        "stimulus.json",
        "setup.json",
        "bindings.json",
        "prerequisites.json",
        "checks.json",
        "inputs.json",
    ]
