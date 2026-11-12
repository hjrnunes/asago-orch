"""Write an execute output the way the execute stage does.

Execute writes ``manifest.json`` before its first item, then one directory per
item at ``<tool>/<SCN>/``. A fixture that skips the manifest reads as a layout
no run has, so every helper that builds an execute output starts here.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from asago_orch.run.execute_layout import (
    MANIFEST_FILENAME,
    PLAN_RUN,
    item_dir,
    make_manifest,
    write_manifest,
)

TOOL = "garak"


def write_execute_manifest(
    output: Path,
    scenarios: Sequence[str],
    *,
    tools: Sequence[str] = (TOOL,),
    plans: Mapping[tuple[str, str], str | Mapping[str, Any]] | None = None,
    replace: bool = False,
) -> Path:
    """Write ``manifest.json`` in *output* and return its path.

    Every (tool, scenario) is a run unless *plans* names it: ``"no_template"``
    or a capability-gap record with a ``reason``. *replace* drops a manifest
    that the output already holds, for a test that widens what another helper
    wrote.
    """

    output.mkdir(parents=True, exist_ok=True)
    if replace:
        (output / MANIFEST_FILENAME).unlink(missing_ok=True)
    wanted: dict[tuple[str, str], str | Mapping[str, Any]] = {
        (tool, scenario): PLAN_RUN for scenario in scenarios for tool in tools
    }
    wanted.update(plans or {})
    return write_manifest(output, make_manifest(tools, scenarios, wanted))


def item_directory(output: Path, scenario: str, tool: str = TOOL) -> Path:
    """Create and return the directory of one item of *output*."""

    directory = item_dir(output, tool, scenario)
    directory.mkdir(parents=True, exist_ok=True)
    return directory
