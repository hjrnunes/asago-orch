"""Check that any ToolEntry honors the protocol the phase runner relies on.

Adapter lanes import ``assert_entry_conforms`` and call it on their own
entry. The helper builds the bundle, reads the phases, native files,
environment, and transport, optionally runs the phases through ``produce``,
and validates the parsed receipt against ``execution-receipt-v1``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Callable, Mapping, Sequence
from pathlib import Path
from typing import Any

from asago_bundle_core.receipt_contract import CONTRACTS_DIR as RECEIPT_CONTRACTS_DIR
from contract_bodies import schema_body
from jsonschema import Draft202012Validator

from asago_orch.qualification.tool_entry import (
    FileNative,
    Phase,
    ToolEntry,
)
from asago_orch.qualification.tool_evidence import ToolRunFailed

_CONTRACT = RECEIPT_CONTRACTS_DIR / "execution-receipt"
SCHEMA = json.loads(
    (_CONTRACT / "execution-receipt-v1/schema.json").read_text(encoding="utf-8")
)
VALID_RECEIPT: dict[str, Any] = json.loads(
    sorted((_CONTRACT / "execution-receipt-v1" / "cases" / "valid").glob("*.json"))[
        0
    ].read_text(encoding="utf-8")
)
_SLOT = re.compile(r"\{[A-Za-z_][A-Za-z0-9_]*\}")


def _no_slots(text: str, where: str) -> None:
    found = _SLOT.findall(text)
    assert not found, f"{where} has unfilled slot {found[0]}"


def _check_phases(phases: Sequence[Phase]) -> None:
    assert phases, "the entry has no phases"
    assert phases[-1].name == "run", "the phases must end in run"
    assert [p.name for p in phases].count("run") == 1, "an entry has one run phase"
    for index, phase in enumerate(phases):
        for token in phase.argv:
            _no_slots(token, f"phase {phase.name} argv")
        if phase.name == "serve":
            assert index == 0, "serve must come first"
            assert phase.ready is not None, "a serve phase needs a ready check"
            _no_slots(phase.ready.url, "phase serve ready url")


def _check_native(native: Sequence[FileNative]) -> None:
    assert native, "the entry declares no native output"
    for item in native:
        assert isinstance(item, FileNative), "native() returns FileNative records"
        assert item.paths, "a native record names no path"


def _check_requires(names: Any) -> None:
    assert isinstance(names, list | tuple) and all(
        isinstance(name, str) for name in names
    ), "requires() returns a list of value names"
    assert len(set(names)) == len(names), "requires() names a value once"


def assert_entry_conforms(
    entry: Any,
    *,
    package: Path,
    values: Mapping[str, Any],
    out: Path,
    produce: Callable[[Any, Sequence[Phase]], None] | None = None,
) -> dict[str, Any]:
    """Assert ``entry`` honors the protocol and return its parsed receipt.

    The helper asks ``requires(package)`` first, as the launcher does, then
    builds. An entry whose adapter writes the bundle while it prepares
    (``prepares_in_instantiate``) prepares instead, with ``values`` as its run
    settings. ``produce`` runs the phases (or writes what they would write)
    between ``phases()`` and ``parse``; without it, ``parse`` follows ``build``.
    """

    assert isinstance(entry, ToolEntry), "the object is not a ToolEntry"
    assert isinstance(entry.prepares_in_instantiate, bool)
    if entry.prepares_in_instantiate:
        preparation = entry.prepare(package, port=None, run=values)
        assert not preparation.incomplete, "the conformance package is prepared"
    else:
        _check_requires(entry.requires(package))
        entry.build(package, values)
    phases = list(entry.phases())
    _check_phases(phases)
    _check_native(list(entry.native()))
    base = {"PATH": "/usr/bin"}
    environment = entry.environment(base)
    assert environment["PATH"] == "/usr/bin", "environment() must keep the base"
    assert all(isinstance(v, str) for v in environment.values())
    assert isinstance(entry.transport(), dict)
    assert isinstance(entry.run_failed, type) and issubclass(
        entry.run_failed, ToolRunFailed
    ), "run_failed must be a ToolRunFailed class"
    names = entry.capture_names()
    assert names and all(isinstance(name, str) for name in names), (
        "capture_names() lists the capture files the run phase writes"
    )
    if produce is not None:
        produce(entry, phases)
    document = entry.parse(out)
    errors = list(Draft202012Validator(SCHEMA).iter_errors(schema_body(document)))
    assert not errors, f"the receipt breaks the schema: {errors[0].message}"
    return document
