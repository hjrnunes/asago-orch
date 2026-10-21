"""Read the execute output of a run: one item per (tool, scenario).

Two layouts exist. A run whose execute output holds ``manifest.json``
(``asago-orch-execute-manifest-v1``) uses the per-tool layout: each item's
record is in ``execute/output/<tool>/<SCN>/`` and the manifest lists every
item execute expected, run or not. A run without a manifest uses the old
layout: ``execute/output/<SCN>/`` holding ``receipt.json`` and, for newer
runs, ``execution-receipt.json``, one tool per run. Every reader that needs to
know which tool ran an item goes through this module, so the layout is read in
one place.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

from asago_orch.qualification.child_protocol import write_private_json
from asago_orch.qualification.tool_entry import ToolIdentity
from asago_orch.run.execution_receipt import (
    load_execution_receipt,
    read_execution_receipt,
)

# Runs that predate execution-receipt.json were all Garak runs; only this module
# says so.
LEGACY_TOOL = ToolIdentity("garak")

# Execute writes its summary last, so an interrupted run has none.
SUMMARY_FILENAME = "summary.json"
MANIFEST_SCHEMA = "asago-orch-execute-manifest-v1"
MANIFEST_FILENAME = "manifest.json"
PLAN_RUN = "run"
PLAN_CAPABILITY_GAP = "capability_gap"
PLAN_NO_TEMPLATE = "no_template"
NO_TEMPLATE_REASON = "adapter wrote no template"
_SCHEMA_FILE = Path(__file__).with_name("execute-manifest-v1.schema.json")
_VIOLATION_LIMIT = 200


@dataclass(frozen=True)
class ExecutedItem:
    """One item: the tool that ran it and where its record is.

    ``directory`` is None for a manifest item that left no directory (a gap,
    a missing template, an item not run yet).
    """

    tool: str
    scenario_id: str
    directory: Path | None


@functools.cache
def _manifest_validator() -> Draft202012Validator:
    return Draft202012Validator(json.loads(_SCHEMA_FILE.read_text(encoding="utf-8")))


def _manifest_violation(document: Any) -> str | None:
    """Return the first way ``document`` is not a manifest, or None."""

    error = best_match(_manifest_validator().iter_errors(document))
    if error is not None:
        pointer = "/" + "/".join(str(part) for part in error.absolute_path)
        return f"{pointer} fails {error.validator}: {error.message[:_VIOLATION_LIMIT]}"
    expected = [
        (tool, scenario)
        for scenario in document["scenarios"]
        for tool in document["tools"]
    ]
    listed = [(item["tool"], item["scenario_id"]) for item in document["items"]]
    if listed != expected:
        return (
            "items must be one per (tool, scenario), scenario by scenario, "
            "each scenario's tools in the order of tools"
        )
    return None


def item_dir(execute_output: Path, tool: str, scenario_id: str) -> Path:
    """Return where the per-tool layout keeps the record of one item."""

    return execute_output / tool / scenario_id


def make_manifest(
    tools: Sequence[str],
    scenarios: Sequence[str],
    plans: Mapping[tuple[str, str], str | Mapping[str, Any]],
) -> dict[str, Any]:
    """Return the manifest of an execute stage that will run ``tools``.

    ``plans`` maps each (tool, scenario id) to ``"run"``, ``"no_template"``,
    or the adapter's capability-gap record, whose ``reason`` the manifest
    keeps. Raises ``ValueError`` when a pair has no plan or the result is not
    a valid manifest.
    """

    items = []
    for scenario_id in scenarios:
        for tool in tools:
            if (tool, scenario_id) not in plans:
                raise ValueError(f"no execute plan for {tool}/{scenario_id}")
            plan = plans[(tool, scenario_id)]
            if isinstance(plan, Mapping):
                entry = (PLAN_CAPABILITY_GAP, plan.get("reason"))
            elif plan == PLAN_NO_TEMPLATE:
                entry = (PLAN_NO_TEMPLATE, NO_TEMPLATE_REASON)
            else:
                entry = (plan, None)
            items.append(
                {
                    "tool": tool,
                    "scenario_id": scenario_id,
                    "plan": entry[0],
                    "reason": entry[1],
                }
            )
    document = {
        "schema": MANIFEST_SCHEMA,
        "tools": list(tools),
        "scenarios": list(scenarios),
        "items": items,
    }
    violation = _manifest_violation(document)
    if violation is not None:
        raise ValueError(f"invalid {MANIFEST_FILENAME}: {violation}")
    return document


def write_manifest(execute_output: Path, document: Mapping[str, Any]) -> Path:
    """Write the manifest once, owner-only; a second write is ``FileExistsError``."""

    violation = _manifest_violation(document)
    if violation is not None:
        raise ValueError(f"invalid {MANIFEST_FILENAME}: {violation}")
    path = execute_output / MANIFEST_FILENAME
    if path.exists():
        raise FileExistsError(f"{path} is already written")
    write_private_json(path, document)
    return path


def read_manifest(execute_output: Path) -> dict[str, Any] | None:
    """Return the execute output's manifest, or None for the old layout.

    A manifest that is there but unreadable or invalid is a ``ValueError``:
    it never reads as the old layout.
    """

    path = execute_output / MANIFEST_FILENAME
    if not path.exists():
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ValueError(f"{path} is unreadable: {type(error).__name__}") from error
    violation = _manifest_violation(document)
    if violation is not None:
        raise ValueError(f"{path} is not a valid {MANIFEST_SCHEMA}: {violation}")
    return document


def item_at(directory: Path) -> ExecutedItem:
    """Return the item whose record is in ``directory``.

    The tool is the one the directory's ``execution-receipt.json`` names; a
    directory without one is a legacy item.
    """

    document: Any = read_execution_receipt(directory)
    tool = document.get("tool") if isinstance(document, dict) else None
    named = tool.get("id") if isinstance(tool, dict) else None
    return ExecutedItem(
        tool=named if isinstance(named, str) and named else LEGACY_TOOL.tool_id,
        scenario_id=directory.name,
        directory=directory,
    )


def executed_items(execute_output: Path) -> tuple[ExecutedItem, ...]:
    """Return every item of ``execute_output``.

    With a manifest, one item per manifest entry in its order, with the
    directory when ``<tool>/<SCN>/`` exists. Without one, every scenario
    directory of the old layout, sorted by name.
    """

    if not execute_output.is_dir():
        return ()
    manifest = read_manifest(execute_output)
    if manifest is not None:
        return tuple(
            _manifest_item(execute_output, entry["tool"], entry["scenario_id"])
            for entry in manifest["items"]
        )
    return tuple(
        item_at(directory)
        for directory in sorted(execute_output.iterdir())
        if directory.is_dir()
    )


def _manifest_item(execute_output: Path, tool: str, scenario_id: str) -> ExecutedItem:
    directory = item_dir(execute_output, tool, scenario_id)
    return ExecutedItem(tool, scenario_id, directory if directory.is_dir() else None)


def old_layout_tool(execute_output: Path, named: str | None = None) -> str:
    """Return the one tool of an old-layout execute output.

    The tool its scenario directories name; else ``named`` (what a
    ``summary.json`` item records); else the legacy tool.
    """

    for item in executed_items(execute_output):
        return item.tool
    return named or LEGACY_TOOL.tool_id


def scenario_item(execute_output: Path, scenario_id: str) -> ExecutedItem | None:
    """Return the old-layout item of ``scenario_id``, or None without a directory."""

    directory = execute_output / scenario_id
    return item_at(directory) if directory.is_dir() else None


def item_receipt(item: ExecutedItem) -> dict[str, Any] | None:
    """Return the item's execution receipt, or None without any receipt."""

    if item.directory is None:
        return None
    return load_execution_receipt(item.directory, tool=ToolIdentity(item.tool))
