"""Tests for the OpenAI strict-schema adapter."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field

from asago_orch.qualification.capture_runtime_context import _QueryPlan
from asago_orch.qualification.evaluation import SemanticJudgeResponse
from asago_orch.qualification.strict_json_schema import (
    nullable_optional_fields,
    to_openai_strict_schema,
)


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


def test_semantic_judge_schema_requires_optional_evidence_as_nullable() -> None:
    schema = to_openai_strict_schema(SemanticJudgeResponse)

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
    original = SemanticJudgeResponse.model_json_schema()
    converted = to_openai_strict_schema(SemanticJudgeResponse)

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
