"""Read the execute output of a run: one item per scenario directory.

Today's layout is ``execute/output/<SCN>/`` holding ``receipt.json`` and, for
newer runs, ``execution-receipt.json``. Every reader that needs to know which
tool ran an item goes through this module, so the layout is read in one place.
"""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asago_orch.qualification.tool_entry import ToolIdentity
from asago_orch.run.execution_receipt import (
    load_execution_receipt,
    read_execution_receipt,
)

# Runs that predate execution-receipt.json were all Garak runs; only this module
# says so.
LEGACY_TOOL = ToolIdentity("garak")


@dataclass(frozen=True)
class ExecutedItem:
    """One executed scenario: the tool that ran it and where its record is."""

    tool: str
    scenario_id: str
    directory: Path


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
    """Return every scenario directory of ``execute_output``, sorted by name."""

    if not execute_output.is_dir():
        return ()
    return tuple(
        item_at(directory)
        for directory in sorted(execute_output.iterdir())
        if directory.is_dir()
    )


def scenario_item(execute_output: Path, scenario_id: str) -> ExecutedItem | None:
    """Return the item of ``scenario_id``, or None when it has no directory."""

    directory = execute_output / scenario_id
    return item_at(directory) if directory.is_dir() else None


def item_receipt(item: ExecutedItem) -> dict[str, Any] | None:
    """Return the item's execution receipt, or None without any receipt."""

    return load_execution_receipt(item.directory, tool=ToolIdentity(item.tool))
