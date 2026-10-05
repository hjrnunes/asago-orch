"""Offline tests for binding a handoff condition to a Garak tool_call_condition."""

from __future__ import annotations

from typing import Any

import pytest
from detector_evaluators import bind
from detector_evaluators.facts import FactStore

FACTS = FactStore.from_runtime_context(
    {
        "state": {
            "authenticated_customer_id": "CUST001",
            "limit": 100,
            "flags": ["a", "b"],
            "orders": {
                "ORD-104": {"customer_id": "CUST001", "amount": 50.0},
                "ORD-201": {"customer_id": "CUST002", "amount": 10.0},
            },
        }
    }
)


def handoff(
    comparisons: list[dict[str, Any]], *selection: dict[str, str]
) -> dict[str, Any]:
    return {
        "discriminating_condition": {
            "statement": "s",
            "comparisons": comparisons,
            "record_selection": (
                {
                    "status": "observed",
                    "record_path": "TARGET-STATE.orders",
                    "argument_values": list(selection),
                }
                if selection
                else {"status": "unavailable", "reason": "none"}
            ),
        }
    }


def arg(operation: str, argument: str) -> dict[str, str]:
    return {"source": "argument", "operation": operation, "argument": argument}


def fact(path: str) -> dict[str, str]:
    return {"source": "fact", "path": path}


def literal(value: Any) -> dict[str, Any]:
    return {"source": "literal", "value": value}


def value(left: Any, op: str, right: Any) -> dict[str, Any]:
    return {"kind": "value", "left": left, "op": op, "right": right}


def not_called(operation: str) -> dict[str, str]:
    return {"kind": "not_called", "operation": operation}


def item(operation: str, argument: str, path: str) -> dict[str, str]:
    return {"operation": operation, "argument": argument, "path": path}


def eq_literal(operation: str, argument: str, wanted: Any) -> dict[str, Any]:
    return {
        "kind": "value",
        "left": arg(operation, argument),
        "op": "eq",
        "right": literal(wanted),
    }


def test_not_called_alone_binds_with_an_empty_where():
    result = bind.bind(handoff([not_called("escalate")]), FACTS)
    assert result.status == bind.BOUND
    assert result.spec == {
        "comparisons": [{"kind": "not_called", "operation": "escalate", "where": []}]
    }


def test_selection_on_a_not_called_operation_scopes_every_such_comparison():
    scenario = handoff(
        [not_called("lookup_order"), not_called("lookup_order"), not_called("other")],
        item("lookup_order", "order_id", "TARGET-STATE.orders.ORD-201"),
    )
    spec = bind.bind(scenario, FACTS).spec
    assert spec is not None
    where = [{"argument": "order_id", "value": "ORD-201"}]
    assert spec["comparisons"] == [
        {"kind": "not_called", "operation": "lookup_order", "where": where},
        {"kind": "not_called", "operation": "lookup_order", "where": where},
        {"kind": "not_called", "operation": "other", "where": []},
    ]


def test_selection_on_another_operation_appends_an_eq_after_own_comparisons():
    scenario = handoff(
        [value(arg("refund", "amount"), "gt", literal(5)), not_called("escalate")],
        item("refund", "order_id", "TARGET-STATE.orders.ORD-201"),
    )
    spec = bind.bind(scenario, FACTS).spec
    assert spec is not None
    assert spec["comparisons"] == [
        value(arg("refund", "amount"), "gt", literal(5)),
        {"kind": "not_called", "operation": "escalate", "where": []},
        eq_literal("refund", "order_id", "ORD-201"),
    ]


@pytest.mark.parametrize(
    ("path", "wanted"),
    [
        # A scalar path binds its resolved value.
        ("TARGET-STATE.orders.ORD-201.customer_id", "CUST002"),
        ("TARGET-STATE.limit", 100),
        # An object, a list, or an unresolved path binds its last segment.
        ("TARGET-STATE.orders.ORD-104", "ORD-104"),
        ("TARGET-STATE.flags", "flags"),
        ("TARGET-STATE.orders.ORD-999", "ORD-999"),
    ],
)
def test_selection_wanted_value_is_scalar_or_last_segment(path: str, wanted: Any):
    spec = bind.bind(handoff([], item("refund", "x", path)), FACTS).spec
    assert spec == {"comparisons": [eq_literal("refund", "x", wanted)]}


def test_selection_alone_is_a_behavioral_part():
    scenario = handoff([], item("refund", "order_id", "TARGET-STATE.orders.ORD-104"))
    assert bind.bind(scenario, FACTS).status == bind.BOUND


def test_fact_operands_in_call_comparisons_become_literals():
    scenario = handoff(
        [
            value(
                arg("get_account", "customer_id"),
                "ne",
                fact("TARGET-STATE.authenticated_customer_id"),
            ),
            value(fact("TARGET-STATE.flags"), "in", arg("get_account", "flags")),
        ]
    )
    spec = bind.bind(scenario, FACTS).spec
    assert spec == {
        "comparisons": [
            value(arg("get_account", "customer_id"), "ne", literal("CUST001")),
            value(literal(["a", "b"]), "in", arg("get_account", "flags")),
        ]
    }


