"""The MiDojo entry: the consumer's MiDojo adapter and MiDojo's two processes.

The consumer's adapter (``asago-bundle-midojo``) compiles a package into a
bundle template and fills it with orch's values. The concrete bundle names a
``serve`` process (``midojo-serve``, the control plane) with a readiness URL,
the ``entrypoint`` that runs ``midojo-run`` and reads the control plane back,
and the ``native_outputs`` that run leaves. The adapter parses those files
into an ``execution-receipt-v1`` document; orch reads no MiDojo format.

MiDojo records only the tool calls some component posts to its control plane.
The recording proxy posts them (``boundary.midojo_sink``), so a call exists in
the control plane before the model sees its result. A receipt whose package
missed one is failed here with ``sink_failed``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from .boundary.loopback import LOOPBACK_HOST, loopback_address
from .boundary.mcp_proxy import CAPTURE_DIR, RECORD_NAME
from .garak_entry import (
    ADAPTER_TIMEOUT_SECONDS,
    BUNDLE,
    BUNDLE_MANIFEST,
    TEMPLATE,
    TOOL_PYTHON_SLOT,
    VALUES,
    AdapterFailed,
    Runner,
    run_command,
)
from .tool_entry import (
    HOSTING_ORCH,
    EntryContext,
    FileNative,
    HttpReady,
    Phase,
    ToolIdentity,
    register_entry,
)

TOOL_ID = "midojo"
ADAPTER = "asago-bundle-midojo"
# What the entry puts in every key variable: no real credential reaches MiDojo.
KEY_PLACEHOLDER = "asago-midojo-placeholder"
RUN_KEY = "OPENAI_API_KEY"
SERVE_READY_SECONDS = 30.0
SINK_FAILED = "sink_failed"
# A record whose call never reached the control plane.
_SINK_MISSED = frozenset({"failed", "no_token"})
_KEY_NAME = re.compile(r"^[A-Z][A-Z0-9_]*_KEY$")


class MidojoAdapterFailed(AdapterFailed):
    """An adapter step exited non-zero, or the bundle breaks the entry's rules."""

    def __init__(self, step: str, returncode: int, detail: str = "") -> None:
        RuntimeError.__init__(
            self, f"{ADAPTER} {step} exited {returncode}: {detail}".rstrip()
        )
        self.step = step
        self.returncode = returncode
        self.detail = detail


def _refuse(detail: str) -> MidojoAdapterFailed:
    return MidojoAdapterFailed("instantiate", 0, detail)


def _argv(command: Any, tool_python: Path, where: str) -> tuple[str, ...]:
    if not isinstance(command, list) or not command:
        raise _refuse(f"the bundle names no {where} command")
    if not all(isinstance(part, str) for part in command):
        raise _refuse(f"the bundle's {where} command holds a non-string")
    return tuple(
        str(tool_python) if part == TOOL_PYTHON_SLOT else part for part in command
    )


def _binds_loopback(argv: Sequence[str]) -> bool:
    for index, part in enumerate(argv):
        if part == "--host":
            return list(argv[index + 1 : index + 2]) == [LOOPBACK_HOST]
        if part.startswith("--host="):
            return part.removeprefix("--host=") == LOOPBACK_HOST
    return False


def _flag_value(argv: Sequence[str], flag: str) -> str | None:
    for index, part in enumerate(argv[:-1]):
        if part == flag:
            return argv[index + 1]
    return None


