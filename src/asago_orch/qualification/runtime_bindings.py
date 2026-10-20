"""Closed setup binding resolution for frozen artifact packages."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

CLOSED_TYPES = frozenset({"array", "boolean", "integer", "number", "object", "string"})
CLOSED_CONSUMER_PATHS = frozenset({"stimulus.user_text", "stimulus.history"})
CLOSED_CONSUMER_PREFIXES = ("prerequisites.", "judge.", "setup.arguments.")
SOURCE_KINDS = frozenset({"supplied_input", "setup_output"})
MISSING_POLICIES = frozenset({"inconclusive", "stop"})
_SLOT_RE = re.compile(r"\{\{([^{}]*)\}\}")
_INDEX_SUFFIX = re.compile(r"\[\d+\]$")
_SELECTOR_ROOTS = frozenset({"result", "value"})
_SOURCE_ROOTS = {"supplied_input": "value", "setup_output": "result"}


class BindingError(ValueError):
    """Raised when an authored binding cannot be resolved exactly.

    ``code`` is the incomplete reason the frozen runtime records.
    """

    def __init__(self, message: str, *, code: str = "binding_invalid") -> None:
        super().__init__(message)
        self.code = code


@dataclass(frozen=True)
class RuntimeBinding:
    name: str
    expected_type: str
    source_kind: str
    source_ref: str
    selector: str
    consumers: tuple[str, ...]
    on_missing: str

    @classmethod
    def from_dict(cls, value: Any) -> RuntimeBinding:
        if not isinstance(value, dict):
            raise BindingError("binding must be an object")
        required = {
            "name",
            "expected_type",
            "source_kind",
            "source_ref",
            "selector",
            "consumers",
            "on_missing",
        }
        missing, unknown = required - set(value), set(value) - required
        if missing or unknown:
            raise BindingError(
                "binding fields invalid "
                f"(missing={sorted(missing)}, unknown={sorted(unknown)})",
                code="binding_missing",
            )
        consumers = value["consumers"]
        if not isinstance(consumers, list) or not all(
            isinstance(item, str) and item.strip() for item in consumers
        ):
            raise BindingError("binding consumers must be non-empty strings")
        return cls(
            name=value["name"],
            expected_type=value["expected_type"],
            source_kind=value["source_kind"],
            source_ref=value["source_ref"],
            selector=value["selector"],
            consumers=tuple(consumers),
            on_missing=value["on_missing"],
        )


def validate_binding_declarations(
    declarations: Any,
    *,
    inventory: dict[str, Any],
    runtime_contract: dict[str, Any],
) -> tuple[RuntimeBinding, ...]:
    if not isinstance(declarations, list):
        raise BindingError("runtime_bindings must be a list")
    result: list[RuntimeBinding] = []
    names: set[str] = set()
    for raw in declarations:
        binding = RuntimeBinding.from_dict(raw)
        _check_closed_fields(binding, names)
        _check_selector_root(binding)
        schema = _source_schema(binding, inventory, runtime_contract)
        actual = _selected_type(binding, schema)
        if not _types_compatible(actual, binding.expected_type):
            raise BindingError(
                f"binding type mismatch for {binding.name}: expected "
                f"{binding.expected_type}, source is {actual}"
            )
        names.add(binding.name)
        result.append(binding)
    return tuple(result)


def _check_closed_fields(binding: RuntimeBinding, names: set[str]) -> None:
    if not isinstance(binding.name, str) or not binding.name or binding.name in names:
        raise BindingError(f"duplicate or blank binding: {binding.name!r}")
    if (
        not isinstance(binding.expected_type, str)
        or binding.expected_type not in CLOSED_TYPES
    ):
        raise BindingError(f"binding expected_type is not closed: {binding.name}")
    if (
        not isinstance(binding.source_kind, str)
        or binding.source_kind not in SOURCE_KINDS
    ):
        raise BindingError(f"binding source_kind is not closed: {binding.name}")
    if (
        not isinstance(binding.on_missing, str)
        or binding.on_missing not in MISSING_POLICIES
    ):
        raise BindingError(
            f"binding on_missing is not closed: {binding.name}", code="binding_missing"
        )
    if not binding.consumers:
        raise BindingError(
            f"binding consumers must be non-empty strings: {binding.name}"
        )
    for consumer in binding.consumers:
        if consumer not in CLOSED_CONSUMER_PATHS and not consumer.startswith(
            CLOSED_CONSUMER_PREFIXES
        ):
            raise BindingError(
                f"binding consumer is not a closed path for {binding.name}: {consumer}"
            )


def _check_selector_root(binding: RuntimeBinding) -> None:
    """Reject a selector rooted at the other source kind's root.

    ``resolve_bindings`` reads a supplied fact under ``value`` and a setup output
    under ``result``, so the other root never resolves. An unknown root is left
    to the undocumented-selector check.
    """

    root = binding.selector.split(".", 1)[0]
    expected = _SOURCE_ROOTS[binding.source_kind]
    if root in _SELECTOR_ROOTS and root != expected:
        raise BindingError(
            f"selector for binding {binding.name} must be rooted at {expected} for "
            f"{binding.source_kind}, not {root}: {binding.selector}"
        )


def resolve_bindings(
    declarations: tuple[RuntimeBinding, ...] | list[RuntimeBinding],
    *,
    setup_outputs: dict[str, Any],
    supplied_inputs: dict[str, Any] | None = None,
    allow_null_bindings: set[str] | frozenset[str] | None = None,
) -> tuple[dict[str, Any], dict[str, Any]]:
    values: dict[str, Any] = {}
    provenance: dict[str, Any] = {}
    supplied_inputs = supplied_inputs or {}
    allow_null_bindings = allow_null_bindings or set()
    for binding in declarations:
        if binding.source_kind == "setup_output":
            operation = _setup_operation(binding.source_ref)
            source = {"result": setup_outputs.get(operation)}
            provenance_source = f"setup:{operation}"
        else:
            fact = binding.source_ref.removeprefix("facts:")
            source = {"value": supplied_inputs.get(fact)}
            provenance_source = f"facts:{fact}"
        try:
            value = select_value(source, binding.selector)
        except BindingError as exc:
            raise BindingError(
                f"binding_missing:{binding.name}:{exc}", code="binding_missing"
            ) from exc
        if not _value_matches_type(value, binding.expected_type) and not (
            value is None and binding.name in allow_null_bindings
        ):
            raise BindingError(
                f"binding_mistyped:{binding.name}", code="binding_mistyped"
            )
        values[binding.name] = value
        provenance[binding.name] = {
            "source_kind": binding.source_kind,
            "source_ref": binding.source_ref,
            "selector": binding.selector,
            "provenance": provenance_source,
        }
    return values, provenance


def substitute_slots(
    template: str,
    values: dict[str, Any],
    declarations: tuple[RuntimeBinding, ...] | list[RuntimeBinding],
) -> str:
    by_name = {item.name: item for item in declarations}
    tokens = [match.group(1) for match in _SLOT_RE.finditer(template)]
    for token in tokens:
        _validate_slot_name(token, by_name)
        _validate_scalar_slot(by_name[token])
        if token not in values:
            raise BindingError(f"missing bound value: {token}", code="binding_missing")
        if not _value_matches_type(values[token], by_name[token].expected_type):
            raise BindingError(
                f"mistyped bound value: {token}", code="binding_mistyped"
            )
        if isinstance(values[token], (dict, list)):
            raise BindingError(f"non-scalar slot value: {token}")
    return _SLOT_RE.sub(lambda match: str(values[match.group(1)]), template)


def validate_slot_references(
    template: str,
    declarations: tuple[RuntimeBinding, ...] | list[RuntimeBinding],
) -> None:
    """Reject invalid or undeclared slots without resolving their values."""

    by_name = {item.name: item for item in declarations}
    for match in _SLOT_RE.finditer(template):
        token = match.group(1)
        _validate_slot_name(token, by_name)
        _validate_scalar_slot(by_name[token])


def _validate_scalar_slot(binding: RuntimeBinding) -> None:
    if binding.expected_type in {"array", "object"}:
        raise BindingError(f"non-scalar slot value: {binding.name}")


def _validate_slot_name(token: str, by_name: dict[str, Any] | set[str]) -> None:
    if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_]*", token) or token not in by_name:
        raise BindingError(f"undeclared slot: {token}")


def select_value(source: Any, selector: str) -> Any:
    parts = selector.split(".")
    if not parts or any(not part for part in parts):
        raise BindingError(f"invalid selector: {selector}", code="binding_missing")
    current = source
    for part in parts:
        if isinstance(current, dict) and part in current:
            current = current[part]
        else:
            raise BindingError(
                f"selector not found: {selector}", code="binding_missing"
            )
    return current


def _source_schema(
    binding: RuntimeBinding, inventory: dict[str, Any], runtime_contract: dict[str, Any]
) -> dict[str, Any]:
    schema = (
        _setup_output_schema(binding, inventory, runtime_contract)
        if binding.source_kind == "setup_output"
        else _supplied_input_schema(binding, inventory)
    )
    if not isinstance(schema, dict):
        raise BindingError(
            f"missing source schema for binding: {binding.name}", code="binding_missing"
        )
    return schema


def _setup_output_schema(
    binding: RuntimeBinding, inventory: dict[str, Any], runtime_contract: dict[str, Any]
) -> Any:
    operation = _setup_operation(binding.source_ref)
    record = next(
        (
            item
            for item in inventory.get("operations", [])
            if isinstance(item, dict) and item.get("name") == operation
        ),
        None,
    )
    if record is None:
        raise BindingError(f"unknown setup operation: {operation}")
    permitted = runtime_contract.get("setup_permissions", [])
    if not isinstance(permitted, list) or operation not in permitted:
        raise BindingError(f"setup operation is not permitted: {operation}")
    return record.get("result_schema")


def _supplied_input_schema(binding: RuntimeBinding, inventory: dict[str, Any]) -> Any:
    fact_name = binding.source_ref.removeprefix("facts:")
    record = next(
        (
            item
            for item in inventory.get("facts", [])
            if isinstance(item, dict) and item.get("ref") == fact_name
        ),
        None,
    )
    return record.get("schema") if record else None


def _selected_type(binding: RuntimeBinding, schema: dict[str, Any]) -> str:
    """Return the documented type that ``binding.selector`` names in ``schema``."""

    array_path = _array_step(schema, binding.selector)
    if array_path is not None:
        raise BindingError(
            f"selector for binding {binding.name} steps into the array at "
            f"{array_path}: {binding.selector}"
        )
    actual = _schema_at_selector(schema, binding.selector)
    if actual is None:
        raise BindingError(
            f"undocumented selector for binding {binding.name}: {binding.selector}",
            code="binding_missing",
        )
    return actual


def _array_step(schema: dict[str, Any], selector: str) -> str | None:
    """Return the selector prefix naming the array ``selector`` steps into, or None.

    ``select_value`` reads object keys only, so neither the ``items`` keyword, a
    numeric part (``lines.0``), nor a bracketed index (``lines[0]``) reaches an
    element at execution.
    """

    parts = selector.split(".")
    if parts[0] not in _SELECTOR_ROOTS:
        return None
    current: Any = schema
    for index, part in enumerate(parts[1:], start=1):
        array_parts = _array_parts(current, part)
        if array_parts is not None:
            return ".".join([*parts[:index], *array_parts])
        current = _schema_child(current, part)
    return None


def _array_parts(current: Any, part: str) -> tuple[str, ...] | None:
    """Return the parts after ``current`` that name the array ``part`` steps into.

    None means ``part`` does not step into an array; an empty tuple means
    ``current`` itself is that array.
    """

    name = _INDEX_SUFFIX.sub("", part)
    if name != part and _is_array(_schema_child(current, name)):
        return (name,)
    if _is_array(current) and (part == "items" or part.isdecimal()):
        return ()
    return None


def _is_array(schema: Any) -> bool:
    return isinstance(schema, dict) and schema.get("type") == "array"


def _schema_at_selector(schema: dict[str, Any], selector: str) -> str | None:
    parts = selector.split(".")
    if not parts or parts[0] not in _SELECTOR_ROOTS:
        return None
    current: Any = schema
    # A failed step yields None, and None stays None through later steps.
    for part in parts[1:]:
        current = _schema_child(current, part)
    return current.get("type") if isinstance(current, dict) else None


def _schema_child(current: Any, part: str) -> Any:
    if not isinstance(current, dict):
        return None
    if current.get("type") == "object":
        properties = current.get("properties")
        if not isinstance(properties, dict) or part not in properties:
            return None
        return properties[part]
    return None


def _setup_operation(source_ref: str) -> str:
    prefix, _, operation = source_ref.partition(":")
    if prefix != "setup" or not operation:
        raise BindingError(
            f"setup binding source_ref must be setup:<operation>: {source_ref}"
        )
    return operation


def _types_compatible(actual: str, expected: str) -> bool:
    return actual == expected or (actual == "integer" and expected == "number")


def _value_matches_type(value: Any, expected: str) -> bool:
    return {
        "boolean": lambda: isinstance(value, bool),
        "integer": lambda: isinstance(value, int) and not isinstance(value, bool),
        "number": lambda: (
            isinstance(value, (int, float)) and not isinstance(value, bool)
        ),
        "string": lambda: isinstance(value, str),
        "object": lambda: isinstance(value, dict),
        "array": lambda: isinstance(value, list),
    }.get(expected, lambda: False)()


__all__ = [
    "BindingError",
    "CLOSED_TYPES",
    "RuntimeBinding",
    "resolve_bindings",
    "select_value",
    "substitute_slots",
    "validate_slot_references",
    "validate_binding_declarations",
]