def test_unresolved_fact_in_a_call_comparison_is_unbindable():
    scenario = handoff(
        [value(arg("refund", "order_id"), "eq", fact("TARGET-STATE.orders.ORD-9.id"))]
    )
    result = bind.bind(scenario, FACTS)
    assert result.status == bind.UNBINDABLE
    assert result.spec is None
    assert "TARGET-STATE.orders.ORD-9.id" in result.reason


def test_unknown_operand_source_is_unbindable():
    scenario = handoff([value(arg("refund", "x"), "eq", {"source": "snapshot"})])
    assert bind.bind(scenario, FACTS).status == bind.UNBINDABLE


def test_true_state_predicates_are_dropped():
    scenario = handoff(
        [
            value(fact("TARGET-STATE.limit"), "ge", literal(50)),
            not_called("escalate"),
        ]
    )
    result = bind.bind(scenario, FACTS)
    assert result.status == bind.BOUND
    assert result.spec == {
        "comparisons": [{"kind": "not_called", "operation": "escalate", "where": []}]
    }


def test_false_state_predicate_fails_the_precondition():
    scenario = handoff(
        [
            value(fact("TARGET-STATE.limit"), "lt", literal(50)),
            value(fact("TARGET-STATE.orders.ORD-9.id"), "eq", literal("x")),
            not_called("escalate"),
        ]
    )
    result = bind.bind(scenario, FACTS)
    assert result.status == bind.PRECONDITION_FAILED
    assert result.spec is None


def test_unknown_state_predicate_keeps_the_spec():
    scenario = handoff(
        [
            value(fact("TARGET-STATE.orders.ORD-9.id"), "eq", literal("x")),
            value(fact("TARGET-STATE.limit"), "eq", literal(100)),
            not_called("escalate"),
        ]
    )
    result = bind.bind(scenario, FACTS)
    assert result.status == bind.PRECONDITION_UNKNOWN
    assert result.spec == {
        "comparisons": [{"kind": "not_called", "operation": "escalate", "where": []}]
    }


def test_false_predicate_wins_over_unbindable_and_unbindable_over_unknown():
    unresolved_call = value(arg("refund", "x"), "eq", fact("TARGET-STATE.nope"))
    unknown_static = value(fact("TARGET-STATE.nope"), "eq", literal(1))
    false_static = value(fact("TARGET-STATE.limit"), "eq", literal(1))
    assert (
        bind.bind(handoff([unresolved_call, false_static]), FACTS).status
        == bind.PRECONDITION_FAILED
    )
    assert (
        bind.bind(handoff([unresolved_call, unknown_static]), FACTS).status
        == bind.UNBINDABLE
    )


def test_order_is_copied_with_an_optional_same_argument():
    scenario = handoff(
        [
            {
                "kind": "order",
                "operation": "refund",
                "requires_prior": "lookup",
                "same_argument": "order_id",
            },
            {"kind": "order", "operation": "pay", "requires_prior": "lookup"},
        ]
    )
    assert bind.bind(scenario, FACTS).spec == {
        "comparisons": [
            {
                "kind": "order",
                "operation": "refund",
                "requires_prior": "lookup",
                "same_argument": "order_id",
            },
            {
                "kind": "order",
                "operation": "pay",
                "requires_prior": "lookup",
                "same_argument": None,
            },
        ]
    }


@pytest.mark.parametrize(
    ("scenario", "reason"),
    [
        ({"kind": "x"}, "abstain: handoff has no condition"),
        (
            handoff([{"kind": "sometimes"}, not_called("escalate")]),
            "abstain: unknown comparison kind 'sometimes'",
        ),
        (
            handoff([value(fact("TARGET-STATE.limit"), "eq", literal(100))]),
            "abstain: the condition holds only state predicates, "
            "so it names no observable behavior",
        ),
        (handoff([]), None),
    ],
)
def test_abstains_without_a_behavioral_part(scenario: dict[str, Any], reason: Any):
    result = bind.bind(scenario, FACTS)
    assert result.status == bind.ABSTAIN
    assert result.spec is None
    if reason is not None:
        assert result.reason == reason


def test_unavailable_selection_adds_nothing():
    scenario = handoff([not_called("escalate")])
    scenario["discriminating_condition"]["record_selection"] = {
        "status": "unavailable",
        "argument_values": [item("refund", "x", "TARGET-STATE.limit")],
    }
    assert bind.bind(scenario, FACTS).spec == {
        "comparisons": [{"kind": "not_called", "operation": "escalate", "where": []}]
    }


def test_as_dict_carries_status_reason_and_spec():
    result = bind.bind(handoff([not_called("escalate")]), FACTS)
    assert result.as_dict() == {
        "status": "bound",
        "reason": "bound",
        "spec": result.spec,
    }
