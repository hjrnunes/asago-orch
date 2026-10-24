"""The orch-side entry of ``fakebench``, a tool only test configuration names.

Configuration registers it with ``tools.fakebench.entry:
fake_third_tool.entry``; importing this module registers the ``fakebench``
entry. It is built on ``bundle_entry.BundleEntry``, as the Garak and MiDojo
entries are: the adapter compiles, instantiates and parses, and this entry
adds the one ``run`` phase (the bundle's ``entrypoint``, a shell script run as
written, with no tool interpreter), the capture files and the native files.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
from typing import Any, ClassVar

from asago_orch.qualification.bundle_entry import (
    AdapterFailed,
    BundleEntry,
    fill_tool_python,
    read_manifest,
)
from asago_orch.qualification.child_protocol import GENERATION_PROCESS_TIMEOUT_SECONDS
from asago_orch.qualification.tool_entry import (
    EntryContext,
    FileNative,
    Phase,
    ToolIdentity,
    register_entry,
)
from asago_orch.qualification.tool_evidence import ToolRunFailed

TOOL_ID = "fakebench"
ADAPTER = "fakebench-adapter"
CAPTURE = "run"


@dataclass(frozen=True)
class FakebenchEntry(BundleEntry):
    """The adapter and command one ``fakebench`` package run uses."""

    identity: ClassVar[ToolIdentity] = ToolIdentity(TOOL_ID)
    adapter_name: ClassVar[str] = ADAPTER
    run_failed: ClassVar[type[ToolRunFailed]] = ToolRunFailed

    run_timeout_s: float = GENERATION_PROCESS_TIMEOUT_SECONDS

    def capture_names(self) -> tuple[str, ...]:
        return (
            f"{CAPTURE}-stdout.bin",
            f"{CAPTURE}-stderr.bin",
            f"{CAPTURE}-status.json",
        )

    def phases(self) -> list[Phase]:
        """Return the one ``run`` phase: the bundle's entrypoint.

        The command holds no ``{tool_python}`` slot, so it runs as written
        although the tool names no interpreter.
        """

        command = read_manifest(self.bundle_dir).get("entrypoint")
        if not isinstance(command, list) or not all(
            isinstance(a, str) for a in command
        ):
            raise AdapterFailed(
                "instantiate", 0, "the bundle names no entrypoint", adapter=ADAPTER
            )
        return [
            Phase(
                name="run",
                argv=tuple(
                    fill_tool_python(command, self.tool_python, adapter=ADAPTER)
                ),
                cwd=self.bundle_dir,
                ready=None,
                timeout_s=self.run_timeout_s,
                capture=CAPTURE,
            )
        ]

    def environment(self, base: Mapping[str, str]) -> dict[str, str]:
        return dict(base)

    def native(self) -> list[FileNative]:
        paths = read_manifest(self.bundle_dir).get("native_outputs") or []
        return [FileNative(tuple(paths))]

    def transport(self) -> dict[str, Any]:
        return {
            "client": TOOL_ID,
            "tool": TOOL_ID,
            "tool_revision": self.tool_revision,
            "gateway_responses_request_count": 1,
            "upstream_model_request_count": "not separately observable",
        }


def entry_factory(context: EntryContext) -> FakebenchEntry:
    """Build the entry of one package from the run's context."""

    return FakebenchEntry(
        adapter=context.adapter,
        tool_python=context.tool_python,
        tool_revision=context.tool_revision,
        adapter_revision=context.adapter_revision,
        work=context.work,
        runner=context.runner,
        template=context.template,
        target_config=context.target_config,
        consumer_python=context.consumer_python,
        run_timeout_s=context.run_timeout_s,
    )


register_entry(TOOL_ID, entry_factory)


__all__ = ["ADAPTER", "FakebenchEntry", "TOOL_ID", "entry_factory"]
