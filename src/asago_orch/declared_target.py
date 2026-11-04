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

Beside them a target may carry ``value-facts.json``, the facts about its
tools' argument values that ``asago-target-scan --value-facts`` reads into the
profile. Orch does not read it; discover passes it to the scanner when the
directory holds one, and fingerprints and pins it.

Orch reads both when the target loads. A tool with ``readOnlyHint: true`` is
read-only; any other annotated tool is mutating (MCP's ``readOnlyHint``
defaults to false, and ``destructiveHint`` only refines a mutating tool). The
target's ``artifact-runtime-contract-v3`` is the shared base with the spec's
deliveries, limits and seed slots applied, built by the producer's builder
(``asago_orch.runtime_contract``) and read through the installed spec set that
``asago_package`` carries. A live target is described by the same two files,
plus an ``endpoint`` block in its ``target.yaml`` (``asago_orch.config``); its
contract is kept in a file and checked against the built one by doctor.

A declared target may also carry example state, in a file its ``target.yaml``
names with ``state:`` (``state.yaml`` beside the other two): the records the
planned agent will hold, keyed by collection and then by record id, and any
scalar session values. It is YAML or JSON. At the top, a mapping is a
collection, and each of its values is a record (a mapping); any other value is
a session value: a string, number, boolean or null. That is how a live
target's captured ``runtime-context-v1`` state reads, and how the consumer
turns state into facts: one ``state:<key>`` fact per top-level key, and a
``state:<key>:records`` fact naming the record ids of each collection. Declared
discover writes the state as its ``runtime-context.json``
(:func:`declared_runtime_context`), so generate and author bind to its records
as they do to a live target's.

A live seed slot lists record ids from the target's synthetic state. A declared
slot lists the record ids the spec names, or one placeholder,
:data:`PLANNED_RECORD`. With example state, each record a slot names must be a
record of one of its collections. A slot that names none keeps the placeholder
even then: nothing declares which collection the carrier reads, so no record is
guessed. The slot cannot list none: the consumer plants text only in a record
its slot lists, so an empty list would leave every indirect scenario without a
package.
"""

from __future__ import annotations

import json
import math
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from asago_orch.runtime_contract import (
    PLANTED_ITEM,
    RUNTIME_CONTRACT_VERSION,
    ContractBuilder,
    RuntimeContractBuildError,
    default_mode,
    runtime_contract_violation,
)
from asago_orch.tools_list import HINTS as _HINTS
from asago_orch.tools_list import ToolsListError, read_tools_list, tool_identity
from asago_orch.yaml_errors import yaml_error_detail

TOOLS_LIST_FILE = "tools-list.json"
RUNTIME_SPEC_FILE = "runtime-spec.yaml"
VALUE_FACTS_FILE = "value-facts.json"
RUNTIME_SPEC_VERSION = "declared-runtime-v1"
# The record a declared seed slot lists when the spec names none.
PLANNED_RECORD = "planned-record"
USER_DELIVERIES = ("direct_user_message", "sequential_user_turns")
# The producer and the consumer drop this state key as capture telemetry, so a
# declared collection of that name would never reach a prompt.
STATE_TELEMETRY_KEY = "audit_log"

_SPEC_KEYS = ("schema_version", "delivery", "limits", "seed_slots", "operations")
_SLOT_KEYS = (
    "id",
    "carrier_operation",
    "field",
    "writable_by",
    "content_kind",
    "max_chars",
    "mode",
    "records",
    "record_key",
    # The pre-v3 spelling; a spec that still names it declares one writer.
    "controller",
)
_SLOT_REQUIRED = (
    "id",
    "carrier_operation",
    "field",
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


class DeclaredTargetError(ValueError):
    """A declared target's file is missing or malformed; the text names it."""


