"""The protocol a tool's orch-side entry implements.

Execute hands a package to a tool the same way for every tool: the entry
has the consumer prepare the package against the target, fills the tool's
bundle template from that preparation and orch's values, lists the processes
to run, and parses what they leave into an ``execution-receipt-v1`` document.
A one-shot tool (Garak, and MiDojo, whose episode runner serves its own
control plane) has a single ``run`` phase. A tool that needs a server first
has a ``serve`` phase that must answer a readiness URL before the ``run``
phase starts. The phase runner stops the ``serve`` process
on every path.

Native output is read from files the ``run`` phase writes under the bundle;
an entry declares them with ``FileNative``. ``parse`` runs offline.

``phases()`` reads the concrete bundle's manifest, so call ``build`` first
(or, for an entry whose adapter writes the bundle while it prepares,
``prepare``).
This module imports nothing from orch at run time (``ToolRunFailed``,
``JudgeEndpoint`` and ``Preparation`` are type-checking imports), so any
layer can import it.
"""

from __future__ import annotations

import importlib
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

if TYPE_CHECKING:
    from asago_orch.config import Target

    from .interceptor_service import InterceptorEndpoint
    from .judge_service import JudgeEndpoint
    from .preparation import Preparation
    from .tool_evidence import ToolRunFailed

PHASE_SERVE = "serve"
PHASE_RUN = "run"
PHASE_NAMES = (PHASE_SERVE, PHASE_RUN)

# A tool whose server never answered its readiness URL; the run phase did not start.
TOOL_NOT_READY = "tool_not_ready"


@dataclass(frozen=True)
class HttpReady:
    """A phase is ready when ``GET url`` answers 2xx within ``timeout_s``."""

    url: str
    timeout_s: float


@dataclass(frozen=True)
class Phase:
    """One process the runner starts, with any ``{tool_python}`` already filled.

    ``capture`` is the stem of the files the runner writes beside the bundle:
    ``<stem>-stdout.bin``, ``<stem>-stderr.bin`` and ``<stem>-status.json``
    (``{argv, returncode, timeout_seconds}``). It defaults to the phase name.
    ``process_group`` runs a ``run`` phase in a session of its own and, when
    it ends, times out or the runner is interrupted, stops every process of
    that group before the runner returns or raises: none of its children
    outlive it.
    """

    name: str
    argv: tuple[str, ...]
    cwd: Path
    ready: HttpReady | None
    timeout_s: float
    capture: str | None = None
    process_group: bool = False

    def __post_init__(self) -> None:
        if self.name not in PHASE_NAMES:
            raise ValueError(f"phase name must be one of {PHASE_NAMES}: {self.name!r}")
        if not self.argv:
            raise ValueError(f"phase {self.name} needs an argv")
        if self.ready is not None and self.name != PHASE_SERVE:
            raise ValueError("only a serve phase has a ready check")
        if self.process_group and self.name != PHASE_RUN:
            raise ValueError("only a run phase runs in a process group of its own")

    @property
    def capture_stem(self) -> str:
        return self.capture or self.name


@dataclass(frozen=True)
class FileNative:
    """Native output files, as paths under the concrete bundle."""

    paths: tuple[str, ...]


@dataclass(frozen=True)
class ToolIdentity:
    """The tool id the receipt carries."""

    tool_id: str


@runtime_checkable
class ToolEntry(Protocol):
    identity: ToolIdentity
    # What the launcher raises when the tool's run or its evidence fails.
    run_failed: type[ToolRunFailed]
    # Whether ``prepare`` also writes the concrete bundle, so ``build`` is not
    # called.
    prepares_in_instantiate: bool

    def prepare(
        self,
        package: Path,
        *,
        port: int | None,
        run: Mapping[str, Any] | None = None,
        target_call: bool = True,
    ) -> Preparation:
        """Have the consumer prepare the package against the target.

        ``port`` fills ``{port}`` in the target config's endpoint URLs, ``run``
        holds the run settings an adapter that prepares in its instantiate
        reads, and ``target_call`` False sends no setup call.
        """
        ...

    def requires(self, package: Path) -> Sequence[str]:
        """Return the value names the package's template requires.

        The launcher calls this before ``build`` to know which values to supply.
        """
        ...

    def build(self, package: Path, values: Mapping[str, Any]) -> Path:
        """Fill the package's template with ``values``; return the concrete bundle."""
        ...

    def phases(self) -> Sequence[Phase]:
        """Return the processes to run, ending in the ``run`` phase."""
        ...

    def capture_names(self) -> Sequence[str]:
        """Return the file names the ``run`` phase's capture leaves in ``work``."""
        ...

    def environment(self, base: Mapping[str, str]) -> dict[str, str]:
        """Return the phases' environment: ``base`` plus the tool's own variables."""
        ...

    def native(self) -> Sequence[FileNative]:
        """Return the native output files the ``run`` phase leaves."""
        ...

    def transport(self) -> dict[str, Any]:
        """Return the generation-transport record of the run's evidence."""
        ...

    def parse(self, out: Path, *, records: Path | None = None) -> dict[str, Any]:
        """Parse the tool's output into ``out``; return the receipt document.

        With ``records``, the boundary records in that package directory
        replace the tool's own tool calls and request counts.
        """
        ...


