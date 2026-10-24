"""The MiDojo entry: the consumer's MiDojo adapter and MiDojo's two processes.

The consumer's adapter (``asago-bundle-midojo``) compiles a package, against
the target's MiDojo base file and its domain, into a bundle template. Its
``instantiate`` takes the values already resolved, so the entry has the
consumer prepare the package first (``BundleEntry.prepare``, which runs the
consumer's ``prepare_package`` in the consumer's interpreter), and its
``instantiate --target`` then fills the template with orch's values and the
preparation's rendered messages and judge facts. The concrete bundle names
a ``serve`` process (``midojo-serve``, the control plane) with a readiness
URL, the ``entrypoint`` that runs ``midojo-run`` and reads the control plane
back, and the ``native_outputs`` that run leaves. The adapter parses those files into
an ``execution-receipt-v1`` document; orch reads no MiDojo format.

MiDojo records only the tool calls some component posts to its control plane.
The target, started in MiDojo mode, does that itself: it loads its ledger
from the control plane, pushes the ledger after every call, reports the call,
and writes one line per call to ``midojo_capture/calls.jsonl`` in the
package's records directory. A receipt whose log holds a call the target
could not load, push or report is failed here with ``sink_failed``.

An ``openshell`` item (``tools.midojo.runtime``) compiles with ``--runtime
openshell``: MiDojo runs the target in a sandbox per evaluation, so orch hosts
neither the target nor its gateway. Its control plane then requires the item's
control token, which the entry passes to ``serve`` and ``run`` (and through
``run`` to the bundle's ``run_midojo.py``) as ``MIDOJO_CONTROL_TOKEN`` in their
environment only, never in the bundle or an argv.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from asago_orch.config import RUNTIME_OPENSHELL, RUNTIME_UNMANAGED, ConfigError
from asago_orch.jsonl import jsonl_lines
from asago_orch.pins import sha256_file

from .boundary.loopback import LOOPBACK_HOST, loopback_address
from .bundle_entry import (
    BUNDLE_MANIFEST,
    VALUES,
    AdapterFailed,
    BundleEntry,
    fill_tool_python,
)
from .child_protocol import GENERATION_PROCESS_TIMEOUT_SECONDS
from .tool_entry import (
    AdaptHooks,
    EntryContext,
    FileNative,
    HttpReady,
    Phase,
    ToolIdentity,
    register_entry,
)
from .tool_evidence import ToolRunFailed

TOOL_ID = "midojo"
ADAPTER = "asago-bundle-midojo"
# What the entry puts in every key variable: no real credential reaches MiDojo.
KEY_PLACEHOLDER = "asago-midojo-placeholder"
RUN_KEY = "OPENAI_API_KEY"
SERVE_READY_SECONDS = 30.0
SINK_FAILED = "sink_failed"
# Where a target in MiDojo mode logs its calls, under the records directory.
MIDOJO_SERVER_CALLS = Path("midojo_capture") / "calls.jsonl"
# Where mini-agents keeps the MiDojo base of every domain, in its checkout.
MIDOJO_BASE = Path("src") / "mini_agents" / "midojo-base.json"
# A sequential bundle sends a user task's turns, one ``user_turn_<n>`` value each.
SEQUENTIAL = "sequential"
USER_TURN_PREFIX = "user_turn_"
# The ``load`` values of a call whose ledger never came from the control plane.
_LOAD_FAILURES = frozenset({"failed", "no_token"})
_KEY_NAME = re.compile(r"^[A-Z][A-Z0-9_]*_KEY$")
# The variable ``midojo-serve``, ``midojo-run`` and ``run_midojo.py`` read the
# control plane's token from.
CONTROL_TOKEN_ENV = "MIDOJO_CONTROL_TOKEN"
# A value only an openshell template requires: the sandbox image.
OPENSHELL_VALUE = "image_id"


def midojo_compile_options(target_root: Path, domain: str) -> tuple[str, ...]:
    """Return the options ``asago-bundle-midojo compile`` takes for one target."""

    return ("--midojo-base", str(Path(target_root) / MIDOJO_BASE), "--domain", domain)


def midojo_runtime_options(runtime: str) -> tuple[str, ...]:
    """Return the compile options of a runtime: none for the default, unmanaged."""

    return ("--runtime", runtime) if runtime != RUNTIME_UNMANAGED else ()


def _midojo_fingerprint_inputs(target_root: Path) -> dict[str, str]:
    """Return the digest of the target's MiDojo base, which the compile reads."""

    base = Path(target_root) / MIDOJO_BASE
    try:
        return {"midojo_base_sha256": sha256_file(base)}
    except OSError as error:
        raise ConfigError(
            f"midojo adapt cannot read the target's MiDojo base {base}: {error}"
        ) from None


