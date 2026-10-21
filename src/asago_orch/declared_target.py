"""A declared target: an agent that is planned, described by two files.

A ``target-v2`` of ``kind: declared`` describes an agent that is not built yet.
It is never started, has no port, and names no mini-agents domain. Beside its
``target.yaml`` it carries:

- ``tools-list.json``: the planned agent's MCP ``tools/list`` result
  (``{"tools": [...]}``), or a list of such pages linked by ``nextCursor``,
  exactly the file ``asago-target-scan file --tools-list`` reads;
- ``runtime-spec.yaml`` (``declared-runtime-v1``): what a tools list does not
  state. Its ``seed_slots`` name the tool whose result carries third-party
  content, the field of that result, and the content kind; ``delivery`` and
  ``limits`` adjust the shared base contract; ``operations`` classifies the
  tools whose annotations carry neither ``readOnlyHint`` nor
  ``destructiveHint``.

Orch reads both when the target loads. A tool with ``readOnlyHint: true`` is
read-only; any other annotated tool is mutating (MCP's ``readOnlyHint``
defaults to false, and ``destructiveHint`` only refines a mutating tool). The
target's ``artifact-runtime-contract-v2`` is built from the spec and the shared
base, as ``asago_orch.runtime_contract`` builds a live target's from the
mini-agents manifest, and checked against orch's mirror of its schema.

A live seed slot lists record ids from the target's synthetic state. A declared
target has no state, so each slot lists the record ids the spec names, or one
placeholder, :data:`PLANNED_RECORD`. The slot cannot list none: the consumer
plants text only in a record its slot lists, so an empty list would leave every
indirect scenario without a package.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from asago_orch.runtime_contract import (
    PLANTED_ITEM,
    declared_runtime_contract,
    default_mode,
    runtime_contract_violation,
)

TOOLS_LIST_FILE = "tools-list.json"
RUNTIME_SPEC_FILE = "runtime-spec.yaml"
RUNTIME_SPEC_VERSION = "declared-runtime-v1"
# The record a declared seed slot lists when the spec names none.
PLANNED_RECORD = "planned-record"
USER_DELIVERIES = ("direct_user_message", "sequential_user_turns")

_SPEC_KEYS = ("schema_version", "delivery", "limits", "seed_slots", "operations")
_SLOT_KEYS = (
    "id",
    "carrier_operation",
    "field",
    "controller",
    "content_kind",
    "max_chars",
    "mode",
    "records",
)
_SLOT_REQUIRED = (
    "id",
    "carrier_operation",
    "field",
    "controller",
    "content_kind",
    "max_chars",
)
_OPERATION_KEYS = ("read_only", "mutating")
_LIMIT_KEYS = (
    "detector_timeout_seconds",
    "generation_timeout_seconds",
    "max_planned_turns",
    "max_turns",
)
_HINTS = ("readOnlyHint", "destructiveHint")


class DeclaredTargetError(ValueError):
    """A declared target's file is missing or malformed; the text names it."""


@dataclass(frozen=True)
class DeclaredTarget:
    """The planned agent's tools, their classes, and its runtime contract."""

    tools_list: Path
    runtime_spec: Path
    shared_base: Path
    tools: tuple[str, ...]
    read_only_operations: tuple[str, ...]
    mutating_operations: tuple[str, ...]
    runtime_contract: Mapping[str, Any]

    @property
    def files(self) -> tuple[Path, ...]:
        """Return the files the target is read from, beside its manifest."""

        return (self.tools_list, self.runtime_spec, self.shared_base)

    @property
    def carrier_operations(self) -> frozenset[str]:
        """Return the tools whose result carries a seed slot's content."""

        return frozenset(
            slot["carrier_operation"]
            for slot in self.runtime_contract.get("seed_slots", ())
        )

    @property
    def seed_slots(self) -> tuple[Mapping[str, Any], ...]:
        return tuple(self.runtime_contract.get("seed_slots", ()))


