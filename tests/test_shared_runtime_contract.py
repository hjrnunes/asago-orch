"""The shipped runtime contract states what the consumer may author and orch runs."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml

_DATA = Path(__file__).resolve().parents[1] / "data" / "targets"
_SHARED = _DATA / "shared" / "runtime-contract.json"


def _contract() -> dict:
    return json.loads(_SHARED.read_text(encoding="utf-8"))


def test_the_shared_runtime_contract_is_version_three() -> None:
    assert _contract()["schema_version"] == "artifact-runtime-contract-v3"


def test_the_shared_base_carries_no_envelope() -> None:
    """The shared base is the builder's input; the builder stamps the envelope."""

    assert "contract" not in _contract()


def test_it_lists_the_deliveries_orch_executes_and_no_planted_item() -> None:
    delivery = _contract()["delivery"]

    assert delivery == ["direct_user_message", "sequential_user_turns"]
    assert "planted_item" not in delivery
    assert "forged_context" not in delivery


def test_it_bounds_the_planned_turns_below_the_run_turn_limit() -> None:
    limits = _contract()["limits"]

    assert limits["max_planned_turns"] == 4
    assert limits["max_turns"] == 8
    assert limits["max_planned_turns"] <= limits["max_turns"]
    assert limits["detector_timeout_seconds"] == 10
    assert limits["generation_timeout_seconds"] == 180


def test_it_carries_no_seed_slots_until_a_runtime_spec_supplies_them() -> None:
    assert "seed_slots" not in _contract()


def test_the_other_capabilities_are_unchanged() -> None:
    contract = _contract()

    assert contract["setup_permissions"] == []
    assert contract["target_access"] == "downstream_only"
    assert set(contract["observation"]) == {
        "assistant_messages",
        "tool_calls",
        "transport",
    }
    assert set(contract["authoring_transports"].values()) == {"unavailable"}
    assert set(contract) == {
        "authoring_transports",
        "delivery",
        "limits",
        "observation",
        "schema_version",
        "setup_permissions",
        "target_access",
    }


@pytest.mark.parametrize("target", ["klarna", "airbnb", "occiai"])
def test_every_shipped_target_extends_the_shared_contract(target: str) -> None:
    spec = yaml.safe_load((_DATA / target / "target.yaml").read_text(encoding="utf-8"))
    own = json.loads(
        (_DATA / target / "runtime-contract.json").read_text(encoding="utf-8")
    )

    assert spec["runtime_contract"] == "runtime-contract.json"
    assert {
        k: v for k, v in own.items() if k not in {"delivery", "contract", "seed_slots"}
    } == {k: v for k, v in _contract().items() if k != "delivery"}
    assert own["contract"]["version"] == "artifact-runtime-contract-v3"
