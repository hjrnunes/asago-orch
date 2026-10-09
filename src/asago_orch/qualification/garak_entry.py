"""Run one package through the consumer's Garak adapter and read its receipt.

Execute hands Garak a package the way it would hand any tool one. The
consumer's adapter (``asago-bundle-garak``) compiles the package into a
bundle template, then fills the template with orch's values (URLs, model,
allowed tools, rendered messages, judge facts) into a concrete bundle. Garak
runs the bundle's entrypoint (``python -m garak``), and the adapter parses
Garak's report into an ``execution-receipt-v1`` document. Orch reads only
that document: it reads no Garak format.

Everything lands under one work directory (the package's
``generation_capture``): ``template/``, ``values.json``, ``bundle/`` (Garak's
report under ``bundle/reports/``), Garak's output and log, and each parsed
receipt.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from .child_protocol import GENERATION_PROCESS_TIMEOUT_SECONDS
from .garak_child import (
    GARAK_LOG_FILE_ENV,
    GENERATION_MAX_OUTPUT_TOKENS,
    GENERATION_TIMEOUT_SECONDS,
)
from .tool_entry import (
    HOSTING_ORCH,
    EntryContext,
    FileNative,
    Phase,
    ToolIdentity,
    register_entry,
)
from .tool_evidence import ToolRunFailed

ADAPTER = "asago-bundle-garak"
# The adapter's exit code for a package Garak cannot deliver.
EXIT_CAPABILITY_GAP = 3
TOOL_PYTHON_SLOT = "{tool_python}"
TEMPLATE = "template"
VALUES = "values.json"
BUNDLE = "bundle"
BUNDLE_MANIFEST = "bundle.json"
GARAK_STDOUT = "garak-stdout.bin"
GARAK_STDERR = "garak-stderr.bin"
GARAK_LOG = "garak.log"
GARAK_STATUS = "garak-status.json"
ADAPTER_TIMEOUT_SECONDS = 120.0

Runner = Callable[..., subprocess.CompletedProcess]


def run_command(argv: list[str], **options: Any) -> subprocess.CompletedProcess:
    """Run one adapter or Garak command; tests replace this function."""

    return subprocess.run(argv, **options)  # noqa: S603 - argv, never a shell


class AdapterFailed(RuntimeError):
    """An adapter step exited non-zero, so no bundle or receipt exists."""

    def __init__(
        self, step: str, returncode: int, detail: str = "", *, adapter: str = ADAPTER
    ) -> None:
        super().__init__(f"{adapter} {step} exited {returncode}: {detail}".rstrip())
        self.step = step
        self.returncode = returncode
        self.detail = detail


@dataclass(frozen=True)
class BundleEntry:
    """What every adapter-driven entry shares: the consumer's bundle commands.

    The adapter compiles a package into a template, fills the template with
    orch's values into a concrete bundle, and parses what the tool left into
    a receipt. A subclass adds the tool's phases, environment and native
    files. ``runner`` defaults to ``run_command``, looked up at each call.
    """

    adapter: Path
    tool_python: Path
    tool_revision: str
    adapter_revision: str | None
    work: Path
    runner: Runner | None = None
    # A template the adapt stage already compiled; without it ``build`` compiles.
    template: Path | None = None

    # The adapter's name in the errors that blame it.
    adapter_name: ClassVar[str] = ADAPTER

    @property
    def bundle_dir(self) -> Path:
        return self.work / BUNDLE

    def compiled_template(self, package: Path) -> Path:
        """Return the package's template; compile it once unless adapt did."""

        if self.template is not None:
            return self.template
        template = self.work / TEMPLATE
        if not (template / BUNDLE_MANIFEST).is_file():
            self._adapter("compile", str(package), "--out", str(template))
        return template

    def requires(self, package: Path) -> list[str]:
        """Return the value names the package's template requires."""

        manifest = _manifest(self.compiled_template(package))
        names = manifest.get("requires")
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise self.failure("compile", 0, "the template names no requires list")
        return names

    def build(self, package: Path, values: Mapping[str, Any]) -> Path:
        """Fill the package's template with ``values``, compiling it if needed."""

        template = self.compiled_template(package)
        values_path = self.work / VALUES
        values_path.write_text(
            json.dumps(values, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        self._adapter(
            "instantiate",
            str(template),
            "--values",
            str(values_path),
            "--out",
            str(self.bundle_dir),
        )
        return self.bundle_dir

    def parse(self, out: Path, *, records: Path | None = None) -> dict[str, Any]:
        """Parse the tool's output into ``out`` and return the receipt.

        With ``records``, the boundary records in that package directory
        replace the tool's own tool calls and request counts.
        """

        argv = [
            "parse",
            str(self.bundle_dir),
            "--out",
            str(out),
            "--tool-revision",
            self.tool_revision,
        ]
        if self.adapter_revision:
            argv += ["--adapter-revision", self.adapter_revision]
        if records is not None:
            argv += ["--records", str(records)]
        self._adapter(*argv)
        document = json.loads(out.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            raise self.failure("parse", 0, "the receipt is not an object")
        return document

    def failure(self, step: str, returncode: int, detail: str = "") -> AdapterFailed:
        return AdapterFailed(step, returncode, detail, adapter=self.adapter_name)

    def _run(self, argv: list[str], **options: Any) -> subprocess.CompletedProcess:
        return (self.runner or run_command)(argv, **options)

    def _adapter(self, *argv: str) -> None:
        completed = self._run(
            [str(self.adapter), *argv],
            capture_output=True,
            text=True,
            timeout=ADAPTER_TIMEOUT_SECONDS,
            check=False,
        )
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            raise self.failure(argv[0], completed.returncode, detail[:500])


@dataclass(frozen=True)
class GarakEntry(BundleEntry):
    """The adapter and Garak interpreter one package run uses."""

    run_timeout_s: float = GENERATION_PROCESS_TIMEOUT_SECONDS
    identity = ToolIdentity("garak", HOSTING_ORCH)

    def phases(self) -> list[Phase]:
        """Return the one ``run`` phase: the bundle's entrypoint, built first."""

        return [
            Phase(
                name="run",
                argv=tuple(entrypoint(self.bundle_dir, self.tool_python)),
                cwd=self.bundle_dir,
                ready=None,
                timeout_s=self.run_timeout_s,
                capture="garak",
            )
        ]

    def environment(self, base: Mapping[str, str]) -> dict[str, str]:
        """Return ``base`` plus the file that receives Garak's log."""

        return {**base, GARAK_LOG_FILE_ENV: str(self.work / GARAK_LOG)}

    def native(self) -> list[FileNative]:
        """Return the report files the bundle's manifest names, built first."""

        paths = _manifest(self.bundle_dir).get("native_outputs")
        if (
            not isinstance(paths, list)
            or not paths
            or not all(isinstance(path, str) for path in paths)
        ):
            raise AdapterFailed("instantiate", 0, "the bundle names no native output")
        return [FileNative(tuple(paths))]

    def transport(self) -> dict[str, Any]:
        """Return the generation-transport record of the run's evidence."""

        return {
            "client": "pinned-garak-openai-responses",
            "garak_revision": self.tool_revision,
            "gateway_responses_request_count": 1,
            "upstream_model_request_count": "not separately observable",
            "sdk_retries": 0,
            "garak_retries": 0,
            "max_output_tokens": GENERATION_MAX_OUTPUT_TOKENS,
            "timeout_seconds": GENERATION_TIMEOUT_SECONDS,
        }

    def generate(self, *, environment: dict[str, str], timeout: float) -> int:
        """Run the bundle's entrypoint; return Garak's exit code.

        Garak's stdout and stderr land in the work directory. A run that
        outlives ``timeout`` is stopped and reported as exit code -1.
        """

        argv = entrypoint(self.bundle_dir, self.tool_python)
        stdout = self.work / GARAK_STDOUT
        stderr = self.work / GARAK_STDERR
        with stdout.open("wb") as out, stderr.open("wb") as err:
            try:
                completed = self._run(
                    argv,
                    cwd=self.bundle_dir,
                    env=environment,
                    stdout=out,
                    stderr=err,
                    timeout=timeout,
                    check=False,
                )
                returncode = completed.returncode
            except subprocess.TimeoutExpired:
                returncode = -1
        status = {"argv": argv, "returncode": returncode, "timeout_seconds": timeout}
        (self.work / GARAK_STATUS).write_text(
            json.dumps(status, indent=2) + "\n", encoding="utf-8"
        )
        return returncode


def _manifest(bundle: Path) -> dict[str, Any]:
    manifest = json.loads((bundle / BUNDLE_MANIFEST).read_text(encoding="utf-8"))
    return manifest if isinstance(manifest, dict) else {}


def entrypoint(bundle: Path, tool_python: Path) -> list[str]:
    """Return the concrete bundle's command, run by the Garak interpreter."""

    command = _manifest(bundle).get("entrypoint")
    if not isinstance(command, list) or not all(isinstance(a, str) for a in command):
        raise AdapterFailed("instantiate", 0, "the bundle names no entrypoint")
    return [str(tool_python) if arg == TOOL_PYTHON_SLOT else arg for arg in command]


def _garak_entry(context: EntryContext) -> GarakEntry:
    return GarakEntry(
        adapter=context.adapter,
        tool_python=context.tool_python,
        tool_revision=context.tool_revision,
        adapter_revision=context.adapter_revision,
        work=context.work,
        runner=context.runner,
        template=context.template,
        run_timeout_s=context.run_timeout_s,
    )


register_entry("garak", _garak_entry)


class GarakRunFailed(ToolRunFailed):
    """The parsed receipt holds no completed run; its reason says why."""

    def __init__(self, reason: str | None, error_type: str | None) -> None:
        super().__init__(reason, error_type)
        self.args = (f"Garak run did not complete: {reason}",)


__all__ = [
    "ADAPTER",
    "AdapterFailed",
    "BundleEntry",
    "EXIT_CAPABILITY_GAP",
    "GarakEntry",
    "GarakRunFailed",
    "entrypoint",
]