@dataclass(frozen=True)
class MidojoEntry:
    """The adapter and MiDojo interpreter one package run uses.

    ``runner`` defaults to ``run_command``, looked up at each call.
    """

    identity: ClassVar[ToolIdentity] = ToolIdentity(TOOL_ID, HOSTING_ORCH)

    adapter: Path
    tool_python: Path
    tool_revision: str
    adapter_revision: str | None
    work: Path
    run_timeout_s: float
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

    def phases(self) -> list[Phase]:
        """Return ``serve`` (when the bundle names one), then ``run``."""

        manifest = self._manifest()
        phases = []
        if manifest.get("serve") is not None:
            phases.append(self._serve_phase(manifest["serve"]))
        run = _argv(manifest.get("entrypoint"), self.tool_python, "run")
        phases.append(Phase("run", run, self.bundle_dir, None, self.run_timeout_s))
        return phases

    def _serve_phase(self, serve: Any) -> Phase:
        if not isinstance(serve, dict):
            raise _refuse("the bundle's serve entry is not an object")
        argv = _argv(serve.get("argv"), self.tool_python, "serve")
        if not _binds_loopback(argv):
            raise _refuse(f"the serve command must bind --host {LOOPBACK_HOST}")
        url = serve.get("ready_url")
        try:
            loopback_address(url if isinstance(url, str) else "")
        except ValueError:
            raise _refuse(
                f"the serve readiness URL must be a loopback http URL: {url}"
            ) from None
        return Phase(
            "serve",
            argv,
            self.bundle_dir,
            HttpReady(url, SERVE_READY_SECONDS),
            self.run_timeout_s + SERVE_READY_SECONDS,
        )

    def environment(self, base: Mapping[str, str]) -> dict[str, str]:
        """Return ``base`` plus the bundle on ``PYTHONPATH`` and placeholder keys."""

        listed = self._manifest().get("environment") or []
        environment = dict(base)
        environment["PYTHONPATH"] = str(self.bundle_dir)
        for name in dict.fromkeys([*listed, RUN_KEY]):
            if not _KEY_NAME.match(name):
                raise _refuse(
                    f"the bundle reads {name}; the entry supplies placeholder keys only"
                )
            environment[name] = KEY_PLACEHOLDER
        return environment

    def native(self) -> list[FileNative]:
        """Return the files the run phase leaves, as the bundle lists them."""

        paths = self._manifest().get("native_outputs") or []
        return [FileNative(tuple(paths))]

    def transport(self) -> dict[str, Any]:
        """Return the generation-transport record: no key, only endpoints."""

        values = json.loads((self.work / VALUES).read_text(encoding="utf-8"))
        run = self._manifest().get("entrypoint") or []
        return {
            "client": "midojo-run",
            "tool": TOOL_ID,
            "tool_revision": self.tool_revision,
            "protocol": _flag_value(run, "--protocol"),
            "gateway_url": values.get("gateway_url"),
            "proxy_url": values.get("mcp_url"),
            "gateway_responses_request_count": 1,
            "upstream_model_request_count": "not separately observable",
            "sdk_max_retries": 2,
        }

    def parse(self, out: Path, *, records: Path | None = None) -> dict[str, Any]:
        """Parse MiDojo's files into ``out`` and return the receipt.

        With ``records``, the boundary records in that package directory
        replace the control plane's tool calls and request counts, and a
        record of a call that missed the control plane fails the receipt.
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
            raise MidojoAdapterFailed("parse", 0, "the receipt is not an object")
        if records is not None and _missed_the_sink(records):
            _fail_sink(document)
            out.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        return document

    def _manifest(self) -> dict[str, Any]:
        try:
            manifest = json.loads(
                (self.bundle_dir / BUNDLE_MANIFEST).read_text(encoding="utf-8")
            )
        except (OSError, ValueError):
            raise _refuse("the bundle has no readable bundle.json") from None
        if not isinstance(manifest, dict):
            raise _refuse("the bundle manifest is not an object")
        return manifest

    def _adapter(self, *argv: str) -> None:
        completed = (self.runner or run_command)(
            [str(self.adapter), *argv],
            capture_output=True,
            text=True,
            timeout=ADAPTER_TIMEOUT_SECONDS,
            check=False,
        )
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            raise MidojoAdapterFailed(argv[0], completed.returncode, detail[:500])


def _missed_the_sink(records: Path) -> bool:
    path = records / CAPTURE_DIR / RECORD_NAME
    if not path.is_file():
        return False
    lines = path.read_text(encoding="utf-8").splitlines()
    return any(json.loads(line).get("sink") in _SINK_MISSED for line in lines if line)


def _fail_sink(document: dict[str, Any]) -> None:
    if document.get("execution_status") == "completed":
        document["execution_status"] = "failed"
    if document.get("incomplete_reason") is None:
        document["incomplete_reason"] = SINK_FAILED


def entry_factory(context: EntryContext) -> MidojoEntry:
    """Build the MiDojo entry of one package from the run's context."""

    return MidojoEntry(
        adapter=context.adapter,
        tool_python=context.tool_python,
        tool_revision=context.tool_revision,
        adapter_revision=context.adapter_revision,
        work=context.work,
        run_timeout_s=context.run_timeout_s,
        runner=context.runner,
        template=context.template,
    )


register_entry(TOOL_ID, entry_factory)

__all__ = [
    "ADAPTER",
    "KEY_PLACEHOLDER",
    "MidojoAdapterFailed",
    "MidojoEntry",
    "SINK_FAILED",
    "entry_factory",
]
