"""A tool-entry module named in config: importing it registers the ``fake`` tool."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from asago_orch.qualification.tool_entry import (
    EntryContext,
    FileNative,
    Phase,
    ToolEntry,
    ToolIdentity,
    register_entry,
)
from asago_orch.qualification.tool_evidence import ToolRunFailed


class _FakeEntry:
    identity = ToolIdentity("fake")
    run_failed = ToolRunFailed

    def capture_names(self) -> Sequence[str]:
        return ()

    def requires(self, package: Path) -> Sequence[str]:
        return []

    def build(self, package: Path, values: Mapping[str, Any]) -> Path:
        return package

    def phases(self) -> Sequence[Phase]:
        return ()

    def environment(self, base: Mapping[str, str]) -> dict[str, str]:
        return dict(base)

    def native(self) -> Sequence[FileNative]:
        return ()

    def transport(self) -> dict[str, Any]:
        return {}

    def parse(self, out: Path, *, records: Path | None = None) -> dict[str, Any]:
        return {}


def entry_factory(context: EntryContext) -> ToolEntry:
    return _FakeEntry()


register_entry("fake", entry_factory)