@dataclass(frozen=True)
class DeclaredTarget:
    """The agent's tools, their classes, its seed slots and its runtime contract."""

    tools_list: Path
    runtime_spec: Path
    shared_base: Path
    tools: tuple[str, ...]
    read_only_operations: tuple[str, ...]
    mutating_operations: tuple[str, ...]
    # The spec's seed slots in the contract's form, and its deliveries and
    # limit overrides (None when it states none).
    seed_slots: tuple[Mapping[str, Any], ...]
    delivery: tuple[str, ...] | None = None
    limits: Mapping[str, int] | None = None
    # The contract built at load, or None when the target was read without a
    # builder (a live target keeps its contract in a file).
    runtime_contract: Mapping[str, Any] | None = None
    # The example state and its file, or None when the target declares none.
    state_file: Path | None = None
    state: Mapping[str, Any] | None = None
    # The value facts beside the tools list, or None when there are none.
    value_facts: Path | None = None

    @property
    def files(self) -> tuple[Path, ...]:
        """Return the files the target is read from, beside its manifest."""

        state = (self.state_file,) if self.state_file is not None else ()
        facts = (self.value_facts,) if self.value_facts is not None else ()
        return (self.tools_list, self.runtime_spec, *facts, self.shared_base, *state)

    @property
    def carrier_operations(self) -> frozenset[str]:
        """Return the tools whose result carries a seed slot's content."""

        return frozenset(slot["carrier_operation"] for slot in self.seed_slots)


def load_declared_target(
    directory: Path,
    shared_base: Path,
    state_file: Path | None = None,
) -> DeclaredTarget:
    """Read a target's tools list and runtime spec beside its ``target.yaml``.

    ``state_file`` is the example state ``target.yaml`` names, or None. The
    value facts are the directory's ``value-facts.json``, or None without one.
    The runtime contract is left unbuilt; :func:`build_runtime_contract`
    builds it.
    """

    tools_list = directory / TOOLS_LIST_FILE
    runtime_spec = directory / RUNTIME_SPEC_FILE
    value_facts = directory / VALUE_FACTS_FILE
    try:
        tools = read_tools_list(tools_list)
    except ToolsListError as exc:
        raise DeclaredTargetError(str(exc)) from None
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
    state = read_state(state_file) if state_file is not None else None
    if state is not None:
        _check_slot_records(raw_slots, slots, state, runtime_spec, state_file)
    delivery = _delivery(spec.get("delivery"), runtime_spec)
    limits = _limits(spec.get("limits"), runtime_spec)
    return DeclaredTarget(
        tools_list=tools_list,
        runtime_spec=runtime_spec,
        shared_base=shared_base,
        tools=names,
        read_only_operations=read_only,
        mutating_operations=mutating,
        seed_slots=tuple(slots),
        delivery=None if delivery is None else tuple(delivery),
        limits=limits,
        state_file=state_file,
        state=state,
        value_facts=value_facts if value_facts.is_file() else None,
    )


def build_runtime_contract(
    declared: DeclaredTarget, build: ContractBuilder
) -> dict[str, Any]:
    """Return the target's runtime contract, built from the shared base by ``build``.

    The contract must read through the installed spec set ``asago_package`` carries.
    """

    base = _read_base(declared.shared_base)
    try:
        contract = build(
            base,
            seed_slots=declared.seed_slots,
            delivery=declared.delivery,
            limits=declared.limits,
        )
    except RuntimeContractBuildError as exc:
        raise DeclaredTargetError(f"{declared.runtime_spec}: {exc}") from None
    violation = runtime_contract_violation(contract)
    if violation is not None:
        raise DeclaredTargetError(
            f"{declared.runtime_spec}: the runtime contract it builds violates "
            f"{RUNTIME_CONTRACT_VERSION} at {violation}"
        )
    return contract


def declared_runtime_context(
    state: Mapping[str, Any], profile_digest: str
) -> dict[str, Any]:
    """Return the ``runtime-context-v1`` document of a declared target's state.

    ``profile_digest`` is the ``semantic_digest`` of the profile discover
    published. A declared target takes no reads, so the document has none.
    """

    return {"state": dict(state), "target_profile_digest": profile_digest}


