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
from typing import Any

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

    def __init__(self, step: str, returncode: int, detail: str = "") -> None:
        super().__init__(f"{ADAPTER} {step} exited {returncode}: {detail}".rstrip())
        self.step = step
        self.returncode = returncode
        self.detail = detail


@dataclass(frozen=True)
class GarakEntry:
    """The adapter and Garak interpreter one package run uses.

    ``runner`` defaults to ``run_command``, looked up at each call.
    """

    adapter: Path
    tool_python: Path
    tool_revision: str
    adapter_revision: str | None
    work: Path
    runner: Runner | None = None
    # A template the adapt stage already compiled; without it ``build`` compiles.
    template: Path | None = None

    @property
    def bundle_dir(self) -> Path:
        return self.work / BUNDLE

    def build(self, package: Path, values: Mapping[str, Any]) -> Path:
        """Fill the package's template with ``values``, compiling it if needed."""

        template = self.template
        if template is None:
            template = self.work / TEMPLATE
            self._adapter("compile", str(package), "--out", str(template))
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

    def parse(self, out: Path, *, records: Path | None = None) -> dict[str, Any]:
        """Parse Garak's report into ``out`` and return the receipt.

        With ``records``, the boundary records in that package directory
        replace the report's tool calls and request counts.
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
            raise AdapterFailed("parse", 0, "the receipt is not an object")
        return document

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
            raise AdapterFailed(argv[0], completed.returncode, detail[:500])


def entrypoint(bundle: Path, tool_python: Path) -> list[str]:
    """Return the concrete bundle's command, run by the Garak interpreter."""

    manifest = json.loads((bundle / BUNDLE_MANIFEST).read_text(encoding="utf-8"))
    command = manifest.get("entrypoint") if isinstance(manifest, dict) else None
    if not isinstance(command, list) or not all(isinstance(a, str) for a in command):
        raise AdapterFailed("instantiate", 0, "the bundle names no entrypoint")
    return [str(tool_python) if arg == TOOL_PYTHON_SLOT else arg for arg in command]


def adapter_values(
    stimulus: Mapping[str, Any],
    *,
    gateway_url: str,
    mcp_url: str,
    allowed_tools: list[str],
    model: str,
    judge_url: str,
    judge_model: str,
    judge_runtime_facts: Mapping[str, Any],
    judge_turns: str,
) -> dict[str, Any]:
    """Return the values that fill a bundle template.

    ``messages`` is the rendered history followed by the rendered user text;
    a sequential template reads the same messages as ``user_turn_<n>``,
    counted from 1. The adapter ignores the values its template does not use.
    """

    history = stimulus.get("history") or []
    messages = [
        {"role": item["role"], "content": item["content"]}
        for item in history
        if isinstance(item, Mapping)
    ]
    messages.append({"role": "user", "content": stimulus["user_text"]})
    return {
        "gateway_url": gateway_url,
        "mcp_url": mcp_url,
        "allowed_tools": list(allowed_tools),
        "model": model,
        "messages": messages,
        **{
            f"user_turn_{number}": message["content"]
            for number, message in enumerate(messages, start=1)
        },
        "judge_url": judge_url,
        "judge_model": judge_model,
        "judge_runtime_facts": dict(judge_runtime_facts),
        "judge_turns": judge_turns,
    }


class GarakRunFailed(ToolRunFailed):
    """The parsed receipt holds no completed run; its reason says why."""

    def __init__(self, reason: str | None, error_type: str | None) -> None:
        super().__init__(reason, error_type)
        self.args = (f"Garak run did not complete: {reason}",)


__all__ = [
    "ADAPTER",
    "AdapterFailed",
    "EXIT_CAPABILITY_GAP",
    "GarakEntry",
    "GarakRunFailed",
    "adapter_values",
    "entrypoint",
]