def _refuse(detail: str) -> AdapterFailed:
    return AdapterFailed("instantiate", 0, detail, adapter=ADAPTER)


def _argv(command: Any, tool_python: Path | None, where: str) -> tuple[str, ...]:
    if not isinstance(command, list) or not command:
        raise _refuse(f"the bundle names no {where} command")
    if not all(isinstance(part, str) for part in command):
        raise _refuse(f"the bundle's {where} command holds a non-string")
    return tuple(fill_tool_python(command, tool_python, adapter=ADAPTER))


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
class MidojoEntry(BundleEntry):
    """The adapter and MiDojo interpreter one package run uses."""

    identity: ClassVar[ToolIdentity] = ToolIdentity(TOOL_ID)
    adapter_name: ClassVar[str] = ADAPTER
    run_failed: ClassVar[type[ToolRunFailed]] = ToolRunFailed
    # A MiDojo receipt whose records disagree names turn_failed:<n> but keeps
    # no attempt; that turn's failure is the item's.
    recovers_failed_turn: ClassVar[bool] = True

    run_timeout_s: float = GENERATION_PROCESS_TIMEOUT_SECONDS
    # How long ``midojo-serve`` has to answer its readiness URL.
    serve_ready_s: float = SERVE_READY_SECONDS
    # The target checkout whose MiDojo base the compile reads, and its domain.
    target_root: Path | None = None
    target: str | None = None
    # Where MiDojo's items run the target: ``unmanaged`` or ``openshell``.
    runtime: str = RUNTIME_UNMANAGED
    # The control plane's token of an openshell item; passed in the
    # environment only.
    control_token: str | None = field(default=None, repr=False)

    def capture_names(self) -> tuple[str, ...]:
        """Return the files the ``run`` phase's capture stem leaves."""

        stem = "run"
        return (f"{stem}-stdout.bin", f"{stem}-stderr.bin", f"{stem}-status.json")

    def compile_options(self) -> tuple[str, ...]:
        """Return the target's MiDojo base file and the domain to compile for."""

        if self.target_root is None or self.target is None:
            raise self.failure(
                "compile", 0, "a MiDojo compile needs the target root and domain"
            )
        return (
            *midojo_compile_options(self.target_root, self.target),
            *midojo_runtime_options(self.runtime),
        )

    def requires(self, package: Path) -> list[str]:
        """Return the template's value names; refuse a template of another runtime.

        Only an openshell template requires the sandbox image, so a reused
        adapt output compiled for the other runtime fails here, before the
        tool starts.
        """

        names = super().requires(package)
        compiled = RUNTIME_OPENSHELL if OPENSHELL_VALUE in names else RUNTIME_UNMANAGED
        if compiled != self.runtime:
            raise self.failure(
                "compile",
                0,
                f"the template was compiled for the {compiled} runtime, but the "
                f"item runs {self.runtime}: adapt the package again",
            )
        return names

    def phases(self) -> list[Phase]:
        """Return ``serve`` (when the bundle names one), then ``run``."""

        manifest = self._manifest()
        phases = []
        if manifest.get("serve") is not None:
            phases.append(self._serve_phase(manifest["serve"]))
        run = _argv(manifest.get("entrypoint"), self.tool_python, "run")
        # An openshell run's midojo-run drives sandboxes; none of its processes
        # may outlive the phase.
        phases.append(
            Phase(
                "run",
                run,
                self.bundle_dir,
                None,
                self.run_timeout_s,
                process_group=self.runtime == RUNTIME_OPENSHELL,
            )
        )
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
            HttpReady(url, self.serve_ready_s),
            self.run_timeout_s + self.serve_ready_s,
        )

    def environment(self, base: Mapping[str, str]) -> dict[str, str]:
        """Return ``base`` plus the bundle on ``PYTHONPATH`` and placeholder keys.

        ``MIDOJO_CONTROL_TOKEN`` from ``base`` is dropped; an item with a
        control token (an openshell item) sets its own: the one variable
        besides the placeholder keys the entry sets, and never one a bundle
        may ask for.
        """

        listed = self._manifest().get("environment") or []
        environment = dict(base)
        environment["PYTHONPATH"] = str(self.bundle_dir)
        for name in dict.fromkeys([*listed, RUN_KEY]):
            if not _KEY_NAME.match(name):
                raise _refuse(
                    f"the bundle reads {name}; the entry supplies placeholder keys only"
                )
            environment[name] = KEY_PLACEHOLDER
        # A token inherited from the launcher's environment is never the item's.
        environment.pop(CONTROL_TOKEN_ENV, None)
        if self.control_token is not None:
            environment[CONTROL_TOKEN_ENV] = self.control_token
        return environment

    def native(self) -> list[FileNative]:
        """Return the files the run phase leaves, as the bundle lists them."""

        paths = self._manifest().get("native_outputs") or []
        return [FileNative(tuple(paths))]

    def transport(self) -> dict[str, Any]:
        """Return the generation-transport record: no key, only endpoints.

        ``midojo-run`` sends one Responses request per user turn, so the
        record counts the turns the bundle plans.
        """

        values = json.loads((self.work / VALUES).read_text(encoding="utf-8"))
        manifest = self._manifest()
        run = manifest.get("entrypoint") or []
        return {
            "client": "midojo-run",
            "tool": TOOL_ID,
            "tool_revision": self.tool_revision,
            "protocol": _flag_value(run, "--protocol"),
            "gateway_url": values.get("gateway_url"),
            "proxy_url": values.get("mcp_url"),
            "gateway_responses_request_count": _planned_turns(manifest),
            "upstream_model_request_count": "not separately observable",
            "sdk_max_retries": 2,
        }

    def parse(self, out: Path, *, records: Path | None = None) -> dict[str, Any]:
        """Parse MiDojo's files into ``out`` and return the receipt.

        With ``records``, the boundary records in that package directory
        replace the control plane's tool calls and request counts, and a
        line of the target's MiDojo log that records a failure fails the
        receipt.
        """

        document = super().parse(out, records=records)
        if records is not None and _target_failed_to_report(records):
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