@dataclass(frozen=True)
class EntryContext:
    """What a factory needs to build one package's entry."""

    adapter: Path
    adapter_revision: str | None
    # None for a tool that names no interpreter: its command runs as written.
    tool_python: Path | None
    tool_checkout: Path
    tool_revision: str
    # The package's ``generation_capture`` directory.
    work: Path
    run_timeout_s: float
    # A template the adapt stage already compiled; without it ``build`` compiles.
    template: Path | None = None
    runner: Callable[..., Any] | None = None
    # The target checkout and the target (its domain) the package runs against.
    target_root: Path | None = None
    target: str | None = None
    # The target's ``target.yaml``, which the adapter's instantiate reads, and
    # the consumer's interpreter, which prepares a package for an adapter whose
    # instantiate does not.
    target_config: Path | None = None
    consumer_python: Path | None = None
    # The target's ``tools-list.json`` and ``runtime-spec.yaml``, which may lie
    # in another repository than its ``target.yaml``; None when not given.
    target_declarations: tuple[Path, Path] | None = None
    # The turns of a sequential stimulus the judge grades: ``final`` or ``all``.
    judge_turns: str = "final"
    # Where the tool runs the target: ``unmanaged`` (orch hosts it) or ``openshell``.
    runtime: str = "unmanaged"
    # The judge service a reply item's grading asks, when the launcher runs one.
    judge_service: JudgeEndpoint | None = None
    # The interceptor service a remote item's tool run dials, when the launcher
    # runs one; None keeps the interceptor in the tool's own process.
    interceptor: InterceptorEndpoint | None = None


EntryFactory = Callable[[EntryContext], ToolEntry]


@dataclass(frozen=True)
class AdaptHooks:
    """What a tool's compile needs from orch, beyond the package.

    ``needs_target`` makes the adapt stage refuse a selection without a
    target. A tool whose compile reads the target only for some packages
    leaves it False and accepts ``None``: ``compile_options`` then returns the
    options of a run without one. ``compile_options`` maps the target and a
    package's compile-inputs directory to extra ``compile`` arguments that
    read that directory; it has no side effect, so a plan can show them.
    ``stage_compile_inputs`` fills that directory for the target right before
    the compile runs, and may raise ``OSError``. ``fingerprint_inputs`` maps
    the target to extra entries of the adapt stage's fingerprint; it sees the
    target only, never the run's directory, so an output stays reusable
    across runs. ``runtime_options``
    maps the tool's configured runtime (``tools.<id>.runtime``) to extra
    ``compile`` arguments; a tool without it runs only the default runtime.
    ``judge_turns_options`` maps the turns the judge grades (execute's
    ``judge_turns``) to extra ``compile`` arguments, for a tool whose compile
    fixes them. ``runtime_gap`` maps a runtime and the target to why the
    tool cannot run the target's items of that runtime (None when it can):
    every such item is a capability gap, recorded without a compile.
    ``openshell_hosts_target`` says an openshell item sandboxes the tool's
    agent alone: orch still starts the target and the MCP recording proxy on
    the host. Without it, the tool runs the target in the sandbox.
    """

    needs_target: bool = False
    compile_options: Callable[[Target | None, Path], tuple[str, ...]] | None = None
    stage_compile_inputs: Callable[[Target | None, Path], None] | None = None
    fingerprint_inputs: Callable[[Target | None], Mapping[str, str]] | None = None
    runtime_options: Callable[[str], tuple[str, ...]] | None = None
    judge_turns_options: Callable[[str], tuple[str, ...]] | None = None
    runtime_gap: Callable[[str, Target], str | None] | None = None
    openshell_hosts_target: bool = False


_DEFAULT_ADAPT = AdaptHooks()