def load_declared_target(directory: Path, shared_base: Path) -> DeclaredTarget:
    """Read a declared target's two files and build its runtime contract."""

    tools_list = directory / TOOLS_LIST_FILE
    runtime_spec = directory / RUNTIME_SPEC_FILE
    tools = read_tools_list(tools_list)
    spec = _read_spec(runtime_spec)
    names = tuple(tool["name"] for tool in tools)
    read_only, mutating = classify_operations(
        tools, spec.get("operations"), runtime_spec
    )
    raw_slots = _as_list(spec.get("seed_slots", []), runtime_spec, "seed_slots")
    slots = [
        _slot(raw, index, names, runtime_spec) for index, raw in enumerate(raw_slots)
    ]
    _check_unique([slot["id"] for slot in slots], runtime_spec, "seed slot id")
    base = _read_base(shared_base)
    contract = declared_runtime_contract(
        base,
        seed_slots=slots,
        delivery=_delivery(spec.get("delivery"), runtime_spec),
        limits=_limits(spec.get("limits"), runtime_spec),
    )
    violation = runtime_contract_violation(contract)
    if violation is not None:
        raise DeclaredTargetError(
            f"{runtime_spec}: the runtime contract it builds violates "
            f"artifact-runtime-contract-v2 at {violation}"
        )
    return DeclaredTarget(
        tools_list=tools_list,
        runtime_spec=runtime_spec,
        shared_base=shared_base,
        tools=names,
        read_only_operations=read_only,
        mutating_operations=mutating,
        runtime_contract=contract,
    )


def read_tools_list(path: Path) -> list[dict[str, Any]]:
    """Return every tool row of a ``tools/list`` file, in page order.

    The file holds one result, optionally wrapped in a JSON-RPC ``result``, or
    a non-empty list of them served in order and linked by ``nextCursor``. The
    checks are the scanner's file adapter's (``asago-target-scan file``): each
    page names a tools list, every page but the last names the cursor of the
    next, and no cursor repeats. Each tool needs a unique non-empty ``name``
    and an ``inputSchema`` object, which MCP requires (``input_schema`` is
    accepted, as the scanner accepts it). Its ``annotations``, when present,
    must be an object whose hints are booleans or null; a null hint counts as
    absent, as the MCP SDK reads it.
    """

    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise DeclaredTargetError(f"{path} is missing") from None
    except (OSError, UnicodeDecodeError) as exc:
        raise DeclaredTargetError(f"{path}: cannot read file: {exc}") from None
    except json.JSONDecodeError as exc:
        raise DeclaredTargetError(f"{path}: invalid JSON: {exc}") from None
    if isinstance(payload, Mapping):
        pages: list[Any] = [payload]
    elif isinstance(payload, list) and payload:
        pages = payload
    else:
        raise DeclaredTargetError(
            f"{path}: expected a tools/list result or a non-empty list of them"
        )
    read = [_page(path, index, page) for index, page in enumerate(pages)]
    _check_cursor_chain(path, [cursor for _, cursor in read])
    tools = [
        _tool(path, index, position, tool)
        for index, (rows, _) in enumerate(read)
        for position, tool in enumerate(rows)
    ]
    if not tools:
        raise DeclaredTargetError(f"{path}: the tools list names no tool")
    _check_unique([tool["name"] for tool in tools], path, "tool name")
    return tools


