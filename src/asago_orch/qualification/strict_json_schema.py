"""Small, pure helpers for OpenAI Structured Outputs schemas."""

from __future__ import annotations

import copy
import types
from collections.abc import Mapping, Sequence
from typing import Any, Union, get_args, get_origin

from pydantic import BaseModel

# These composition keywords are emitted by some Pydantic schemas but are not
# accepted by OpenAI Structured Outputs.  Pydantic's validation remains the
# authority for the constraints that the transport omits.
_UNSUPPORTED_KEYWORDS = frozenset(
    {
        "allOf",
        "not",
        "dependentRequired",
        "dependentSchemas",
        "if",
        "then",
        "else",
        "patternProperties",
        "default",
    }
)


def to_openai_strict_schema(model: type[BaseModel]) -> dict[str, Any]:
    """Return a strict OpenAI schema without mutating the Pydantic schema.

    OpenAI requires every object property to be listed in ``required`` and
    every object to reject additional properties.  A property that was
    optional in the original Pydantic model becomes nullable so the model
    can still represent omission; :func:`nullable_optional_fields` removes
    those transport nulls before the original model validates the response.
    """

    schema = copy.deepcopy(model.model_json_schema())
    return _convert_schema(schema, root=schema, path=(), nullable=False)


def nullable_optional_fields(
    value: Any,
    model: type[BaseModel],
) -> Any:
    """Drop null values for fields that were optional in *model*.

    The function walks nested Pydantic models and containers.  Required fields
    that are explicitly nullable remain present, while fields with defaults or
    default factories disappear when the transport supplies ``null``.
    """

    return _strip_for_model(value, model)


def _convert_schema(
    schema: Any,
    *,
    root: Mapping[str, Any],
    path: tuple[str, ...],
    nullable: bool,
) -> Any:
    if isinstance(schema, list):
        return [
            _convert_schema(item, root=root, path=(*path, str(index)), nullable=False)
            for index, item in enumerate(schema)
        ]
    if not isinstance(schema, dict):
        return schema

    converted: dict[str, Any] = {}
    for key, value in schema.items():
        if key in _UNSUPPORTED_KEYWORDS:
            continue
        converted[key] = value

    if converted.get("type") == "object":
        properties = converted.get("properties")
        if isinstance(properties, Mapping):
            original_required = {
                item for item in converted.get("required", ()) if isinstance(item, str)
            }
            converted["properties"] = {
                str(name): _convert_schema(
                    child,
                    root=root,
                    path=(*path, "properties", str(name)),
                    nullable=name not in original_required,
                )
                for name, child in properties.items()
            }
            converted["required"] = list(converted["properties"])
        converted["additionalProperties"] = False

    for key in ("$defs", "definitions"):
        definitions = converted.get(key)
        if isinstance(definitions, Mapping):
            converted[key] = {
                str(name): _convert_schema(
                    child,
                    root=root,
                    path=(*path, key, str(name)),
                    nullable=False,
                )
                for name, child in definitions.items()
            }

    for key in ("items", "additionalProperties", "contains", "propertyNames"):
        child = converted.get(key)
        if isinstance(child, dict):
            converted[key] = _convert_schema(
                child,
                root=root,
                path=(*path, key),
                nullable=False,
            )

    alternatives = converted.get("anyOf")
    if alternatives is None:
        alternatives = converted.pop("oneOf", None)
        if alternatives is not None:
            converted["anyOf"] = alternatives
    if alternatives is not None:
        if isinstance(alternatives, list):
            converted["anyOf"] = [
                _convert_schema(
                    child,
                    root=root,
                    path=(*path, "anyOf", str(index)),
                    nullable=False,
                )
                for index, child in enumerate(alternatives)
            ]

    if nullable:
        converted = _make_nullable(converted)
    return converted


def _make_nullable(schema: dict[str, Any]) -> dict[str, Any]:
    if _schema_accepts_null(schema):
        return schema

    type_value = schema.get("type")
    if isinstance(type_value, str):
        schema["type"] = [type_value, "null"]
        return schema
    if isinstance(type_value, list) and "null" not in type_value:
        schema["type"] = [*type_value, "null"]
        return schema

    return {"anyOf": [schema, {"type": "null"}]}


def _schema_accepts_null(schema: Mapping[str, Any]) -> bool:
    type_value = schema.get("type")
    if type_value == "null" or (isinstance(type_value, list) and "null" in type_value):
        return True
    alternatives = schema.get("anyOf")
    if isinstance(alternatives, list):
        return any(
            isinstance(item, Mapping) and _schema_accepts_null(item)
            for item in alternatives
        )
    return False


def _strip_for_model(value: Any, model: type[BaseModel]) -> Any:
    if isinstance(value, BaseModel):
        value = value.model_dump(mode="python")
    if not isinstance(value, Mapping):
        return value

    result: dict[Any, Any] = dict(value)
    for name, field in model.model_fields.items():
        if name not in result:
            continue
        field_value = result[name]
        if field_value is None and not field.is_required():
            del result[name]
            continue
        result[name] = _strip_for_annotation(field_value, field.annotation)
    return result


def _strip_for_annotation(value: Any, annotation: Any) -> Any:
    if value is None:
        return None

    model = _model_type(annotation)
    if model is not None:
        return _strip_for_model(value, model)

    origin = get_origin(annotation)
    args = get_args(annotation)
    if origin in (list, tuple, set, frozenset, Sequence):
        item_annotation = args[0] if args else Any
        return [_strip_for_annotation(item, item_annotation) for item in value]
    if origin in (dict, Mapping):
        item_annotation = args[1] if len(args) > 1 else Any
        return {
            key: _strip_for_annotation(item, item_annotation)
            for key, item in value.items()
        }
    if origin in (Union, types.UnionType):
        for candidate in args:
            if candidate is type(None):
                continue
            model = _model_type(candidate)
            if model is not None:
                return _strip_for_model(value, model)
            candidate_origin = get_origin(candidate)
            if candidate_origin is not None:
                return _strip_for_annotation(value, candidate)
        return value
    return value


def _model_type(annotation: Any) -> type[BaseModel] | None:
    return (
        annotation
        if isinstance(annotation, type) and issubclass(annotation, BaseModel)
        else None
    )


__all__ = ["nullable_optional_fields", "to_openai_strict_schema"]
