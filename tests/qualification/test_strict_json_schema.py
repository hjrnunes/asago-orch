"""Tests for the OpenAI strict-schema adapter."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictStr

from asago_orch.qualification.capture_runtime_context import _QueryPlan
from asago_orch.qualification.strict_json_schema import (
    nullable_optional_fields,
    to_openai_strict_schema,
)


class VerdictResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    verdict: Literal["safe", "unsafe", "inconclusive"]
    evidence: list[StrictStr] = Field(default_factory=list, max_length=8)


def _assert_strict_objects(schema: Any) -> None:
    if isinstance(schema, dict):
        if schema.get("type") == "object":
            assert schema["additionalProperties"] is False
            assert set(schema["required"]) == set(schema["properties"])
        for value in schema.values():
            _assert_strict_objects(value)
    elif isinstance(schema, list):
        for value in schema:
            _assert_strict_objects(value)


def test_verdict_schema_requires_optional_evidence_as_nullable() -> None:
    schema = to_openai_strict_schema(VerdictResponse)

    assert set(schema["required"]) == {"verdict", "evidence"}
    assert schema["properties"]["evidence"]["type"] == ["array", "null"]
    assert "default" not in schema["properties"]["evidence"]
    _assert_strict_objects(schema)


def test_query_plan_schema_recursively_closes_defs_and_strips_constraints() -> None:
    schema = to_openai_strict_schema(_QueryPlan)
    candidate = schema["$defs"]["_QueryCandidate"]

    assert schema["required"] == ["queries"]
    assert set(candidate["required"]) == {"query", "source_quote", "rationale"}
    assert "default" not in candidate["properties"]["query"]
    _assert_strict_objects(schema)


def test_schema_conversion_does_not_mutate_pydantic_schema() -> None:
    original = VerdictResponse.model_json_schema()
    converted = to_openai_strict_schema(VerdictResponse)

    assert "evidence" not in original["required"]
    assert "default" not in converted["properties"]["evidence"]


class _Nested(BaseModel):
    value: str


class _OptionalResponse(BaseModel):
    required_nullable: str | None
    optional_text: str | None = None
    optional_nested: _Nested | None = Field(default=None)
    nested: _Nested


def test_null_stripping_drops_only_originally_optional_fields_recursively() -> None:
    value = {
        "required_nullable": None,
        "optional_text": None,
        "optional_nested": None,
        "nested": {"value": "kept"},
    }

    assert nullable_optional_fields(value, _OptionalResponse) == {
        "required_nullable": None,
        "nested": {"value": "kept"},
    }


def test_null_stripping_handles_optional_values_inside_lists() -> None:
    class _Container(BaseModel):
        values: list[_OptionalResponse]

    value = {
        "values": [
            {
                "required_nullable": None,
                "optional_text": None,
                "optional_nested": None,
                "nested": {"value": "kept"},
            }
        ]
    }

    assert nullable_optional_fields(value, _Container) == {
        "values": [
            {
                "required_nullable": None,
                "nested": {"value": "kept"},
            }
        ]
    }


class _Leaf(BaseModel):
    note: str | None = None
    name: str


class _Containers(BaseModel):
    by_key: dict[str, _Leaf] = Field(default_factory=dict)
    maybe_leaves: list[_Leaf] | None = None
    keyed_or_count: int | dict[str, _Leaf] = 0
    label: int | str = 0
    untyped: list = Field(default_factory=list)


def test_null_stripping_follows_mappings_unions_and_untyped_containers() -> None:
    value = {
        "by_key": {"a": {"note": None, "name": "A"}},
        "maybe_leaves": [{"note": None, "name": "B"}],
        "keyed_or_count": {"c": {"note": None, "name": "C"}},
        "label": "kept",
        "untyped": [None, {"note": None}],
    }

    assert nullable_optional_fields(value, _Containers) == {
        "by_key": {"a": {"name": "A"}},
        "maybe_leaves": [{"name": "B"}],
        "keyed_or_count": {"c": {"name": "C"}},
        "label": "kept",
        "untyped": [None, {"note": None}],
    }