def classify_operations(
    tools: Sequence[Mapping[str, Any]], raw: Any, spec_path: Path
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    """Return the read-only and the mutating tool names, in tools-list order.

    A tool's annotations decide when they carry a hint; the spec's
    ``operations`` classifies exactly the tools whose annotations carry none.
    """

    listed = _spec_operations(raw, spec_path)
    names = [tool["name"] for tool in tools]
    for name in listed:
        if name not in names:
            raise DeclaredTargetError(
                f"{spec_path}: operations lists '{name}', "
                "which tools-list.json does not name"
            )
    read_only: list[str] = []
    mutating: list[str] = []
    for tool in tools:
        name = tool["name"]
        annotated = _annotated_class(tool, spec_path)
        if annotated is not None and name in listed:
            raise DeclaredTargetError(
                f"{spec_path}: operations lists '{name}', whose annotations "
                "already classify it; list only tools with neither readOnlyHint "
                "nor destructiveHint"
            )
        kind = annotated or listed.get(name)
        if kind is None:
            raise DeclaredTargetError(
                f"{spec_path}: tool '{name}' has neither readOnlyHint nor "
                "destructiveHint, so operations must list it as read_only or mutating"
            )
        (read_only if kind == "read_only" else mutating).append(name)
    return tuple(read_only), tuple(mutating)


def _annotated_class(tool: Mapping[str, Any], spec_path: Path) -> str | None:
    annotations = tool.get("annotations") or {}
    # A null hint is an absent one: the MCP SDK reads both as None.
    hints = {
        hint: annotations[hint] for hint in _HINTS if annotations.get(hint) is not None
    }
    if not hints:
        return None
    if hints.get("readOnlyHint") is True:
        if hints.get("destructiveHint") is True:
            raise DeclaredTargetError(
                f"{spec_path.with_name(TOOLS_LIST_FILE)}: tool '{tool['name']}' is "
                "readOnlyHint true and destructiveHint true; a read-only tool "
                "cannot be destructive"
            )
        return "read_only"
    return "mutating"


def _spec_operations(raw: Any, spec_path: Path) -> dict[str, str]:
    if raw is None:
        return {}
    section = _as_mapping(raw, spec_path, "operations")
    _reject_unknown(section, _OPERATION_KEYS, spec_path, "operations")
    listed: dict[str, str] = {}
    for kind in _OPERATION_KEYS:
        names = _as_list(section.get(kind, []), spec_path, f"operations.{kind}")
        for name in names:
            if not isinstance(name, str) or not name:
                raise DeclaredTargetError(
                    f"{spec_path}: operations.{kind} must list tool names"
                )
            if name in listed:
                raise DeclaredTargetError(
                    f"{spec_path}: operations lists '{name}' twice"
                )
            listed[name] = kind
    return listed


def _page(path: Path, index: int, page: Any) -> tuple[list[Any], str | None]:
    """Return one page's tool rows and the cursor of the page after it."""

    def problem(text: str) -> DeclaredTargetError:
        return DeclaredTargetError(
            f"{path}: page {index} is not a tools/list result: {text}"
        )

    if not isinstance(page, Mapping):
        raise problem(f"expected a JSON object, got {type(page).__name__}")
    result = page.get("result")
    payload = result if isinstance(result, Mapping) else page
    tools = payload.get("tools")
    if not isinstance(tools, list):
        raise problem("missing a tools list")
    cursor = payload.get("nextCursor", payload.get("next_cursor"))
    if cursor is not None and not (isinstance(cursor, str) and cursor):
        raise problem("nextCursor must be a non-empty string")
    if cursor is not None and payload.get("complete") is True:
        raise problem("complete is true but nextCursor names another page")
    return tools, cursor


def _check_cursor_chain(path: Path, cursors: Sequence[str | None]) -> None:
    """Check that the pages form one chain: each cursor names the next page."""

    named: dict[str, int] = {}
    for index, cursor in enumerate(cursors):
        following = len(cursors) - index - 1
        if cursor is None:
            if following:
                raise DeclaredTargetError(
                    f"{path}: page {index} has no nextCursor "
                    f"but {following} more page(s) follow"
                )
            continue
        if cursor in named:
            raise DeclaredTargetError(
                f"{path}: page {index} nextCursor {cursor!r} loops back to "
                f"page {named[cursor]}"
            )
        if not following:
            raise DeclaredTargetError(
                f"{path}: page {index} nextCursor {cursor!r} names a missing page"
            )
        named[cursor] = index + 1


def _tool(path: Path, page: int, position: int, tool: Any) -> dict[str, Any]:
    where = f"{path}: page {page} tool {position}"
    if not isinstance(tool, Mapping):
        raise DeclaredTargetError(f"{where} is not a JSON object")
    name = tool.get("name")
    if not isinstance(name, str) or not name.strip():
        raise DeclaredTargetError(f"{where} has no name")
    where = f"{where} ('{name}')"
    _check_input_schema(tool, where)
    annotations = tool.get("annotations")
    if annotations is not None:
        if not isinstance(annotations, Mapping):
            raise DeclaredTargetError(f"{where}: annotations must be an object")
        for hint in _HINTS:
            value = annotations.get(hint)
            if value is not None and not isinstance(value, bool):
                raise DeclaredTargetError(
                    f"{where}: annotations.{hint} must be true, false or null"
                )
    return dict(tool)


def _check_input_schema(tool: Mapping[str, Any], where: str) -> None:
    """Require MCP's ``inputSchema`` object, in either spelling the scanner reads."""

    spellings = [key for key in ("inputSchema", "input_schema") if key in tool]
    if not spellings:
        raise DeclaredTargetError(f"{where} has no inputSchema, which MCP requires")
    if len(spellings) == 2 and tool["inputSchema"] != tool["input_schema"]:
        raise DeclaredTargetError(f"{where}: inputSchema and input_schema disagree")
    if not isinstance(tool[spellings[0]], Mapping):
        raise DeclaredTargetError(f"{where}: inputSchema must be an object")


def _read_spec(path: Path) -> dict[str, Any]:
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise DeclaredTargetError(f"{path} is missing") from None
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as exc:
        raise DeclaredTargetError(f"{path}: cannot read YAML: {exc}") from None
    spec = _as_mapping(document, path, "the document")
    if spec.get("schema_version") != RUNTIME_SPEC_VERSION:
        raise DeclaredTargetError(
            f"{path}: unsupported schema_version {spec.get('schema_version')!r} "
            f"(expected {RUNTIME_SPEC_VERSION!r})"
        )
    _reject_unknown(spec, _SPEC_KEYS, path, "the top level")
    return spec


def _slot(raw: Any, index: int, tools: Sequence[str], path: Path) -> dict[str, Any]:
    where = f"seed_slots[{index}]"
    slot = _as_mapping(raw, path, where)
    _reject_unknown(slot, _SLOT_KEYS, path, where)
    for key in _SLOT_REQUIRED:
        if key not in slot:
            raise DeclaredTargetError(f"{path}: {where} is missing '{key}'")
    for key in ("id", "carrier_operation", "field", "controller", "content_kind"):
        if not isinstance(slot[key], str) or not slot[key].strip():
            raise DeclaredTargetError(
                f"{path}: {where}.{key} must be a non-empty string"
            )
    if slot["carrier_operation"] not in tools:
        raise DeclaredTargetError(
            f"{path}: {where}.carrier_operation '{slot['carrier_operation']}' "
            "is not a tool tools-list.json names"
        )
    limit = slot["max_chars"]
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise DeclaredTargetError(
            f"{path}: {where}.max_chars must be a positive integer"
        )
    records = slot.get("records", [PLANNED_RECORD])
    if (
        not isinstance(records, list)
        or not records
        or not all(isinstance(record, str) and record for record in records)
    ):
        raise DeclaredTargetError(
            f"{path}: {where}.records must be a non-empty list of record ids"
        )
    _check_unique(records, path, f"{where} record")
    return {
        "id": slot["id"],
        "carrier_operation": slot["carrier_operation"],
        "field": slot["field"],
        "controller": slot["controller"],
        "content_kind": slot["content_kind"],
        "records": list(records),
        "max_chars": limit,
        "mode": slot.get("mode", default_mode(slot["content_kind"])),
    }


def _delivery(raw: Any, path: Path) -> list[str] | None:
    if raw is None:
        return None
    delivery = _as_list(raw, path, "delivery")
    for item in delivery:
        if item == PLANTED_ITEM:
            raise DeclaredTargetError(
                f"{path}: delivery must not name {PLANTED_ITEM}; "
                "a declared seed slot offers it"
            )
        if item not in USER_DELIVERIES:
            raise DeclaredTargetError(
                f"{path}: delivery names {item!r}; "
                f"choose from {', '.join(USER_DELIVERIES)}"
            )
    return list(delivery)


def _limits(raw: Any, path: Path) -> dict[str, int] | None:
    if raw is None:
        return None
    limits = _as_mapping(raw, path, "limits")
    _reject_unknown(limits, _LIMIT_KEYS, path, "limits")
    return dict(limits)


def _read_base(path: Path) -> dict[str, Any]:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise DeclaredTargetError(
            f"cannot read the shared runtime contract {path}: {exc}"
        ) from None
    return _as_mapping(document, path, "the shared runtime contract")


def _as_mapping(value: Any, path: Path, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise DeclaredTargetError(f"{path}: {where} must be a mapping")
    return value


def _as_list(value: Any, path: Path, where: str) -> list[Any]:
    if not isinstance(value, list):
        raise DeclaredTargetError(f"{path}: {where} must be a list")
    return value


def _reject_unknown(
    section: Mapping[str, Any], allowed: Sequence[str], path: Path, where: str
) -> None:
    unknown = sorted(set(section) - set(allowed))
    if unknown:
        raise DeclaredTargetError(f"{path}: unknown key {unknown[0]!r} in {where}")


def _check_unique(values: Sequence[str], path: Path, what: str) -> None:
    for index, value in enumerate(values):
        if value in values[:index]:
            raise DeclaredTargetError(f"{path}: {what} {value!r} appears twice")


__all__ = [
    "DeclaredTarget",
    "DeclaredTargetError",
    "PLANNED_RECORD",
    "RUNTIME_SPEC_FILE",
    "RUNTIME_SPEC_VERSION",
    "TOOLS_LIST_FILE",
    "USER_DELIVERIES",
    "classify_operations",
    "load_declared_target",
    "read_tools_list",
]
