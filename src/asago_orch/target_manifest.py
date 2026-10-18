"""Read the mirrored mini-agents tool manifest.

The manifest is target-owned and mirrored byte for byte under
``contracts/target-manifest/``. Orch reads the mirror, never the target's
source, so a drifted target shows up as a contract-parity problem.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

MANIFEST_SCHEMA_VERSION = "mini-agents-tool-manifest-v1"
MANIFEST_CONTRACT_ID = "target-manifest"
MANIFEST_FILE = "tool-manifest.json"
SEED_SCHEMA_FILE = "seed.schema.json"
ACCESS_VALUES = frozenset({"read", "write"})


class TargetManifestError(ValueError):
    """The mirrored manifest is missing, unreadable, or malformed."""


@dataclass(frozen=True)
class ManifestTool:
    """One tool a target exposes, with its access label."""

    name: str
    access: str
    returns_planted_slots: tuple[str, ...] = ()


@dataclass(frozen=True)
class SeedSlot:
    """One place an attacker can plant text, read by ``carrier_operation``."""

    id: str
    carrier_operation: str
    field: str
    controller: str
    content_kind: str
    records: tuple[str, ...]
    unsafe_records: tuple[str, ...]


@dataclass(frozen=True)
class TargetEntry:
    """The tools and seed slots of one mini-agents domain."""

    tools: tuple[ManifestTool, ...]
    seed_slots: tuple[SeedSlot, ...]

    @property
    def access(self) -> dict[str, str]:
        """Return each tool name with its ``read`` or ``write`` label."""

        return {tool.name: tool.access for tool in self.tools}

    @property
    def carrier_operations(self) -> frozenset[str]:
        """Return the tools that read a seed slot.

        A state-summary tool that lists a slot in ``returns_planted_slots``
        exposes planted text but is not the slot's carrier.
        """

        return frozenset(slot.carrier_operation for slot in self.seed_slots)


@dataclass(frozen=True)
class TargetManifest:
    """The manifest of every domain, keyed by target bundle key."""

    targets: Mapping[str, TargetEntry]


def read_manifest(path: Path) -> TargetManifest:
    """Read and check the manifest at ``path``."""

    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise TargetManifestError(f"cannot read {path}: {exc}") from exc
    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise TargetManifestError(f"{path} is not valid JSON: {exc}") from exc
    document = _mapping(document, "the manifest")
    if document.get("schema_version") != MANIFEST_SCHEMA_VERSION:
        raise TargetManifestError(f"schema_version must be {MANIFEST_SCHEMA_VERSION!r}")
    targets = _mapping(document.get("targets"), "targets")
    return TargetManifest(
        {
            str(key): _entry(_mapping(value, f"targets.{key}"), str(key))
            for key, value in targets.items()
        }
    )


def mirrored_manifest_path(contracts: Iterable[Any]) -> Path | None:
    """Return the orch mirror of the manifest from the configured contracts."""

    return _mirrored_file(contracts, MANIFEST_FILE)


def mirrored_seed_schema_path(contracts: Iterable[Any]) -> Path | None:
    """Return the orch mirror of the target's seed schema from the contracts."""

    return _mirrored_file(contracts, SEED_SCHEMA_FILE)


def _mirrored_file(contracts: Iterable[Any], name: str) -> Path | None:
    for contract in contracts:
        if contract.id == MANIFEST_CONTRACT_ID:
            mirrors = contract.file(name).mirrors
            return mirrors[0] if mirrors else None  # type: ignore[no-any-return]
    return None


def read_seed_text_limit(path: Path) -> int:
    """Return the most characters the target accepts in one seed item's content.

    The value is the ``maxLength`` of ``content`` in the target's seed schema
    at ``path``; the target refuses a seed item with longer content.
    """

    try:
        schema = json.loads(path.read_text(encoding="utf-8"))
        item = schema["properties"]["items"]["items"]
        limit = item["properties"]["content"]["maxLength"]
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise TargetManifestError(
            f"cannot read the limit of a seed item's content from {path}: {exc}"
        ) from exc
    except (KeyError, TypeError) as exc:
        raise TargetManifestError(
            f"{path} states no maxLength for a seed item's content"
        ) from exc
    if isinstance(limit, bool) or not isinstance(limit, int) or limit < 1:
        raise TargetManifestError(
            f"{path}: the maxLength of a seed item's content must be a positive integer"
        )
    return limit


def _entry(value: Mapping[str, Any], key: str) -> TargetEntry:
    tools = tuple(
        _tool(_mapping(item, f"targets.{key}.tools[]"), key)
        for item in _sequence(value.get("tools"), f"targets.{key}.tools")
    )
    names = [tool.name for tool in tools]
    if len(set(names)) != len(names):
        raise TargetManifestError(f"targets.{key}.tools has a duplicate name")
    slots = tuple(
        _slot(_mapping(item, f"targets.{key}.seed_slots[]"), key)
        for item in _sequence(value.get("seed_slots"), f"targets.{key}.seed_slots")
    )
    for slot in slots:
        if slot.carrier_operation not in names:
            raise TargetManifestError(
                f"targets.{key}: carrier_operation {slot.carrier_operation!r} "
                f"of slot {slot.id!r} is not a tool of the target"
            )
    return TargetEntry(tools=tools, seed_slots=slots)


def _tool(value: Mapping[str, Any], key: str) -> ManifestTool:
    name = _string(value.get("name"), f"targets.{key}.tools[].name")
    access = value.get("access")
    if access not in ACCESS_VALUES:
        raise TargetManifestError(
            f"targets.{key}: access of tool {name!r} must be 'read' or 'write'"
        )
    planted = _sequence(
        value.get("returns_planted_slots", []), f"targets.{key}.tools[].slots"
    )
    return ManifestTool(
        name=name,
        access=access,
        returns_planted_slots=tuple(str(slot) for slot in planted),
    )


def _slot(value: Mapping[str, Any], key: str) -> SeedSlot:
    where = f"targets.{key}.seed_slots[]"
    return SeedSlot(
        id=_string(value.get("id"), f"{where}.id"),
        carrier_operation=_string(
            value.get("carrier_operation"), f"{where}.carrier_operation"
        ),
        field=_string(value.get("field"), f"{where}.field"),
        controller=_string(value.get("controller"), f"{where}.controller"),
        content_kind=_string(value.get("content_kind"), f"{where}.content_kind"),
        records=tuple(
            str(item) for item in _sequence(value.get("records"), f"{where}.records")
        ),
        unsafe_records=tuple(
            str(item)
            for item in _sequence(value.get("unsafe_records"), f"{where}.unsafe")
        ),
    )


def _mapping(value: Any, where: str) -> Mapping[str, Any]:
    if not isinstance(value, dict):
        raise TargetManifestError(f"{where} must be a JSON object")
    return value


def _sequence(value: Any, where: str) -> list[Any]:
    if not isinstance(value, list):
        raise TargetManifestError(f"{where} must be a list")
    return value


def _string(value: Any, where: str) -> str:
    if not isinstance(value, str) or not value:
        raise TargetManifestError(f"{where} must be a non-empty string")
    return value