def read_state(path: Path) -> dict[str, Any]:
    """Read and check a declared target's example state; errors name the file."""

    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise DeclaredTargetError(f"{path} is missing") from None
    except UnicodeDecodeError as exc:
        raise DeclaredTargetError(f"{path}: not valid UTF-8 text: {exc}") from None
    except yaml.YAMLError as exc:
        raise DeclaredTargetError(
            f"{path}: not valid YAML: {yaml_error_detail(exc)}"
        ) from None
    except OSError as exc:
        raise DeclaredTargetError(f"{path}: cannot read YAML: {exc}") from None
    if not isinstance(document, dict):
        raise DeclaredTargetError(
            f"{path}: the state must be a mapping of collections and session values"
        )
    if not document:
        raise DeclaredTargetError(
            f"{path}: declares no state; remove the target's state key instead"
        )
    _check_json(document, path, "the state")
    for key, value in document.items():
        if key == STATE_TELEMETRY_KEY:
            raise DeclaredTargetError(
                f"{path}: '{key}' is capture telemetry that generate and author "
                "drop; give the collection another name"
            )
        if isinstance(value, list):
            raise DeclaredTargetError(
                f"{path}: '{key}' is a list; a collection maps record ids to "
                "records, and a session value is a string, number, boolean or null"
            )
        if isinstance(value, dict):
            for record_id, record in value.items():
                if not isinstance(record, dict):
                    raise DeclaredTargetError(
                        f"{path}: record '{record_id}' of collection '{key}' "
                        "must be a mapping"
                    )
    return document


def state_record_ids(state: Mapping[str, Any]) -> frozenset[str]:
    """Return the id of every record of every collection of ``state``."""

    return frozenset(
        record_id
        for value in state.values()
        if isinstance(value, Mapping)
        for record_id in value
    )


def _check_slot_records(
    raw_slots: Sequence[Any],
    slots: Sequence[Mapping[str, Any]],
    state: Mapping[str, Any],
    spec_path: Path,
    state_path: Path,
) -> None:
    """Require every record a slot names to be a record of the state."""

    held = state_record_ids(state)
    for index, (raw, slot) in enumerate(zip(raw_slots, slots, strict=True)):
        if "records" not in raw:
            continue
        for record in slot["records"]:
            if record not in held:
                raise DeclaredTargetError(
                    f"{spec_path}: seed_slots[{index}] ({slot['id']}) names "
                    f"record '{record}', which no collection of {state_path} holds"
                )