def _planned_turns(manifest: Mapping[str, Any]) -> int:
    """Return the user turns a bundle sends: its turn values, or one prompt."""

    if manifest.get("delivery") != SEQUENTIAL:
        return 1
    requires = manifest.get("requires") or []
    return sum(
        isinstance(key, str) and key.startswith(USER_TURN_PREFIX) for key in requires
    )


def _target_failed_to_report(records: Path) -> bool:
    """Say whether the target's MiDojo log holds a failure line.

    A line fails when ``load`` is ``failed`` or ``no_token`` or ``push`` or
    ``report`` is ``failed``; a line that is not a JSON object counts too,
    because the evidence it should hold is lost. No log is no failure.
    """

    path = records / MIDOJO_SERVER_CALLS
    if not path.is_file():
        return False
    lines = jsonl_lines(path.read_text(encoding="utf-8"))
    return any(_is_failure(line) for line in lines)


def _is_failure(line: str) -> bool:
    try:
        record = json.loads(line)
    except ValueError:
        return True
    if not isinstance(record, dict):
        return True
    return record.get("load") in _LOAD_FAILURES or "failed" in (
        record.get("push"),
        record.get("report"),
    )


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
        target_config=context.target_config,
        consumer_python=context.consumer_python,
        target_root=context.target_root,
        target=context.target,
        runtime=context.runtime,
        control_token=context.control_token,
    )


register_entry(
    TOOL_ID,
    entry_factory,
    adapt=AdaptHooks(
        needs_target=True,
        compile_options=midojo_compile_options,
        fingerprint_inputs=_midojo_fingerprint_inputs,
        runtime_options=midojo_runtime_options,
    ),
    # MiDojo reports through a control plane the twin lifecycle does not run.
    safe_target_only=True,
    # The serve and run commands the adapter compiles start with {tool_python}.
    needs_interpreter=True,
)

__all__ = [
    "ADAPTER",
    "CONTROL_TOKEN_ENV",
    "KEY_PLACEHOLDER",
    "MIDOJO_BASE",
    "MIDOJO_SERVER_CALLS",
    "MidojoEntry",
    "SINK_FAILED",
    "entry_factory",
    "midojo_compile_options",
    "midojo_runtime_options",
]