class UnknownTool(LookupError):
    """No entry is registered for the tool id."""


class AlreadyRegistered(ValueError):
    """An entry is already registered for the tool id."""


_FACTORIES: dict[str, EntryFactory] = {}
_ADAPT: dict[str, AdaptHooks] = {}
# Tool ids whose adapter compiles a command that runs ``{tool_python}``.
_NEEDS_INTERPRETER: set[str] = set()
# Tool id -> the module that registers it on import, loaded on first use.
_BUILTIN: dict[str, str] = {
    "garak": "asago_orch.qualification.garak_entry",
    "midojo": "asago_orch.qualification.midojo_entry",
}


def register_entry(
    tool_id: str,
    factory: EntryFactory,
    *,
    adapt: AdaptHooks = _DEFAULT_ADAPT,
    needs_interpreter: bool = False,
) -> None:
    """Register the factory of a tool's entries; a tool id registers once.

    ``needs_interpreter`` declares that the command the tool's adapter
    compiles runs ``{tool_python}``: execute without an adapt stage, which has
    no template to read, refuses at stage start a tool that names no
    interpreter. It reads the trait through :func:`needs_interpreter`.
    """

    if tool_id in _FACTORIES:
        raise AlreadyRegistered(f"an entry is already registered for tool '{tool_id}'")
    _FACTORIES[tool_id] = factory
    _ADAPT[tool_id] = adapt
    if needs_interpreter:
        _NEEDS_INTERPRETER.add(tool_id)


def entry_for(tool_id: str, module: str | None = None) -> EntryFactory:
    """Return the factory of a tool's entries, or raise ``UnknownTool``.

    ``module`` is the entry module the configuration names for the tool
    (``tools.<id>.entry``); importing it registers the tool. Without it, the
    built-in module of ``garak`` or ``midojo`` is imported.
    """

    _load(tool_id, module)
    return _FACTORIES[tool_id]


def adapt_hooks(tool_id: str, module: str | None = None) -> AdaptHooks:
    """Return what the tool's compile needs, or raise ``UnknownTool``.

    ``module`` is imported as ``entry_for`` imports it.
    """

    _load(tool_id, module)
    return _ADAPT[tool_id]


def needs_interpreter(tool_id: str, module: str | None = None) -> bool:
    """Return whether the command the tool's adapter compiles runs ``{tool_python}``.

    Raises ``UnknownTool`` as ``entry_for`` does; ``module`` is imported as
    ``entry_for`` imports it.
    """

    _load(tool_id, module)
    return tool_id in _NEEDS_INTERPRETER


def _load(tool_id: str, module: str | None) -> None:
    if module is not None:
        _import_entry_module(tool_id, module)
    elif tool_id not in _FACTORIES and tool_id in _BUILTIN:
        importlib.import_module(_BUILTIN[tool_id])
    if tool_id not in _FACTORIES:
        named = f" (importing the entry module '{module}' did not register it)"
        raise UnknownTool(
            f"no entry is registered for tool '{tool_id}'{named if module else ''}"
        )


def _import_entry_module(tool_id: str, module: str) -> None:
    """Import the configured module; importing it again does nothing.

    Python runs a module's registration once, so a second ``import_module`` of
    the same module is a cached lookup. A module that registers an id some
    other module already holds raises ``UnknownTool`` naming both the module
    and the tool, not the registry's ``ValueError``.
    """

    try:
        importlib.import_module(module)
    except ImportError as error:
        raise UnknownTool(
            f"tool '{tool_id}' names the entry module '{module}', "
            f"which cannot be imported: {error}"
        ) from error
    except AlreadyRegistered as error:
        raise UnknownTool(
            f"tool '{tool_id}' names the entry module '{module}', "
            f"which conflicts with an existing registration: {error}"
        ) from error


def make_entry(
    tool_id: str, context: EntryContext, *, module: str | None = None
) -> ToolEntry:
    """Build the entry of ``tool_id`` for one package.

    ``module`` is the entry module the configuration names for the tool.
    """

    return entry_for(tool_id, module)(context)


__all__ = [
    "AdaptHooks",
    "EntryContext",
    "EntryFactory",
    "FileNative",
    "HttpReady",
    "PHASE_NAMES",
    "PHASE_RUN",
    "PHASE_SERVE",
    "Phase",
    "TOOL_NOT_READY",
    "ToolEntry",
    "ToolIdentity",
    "UnknownTool",
    "adapt_hooks",
    "entry_for",
    "make_entry",
    "needs_interpreter",
    "register_entry",
]