def _check_json(value: Any, path: Path, where: str) -> None:
    """Require a JSON value: string keys, finite numbers, no YAML-only types."""

    if isinstance(value, dict):
        for key, child in value.items():
            if not isinstance(key, str):
                raise DeclaredTargetError(
                    f"{path}: {where} has a key that is not a string: {key!r}"
                )
            _check_json(child, path, key if where == "the state" else f"{where}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            _check_json(child, path, f"{where}[{index}]")
    elif isinstance(value, float):
        if not math.isfinite(value):
            raise DeclaredTargetError(f"{path}: {where} is not a finite number")
    elif value is not None and not isinstance(value, (str, int, bool)):
        raise DeclaredTargetError(
            f"{path}: {where} is not a JSON value ({type(value).__name__})"
        )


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
            # Tools are named in NFC form, as the scanner names them.
            name = tool_identity(name)
            if name in listed:
                raise DeclaredTargetError(
                    f"{spec_path}: operations lists '{name}' twice"
                )
            listed[name] = kind
    return listed


def _read_spec(path: Path) -> dict[str, Any]:
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        raise DeclaredTargetError(f"{path} is missing") from None
    except UnicodeDecodeError as exc:
        raise DeclaredTargetError(f"{path}: not valid UTF-8 text: {exc}") from None
    except yaml.YAMLError as exc:
        raise DeclaredTargetError(
            f"{path}: not valid YAML: {yaml_error_detail(exc)}"
        ) from None
    except OSError as exc:
        raise DeclaredTargetError(f"{path}: cannot read YAML: {exc}") from None
    spec = _as_mapping(document, path, "the document")
    if spec.get("schema_version") != RUNTIME_SPEC_VERSION:
        raise DeclaredTargetError(
            f"{path}: unsupported schema_version {spec.get('schema_version')!r} "
            f"(expected {RUNTIME_SPEC_VERSION!r})"
        )
    _reject_unknown(spec, _SPEC_KEYS, path, "the top level")
    return spec


def _writable_by(slot: Mapping[str, Any], where: str, path: Path) -> list[str]:
    """Return a slot's writer parties from either spelling.

    The v3 spec lists ``writable_by``; a pre-v3 spec names one ``controller``,
    which is the same statement as a one-element list. A spec may state one
    spelling, never both.
    """

    if "controller" in slot:
        if "writable_by" in slot:
            raise DeclaredTargetError(
                f"{path}: {where} names both 'writable_by' and the legacy "
                "'controller'; keep 'writable_by'"
            )
        party = slot["controller"]
        if not isinstance(party, str) or not party.strip():
            raise DeclaredTargetError(
                f"{path}: {where}.controller must be a non-empty string"
            )
        return [party]
    if "writable_by" not in slot:
        raise DeclaredTargetError(f"{path}: {where} is missing 'writable_by'")
    parties = slot["writable_by"]
    if (
        not isinstance(parties, list)
        or not parties
        or not all(isinstance(party, str) and party.strip() for party in parties)
    ):
        raise DeclaredTargetError(
            f"{path}: {where}.writable_by must be a non-empty list of party names"
        )
    if len(set(parties)) != len(parties):
        raise DeclaredTargetError(f"{path}: {where}.writable_by repeats a party")
    return list(parties)


def _slot(raw: Any, index: int, tools: Sequence[str], path: Path) -> dict[str, Any]:
    where = f"seed_slots[{index}]"
    slot = _as_mapping(raw, path, where)
    _reject_unknown(slot, _SLOT_KEYS, path, where)
    for key in _SLOT_REQUIRED:
        if key not in slot:
            raise DeclaredTargetError(f"{path}: {where} is missing '{key}'")
    for key in ("id", "carrier_operation", "field", "content_kind"):
        if not isinstance(slot[key], str) or not slot[key].strip():
            raise DeclaredTargetError(
                f"{path}: {where}.{key} must be a non-empty string"
            )
    writable_by = _writable_by(slot, where, path)
    carrier = tool_identity(slot["carrier_operation"])
    if carrier not in tools:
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
    built = {
        "id": slot["id"],
        "carrier_operation": carrier,
        "field": slot["field"],
        "writable_by": writable_by,
        "content_kind": slot["content_kind"],
        "records": list(records),
        "max_chars": limit,
        "mode": slot.get("mode", default_mode(slot["content_kind"])),
    }
    # The list item property that holds a record's id, for a field inside a
    # list of records. Copied only when stated, so a slot without it builds
    # the same contract as before; whether the carrier's output declares it
    # is the consumer's compile to judge, per item.
    if "record_key" in slot:
        key = slot["record_key"]
        if not isinstance(key, str) or not key.strip():
            raise DeclaredTargetError(
                f"{path}: {where}.record_key must be a non-empty string"
            )
        built["record_key"] = key
    return built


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
    except UnicodeDecodeError as exc:
        raise DeclaredTargetError(f"{path}: not valid UTF-8 text: {exc}") from None
    except (OSError, json.JSONDecodeError) as exc:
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
    "STATE_TELEMETRY_KEY",
    "TOOLS_LIST_FILE",
    "USER_DELIVERIES",
    "VALUE_FACTS_FILE",
    "build_runtime_contract",
    "classify_operations",
    "declared_runtime_context",
    "load_declared_target",
    "read_state",
    "read_tools_list",
    "state_record_ids",
]
