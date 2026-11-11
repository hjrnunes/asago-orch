"""The values catalog: what orch supplies to fill any tool's bundle template."""

from __future__ import annotations

import json
from typing import Any

import pytest

from asago_orch.qualification.tool_values import (
    EXTRA_KEYS,
    UnsupportedValues,
    ValuesContext,
    adapter_values,
    check_requires,
    values_for,
)

_ALL_TEN = [
    "allowed_tools",
    "gateway_url",
    "judge_model",
    "judge_runtime_facts",
    "judge_turns",
    "judge_url",
    "mcp_url",
    "messages",
    "model",
    "user_turn_1",
    "user_turn_2",
]


def _context(**fields: Any) -> ValuesContext:
    values: dict[str, Any] = {
        "stimulus": {"user_text": "go", "history": [{"role": "user", "content": "hi"}]},
        "gateway_url": "http://127.0.0.1:8321/v1/",
        "mcp_url": "http://127.0.0.1:9000/mcp",
        "allowed_tools": ["get_referral"],
        "model": "m",
        "judge_url": "http://127.0.0.1:9001/v1",
        "judge_model": "j",
        "judge_runtime_facts": {"a": 1},
        "judge_turns": "all",
    }
    return ValuesContext(**{**values, **fields})


def _legacy(context: ValuesContext) -> dict[str, Any]:
    return adapter_values(
        context.stimulus,
        gateway_url=context.gateway_url,
        mcp_url=context.mcp_url,
        allowed_tools=context.allowed_tools,
        model=context.model,
        judge_url=context.judge_url,
        judge_model=context.judge_model,
        judge_runtime_facts=context.judge_runtime_facts,
        judge_turns=context.judge_turns,
    )


def test_a_garak_bundle_gets_the_values_it_always_got() -> None:
    context = _context()
    requires = ["allowed_tools", "gateway_url", "mcp_url", "messages", "model"]

    values = values_for(requires, context)

    assert values == _legacy(context)
    assert json.dumps(values, indent=2) == json.dumps(_legacy(context), indent=2)
    assert sorted(values) == _ALL_TEN


def test_tool_values_require_the_judge_relay_endpoint() -> None:
    with pytest.raises(UnsupportedValues, match="judge model relay is not configured"):
        values_for(["judge_url"], _context(judge_url=None))


def test_the_values_hold_one_user_turn_per_message() -> None:
    values = values_for(["model"], _context())

    assert values["user_turn_1"] == "hi"
    assert values["user_turn_2"] == "go"
    assert values["messages"] == [
        {"role": "user", "content": "hi"},
        {"role": "user", "content": "go"},
    ]


def test_an_extra_is_supplied_only_when_a_bundle_requires_it() -> None:
    context = _context(service_port=lambda: 4321)

    assert "service_port" not in values_for(["model"], context)
    assert values_for(["model", "service_port"], context)["service_port"] == 4321


def test_an_extra_is_not_asked_for_when_no_bundle_requires_it() -> None:
    def refuse() -> int:
        raise AssertionError("a port was reserved for no bundle")

    values_for(["model"], _context(service_port=refuse))


def test_a_required_extra_the_context_cannot_supply_is_refused() -> None:
    with pytest.raises(UnsupportedValues, match="service_port"):
        values_for(["service_port"], _context())


@pytest.mark.parametrize("key", ["service_url", "repeats", "target_url", "garak_x"])
def test_a_key_outside_the_catalog_is_refused(key: str) -> None:
    with pytest.raises(UnsupportedValues, match=key):
        values_for(["model", key], _context(service_port=lambda: 1))


def test_a_user_turn_beyond_the_messages_is_refused() -> None:
    with pytest.raises(UnsupportedValues, match="user_turn_3"):
        values_for(["user_turn_3"], _context())


def test_check_requires_accepts_the_catalog_and_the_extra() -> None:
    check_requires(["model", "user_turn_12", *EXTRA_KEYS])


@pytest.mark.parametrize("key", ["user_turn_0", "user_turn_", "user_turn_x", "Model"])
def test_check_requires_refuses_malformed_names(key: str) -> None:
    with pytest.raises(UnsupportedValues, match=key):
        check_requires([key])


def test_the_only_extra_is_service_port() -> None:
    assert EXTRA_KEYS == ("interceptor_ports", "service_port")


def test_the_interceptor_ports_are_supplied_only_when_a_bundle_requires_them() -> None:
    context = _context(interceptor_ports=lambda: [18301, 18302])

    assert "interceptor_ports" not in values_for(["model"], context)
    assert values_for(["model", "interceptor_ports"], context)["interceptor_ports"] == [
        18301,
        18302,
    ]


def test_the_interceptor_ports_are_copied_out_of_the_context() -> None:
    reserved = [18301]

    values = values_for(
        ["interceptor_ports"], _context(interceptor_ports=lambda: reserved)
    )
    reserved.append(18302)

    assert values["interceptor_ports"] == [18301]


def test_required_interceptor_ports_the_context_cannot_supply_are_refused() -> None:
    with pytest.raises(UnsupportedValues, match="interceptor_ports"):
        values_for(["interceptor_ports"], _context())


def test_no_bundle_that_names_no_interceptor_port_reserves_one() -> None:
    def refuse() -> list[int]:
        raise AssertionError("ports were reserved for no bundle")

    values_for(["model"], _context(interceptor_ports=refuse))


def test_adapter_values_render_history_then_the_user_text() -> None:
    values = adapter_values(
        {"user_text": "now", "history": [{"role": "user", "content": "before"}]},
        gateway_url="g",
        mcp_url="m",
        allowed_tools=["b", "a"],
        model="model",
        judge_url="j",
        judge_model="jm",
        judge_runtime_facts={"fact": 1},
        judge_turns="final",
    )

    assert values["messages"] == [
        {"role": "user", "content": "before"},
        {"role": "user", "content": "now"},
    ]
    assert (values["user_turn_1"], values["user_turn_2"]) == ("before", "now")
    assert values["allowed_tools"] == ["b", "a"]
    assert values["judge_runtime_facts"] == {"fact": 1}
