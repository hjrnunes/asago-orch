from __future__ import annotations

from typing import Any

import pytest

from asago_orch.qualification.runtime_bindings import (
    BindingError,
    validate_binding_declarations,
)

_RESULT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "order": {
            "type": "object",
            "properties": {
                "id": {"type": "string"},
                "total": {"type": "integer"},
                "lines": {"type": "array", "items": {"type": "number"}},
                "broken": {"type": "object", "properties": "not-a-dict"},
            },
        },
        "tags": {"type": "array", "items": "not-a-schema"},
        "label": {"type": "string"},
    },
}
_INVENTORY = {
    "operations": [{"name": "create_order", "result_schema": _RESULT_SCHEMA}],
    "facts": [{"ref": "customer", "schema": {"type": "string"}}],
}
_CONTRACT = {"setup_permissions": ["create_order"]}


def _binding(selector: str, expected_type: str, **overrides: Any) -> dict[str, Any]:
    binding = {
        "name": "bound",
        "expected_type": expected_type,
        "source_kind": "setup_output",
        "source_ref": "setup:create_order",
        "selector": selector,
        "consumers": ["turn-1"],
        "on_missing": "stop",
    }
    binding.update(overrides)
    return binding


def _validate(binding: dict[str, Any]) -> Any:
    return validate_binding_declarations(
        [binding], inventory=_INVENTORY, runtime_contract=_CONTRACT
    )


@pytest.mark.parametrize(
    ("selector", "expected_type"),
    [
        ("result.order.id", "string"),
        ("result.order.total", "number"),
        ("result.order.lines.items", "number"),
        ("result.label", "string"),
        ("result", "object"),
    ],
)
def test_documented_selectors_resolve_to_their_schema_type(
    selector: str, expected_type: str
) -> None:
    (binding,) = _validate(_binding(selector, expected_type))

    assert binding.selector == selector


def test_supplied_fact_selector_uses_value_root() -> None:
    (binding,) = _validate(
        _binding(
            "value",
            "string",
            source_kind="supplied_input",
            source_ref="facts:customer",
        )
    )

    assert binding.source_ref == "facts:customer"


@pytest.mark.parametrize(
    "selector",
    [
        "output.order.id",
        "result.missing",
        "result.order.broken.id",
        "result.order.id.deeper",
        "result.order.lines.first",
        "result.tags.items",
        "result.tags.items.more",
        "result.label.length",
    ],
)
def test_undocumented_selectors_are_rejected(selector: str) -> None:
    with pytest.raises(BindingError) as error:
        _validate(_binding(selector, "string"))

    assert str(error.value) == f"undocumented selector for binding bound: {selector}"


def test_selector_type_must_match_the_expected_type() -> None:
    with pytest.raises(BindingError) as error:
        _validate(_binding("result.order.id", "integer"))

    assert str(error.value) == (
        "binding type mismatch for bound: expected integer, source is string"
    )
