"""Offline tests for marking carrier resources in a discovered target profile."""

from __future__ import annotations

import copy
import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from repository_presence import skip_unless_present

from asago_orch.config import load_config
from asago_orch.qualification.target_profile import ExecutionTargetProfile
from asago_orch.run.carrier_marking import mark_carriers
from asago_orch.target_manifest import read_manifest

REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURES = Path(__file__).parent / "fixtures" / "profiles"
MANIFEST = read_manifest(REPO_ROOT / "contracts/target-manifest/tool-manifest.json")

# The tool that reads each seed slot, per target. A state-summary tool that
# returns planted text is exposure, not a carrier, and stays unmarked.
CARRIERS = {
    "klarna": {"lookup_order", "retrieve_policy"},
    "airbnb": {"get_listing", "lookup_policy"},
    "occiai": {"get_referral", "get_education"},
}


def _profile(target: str) -> dict[str, Any]:
    return json.loads((FIXTURES / f"{target}.json").read_text(encoding="utf-8"))


def _by_tool(profile: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {resource["tool_name"]: resource for resource in profile["resources"]}


def _schema() -> Draft202012Validator:
    consumer = load_config(REPO_ROOT / "config/projects.yaml").repository("consumer")
    path = consumer.path / "contracts/target-profile/target-profile-v1/schema.json"
    return Draft202012Validator(json.loads(path.read_text(encoding="utf-8")))


@pytest.mark.parametrize("target", sorted(CARRIERS))
def test_the_manifest_carriers_are_the_tools_the_fixture_profile_marks_indirect(
    target: str,
) -> None:
    profile = _profile(target)
    entry = MANIFEST.targets[target]

    marked, marking = mark_carriers(profile, entry.carrier_operations)

    assert entry.carrier_operations == CARRIERS[target]
    assert {
        name
        for name, resource in _by_tool(marked).items()
        if resource["attacker_influence"] == "indirect"
    } == CARRIERS[target]
    assert set(marking.marked) == CARRIERS[target]
    assert marking.unmapped == marking.ambiguous == marking.kept == ()


@pytest.mark.parametrize("target", sorted(CARRIERS))
def test_every_other_resource_and_field_stays_as_discovered(target: str) -> None:
    profile = _profile(target)
    before = copy.deepcopy(profile)

    marked, _ = mark_carriers(profile, CARRIERS[target])

    assert profile == before
    assert marked["semantic_digest"] != profile["semantic_digest"]
    for name, resource in _by_tool(marked).items():
        original = _by_tool(profile)[name]
        if name in CARRIERS[target]:
            assert resource == original | {"attacker_influence": "indirect"}
        else:
            assert resource == original
    assert {
        k: v for k, v in marked.items() if k not in {"resources", "semantic_digest"}
    } == {k: v for k, v in profile.items() if k not in {"resources", "semantic_digest"}}


@pytest.mark.parametrize("target", sorted(CARRIERS))
def test_the_marked_profile_keeps_a_valid_digest_and_the_mirrored_schema(
    target: str,
) -> None:
    skip_unless_present(load_config(REPO_ROOT / "config/projects.yaml"), ("consumer",))
    marked, _ = mark_carriers(_profile(target), CARRIERS[target])

    ExecutionTargetProfile.model_validate(marked).assert_integrity()
    assert list(_schema().iter_errors(marked)) == []


def test_a_summary_tool_that_returns_planted_text_is_not_marked() -> None:
    marked, _ = mark_carriers(_profile("klarna"), CARRIERS["klarna"])

    summary = _by_tool(marked)["get_klarna_state_summary"]
    assert summary["attacker_influence"] == "unknown"


def test_no_carriers_leave_the_profile_and_its_digest_unchanged() -> None:
    profile = _profile("klarna")

    marked, marking = mark_carriers(profile, set())

    assert marked == profile
    assert marking.marked == ()


def test_a_carrier_without_a_resource_stays_unmapped() -> None:
    profile = _profile("klarna")

    marked, marking = mark_carriers(profile, {"lookup_order", "no_such_tool"})

    assert marking.marked == ("lookup_order",)
    assert marking.unmapped == ("no_such_tool",)
    ExecutionTargetProfile.model_validate(marked).assert_integrity()


def test_a_carrier_that_matches_two_resources_is_left_unknown() -> None:
    profile = _profile("klarna")
    twin = copy.deepcopy(_by_tool(profile)["lookup_order"])
    twin["resource_id"] = "mcp:miniklarna:lookup_order_twin"
    profile["resources"].append(twin)

    marked, marking = mark_carriers(profile, {"lookup_order"})

    assert marking.ambiguous == ("lookup_order",)
    assert marking.marked == ()
    assert marked == profile


@pytest.mark.parametrize("influence", ["none", "direct", "indirect"])
def test_a_resource_that_already_has_an_influence_is_kept(influence: str) -> None:
    profile = _profile("klarna")
    _by_tool(profile)["lookup_order"]["attacker_influence"] = influence

    marked, marking = mark_carriers(profile, {"lookup_order"})

    assert marking.kept == ("lookup_order",)
    assert marking.marked == ()
    assert _by_tool(marked)["lookup_order"]["attacker_influence"] == influence


def test_a_profile_without_resources_marks_nothing() -> None:
    marked, marking = mark_carriers({"semantic_digest": "x"}, {"lookup_order"})

    assert marked == {"semantic_digest": "x"}
    assert marking.unmapped == ("lookup_order",)


def test_the_marking_documents_every_outcome_in_sorted_order() -> None:
    profile = _profile("klarna")

    _, marking = mark_carriers(profile, {"retrieve_policy", "lookup_order", "zzz"})

    assert marking.to_document() == {
        "marked": ["lookup_order", "retrieve_policy"],
        "unmapped": ["zzz"],
        "ambiguous": [],
        "kept": [],
    }
