"""The adapter commands every tool entry shares.

The consumer's adapter for a tool (``asago-bundle-<tool>``) compiles a package
into a bundle template, instantiates the template into a concrete bundle for
one run against the target, and parses what the tool left into an
``execution-receipt-v2`` document. A tool's entry subclasses ``BundleEntry``
to add its phases, environment and native files; orch reads only the receipt
document, never a tool's own format.

The consumer prepares the package for the run: it runs the package's setup
against the target, resolves its bindings, checks its prerequisites, renders
the stimulus and resolves the judge's facts (``preparation``). An entry whose
adapter prepares in its own ``instantiate`` (``prepares_in_instantiate``,
Garak's) gets the preparation from that call, which also writes the bundle.
Any other entry's ``prepare`` runs ``consumer_prepare.py`` in the consumer's
interpreter, and its ``build`` then fills the template with orch's values
(URLs, model, allowed tools, the rendered messages, the judge's facts). Both
calls name the target config (``target.yaml``), which the consumer refuses
unless it marks the target as authorized.

Everything lands under one work directory (the package's
``generation_capture``): ``template/``, ``preparation.json``, ``run.json`` or
``values.json``, ``bundle/`` and each parsed receipt.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any, ClassVar

from .preparation import (
    EXIT_INCOMPLETE,
    PREPARATION,
    Preparation,
    PreparationUnreadable,
    read_preparation,
)

# The adapter's exit code for a package its tool cannot deliver.
EXIT_CAPABILITY_GAP = 3
TOOL_PYTHON_SLOT = "{tool_python}"
TEMPLATE = "template"
VALUES = "values.json"
# The run settings an adapter that prepares in ``instantiate`` reads.
RUN_SETTINGS = "run.json"
# The script ``prepare`` runs in the consumer's interpreter.
PREPARE_SCRIPT = Path(__file__).resolve().with_name("consumer_prepare.py")
BUNDLE = "bundle"
BUNDLE_MANIFEST = "bundle.json"
ADAPTER_TIMEOUT_SECONDS = 120.0

Runner = Callable[..., subprocess.CompletedProcess]


def run_command(argv: list[str], **options: Any) -> subprocess.CompletedProcess:
    """Run one adapter command; tests replace this function."""

    return subprocess.run(argv, **options)  # noqa: S603 - argv, never a shell


class AdapterFailed(RuntimeError):
    """An adapter step exited non-zero, so no bundle or receipt exists."""

    def __init__(
        self, step: str, returncode: int | None, detail: str = "", *, adapter: str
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
    # None for a tool that names no interpreter; see ``fill_tool_python``.
    tool_python: Path | None
    tool_revision: str
    adapter_revision: str | None
    work: Path
    runner: Runner | None = None
    # A template the adapt stage already compiled; without it ``build`` compiles.
    template: Path | None = None
    # The target's ``target.yaml``, which every ``instantiate`` names.
    target_config: Path | None = None
    # The consumer's interpreter, which runs ``consumer_prepare.py``.
    consumer_python: Path | None = None

    # The adapter's name in the errors that blame it; each entry names its own.
    adapter_name: ClassVar[str]
    # The files a compiled template may hold; MiDojo's package document names
    # its own, and the compile writes one of them.
    manifest_names: ClassVar[tuple[str, ...]] = (BUNDLE_MANIFEST,)
    # Whether the adapter's ``instantiate`` prepares the package itself (and
    # writes the bundle in the same call); otherwise ``prepare`` runs the
    # consumer's preparation and ``build`` fills the template.
    prepares_in_instantiate: ClassVar[bool] = False

    @property
    def bundle_dir(self) -> Path:
        return self.work / BUNDLE

    def compiled_template(self, package: Path) -> Path:
        """Return the package's template; compile it once unless adapt did."""

        if self.template is not None:
            return self.template
        template = self.work / TEMPLATE
        if not any((template / name).is_file() for name in self.manifest_names):
            self._adapter(
                "compile", str(package), "--out", str(template), *self.compile_options()
            )
        return template

    def compile_options(self) -> tuple[str, ...]:
        """Return the options the adapter's compile takes beyond ``--out``."""

        return ()

    def requires(self, package: Path) -> list[str]:
        """Return the value names the package's template requires.

        ``tool-bundle-v2`` names them ``values_required``; a v1 template names them
        ``requires``. Both read.
        """

        manifest = read_manifest(self.compiled_template(package))
        names = manifest.get("values_required")
        if names is None:
            names = manifest.get("requires")
        if not isinstance(names, list) or not all(isinstance(n, str) for n in names):
            raise self.failure("compile", 0, "the template names no requires list")
        return names

    def prepare(
        self,
        package: Path,
        *,
        port: int | None,
        run: Mapping[str, Any] | None = None,
        target_call: bool = True,
    ) -> Preparation:
        """Prepare the package against the target; return the preparation.

        ``port`` fills ``{port}`` in the target config's endpoint URLs.
        ``target_call`` False sends no setup call, so a package that declares
        setup is incomplete. This runs ``consumer_prepare.py`` in the
        consumer's interpreter; an entry whose adapter prepares in
        ``instantiate`` overrides it, and reads ``run``, its run settings.
        """

        del run
        if self.consumer_python is None:
            raise self.failure("prepare", 0, "the consumer's interpreter is unknown")
        argv = [
            str(self.consumer_python),
            "-I",
            str(PREPARE_SCRIPT),
            "--package",
            str(package),
            "--target",
            str(self._target_config("prepare")),
            *(("--port", str(port)) if port is not None else ()),
            *(() if target_call else ("--no-target-call",)),
        ]
        return self._preparation("prepare", argv)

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
            "--target",
            str(self._target_config("instantiate")),
            "--values",
            str(values_path),
            "--out",
            str(self.bundle_dir),
        )
        return self.bundle_dir

    def bundled_package_digest(self) -> Any:
        """Return the package digest the concrete bundle's manifest names."""

        return read_manifest(self.bundle_dir).get("package_digest")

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

    def _target_config(self, step: str) -> Path:
        if self.target_config is None:
            raise self.failure(step, 0, "no target config names the target")
        return self.target_config

    def _preparation(self, step: str, argv: list[str]) -> Preparation:
        """Run one preparing command; return what it printed, kept beside the bundle.

        Exit 0 prints a prepared package and exit 4 an incomplete one; any
        other exit, or output that is no preparation, is ``AdapterFailed``.
        """

        completed = self._run(
            argv,
            capture_output=True,
            text=True,
            timeout=ADAPTER_TIMEOUT_SECONDS,
            check=False,
        )
        if completed.returncode not in (0, EXIT_INCOMPLETE):
            detail = (completed.stderr or completed.stdout or "").strip()
            raise self.failure(step, completed.returncode, detail[:500])
        output = completed.stdout or ""
        (self.work / PREPARATION).write_text(output, encoding="utf-8")
        try:
            preparation = read_preparation(output)
        except PreparationUnreadable as exc:
            raise self.failure(step, completed.returncode, str(exc)) from None
        if preparation.incomplete != (completed.returncode == EXIT_INCOMPLETE):
            raise self.failure(
                step,
                completed.returncode,
                f"the exit code disagrees with the preparation's {preparation.status}",
            )
        return preparation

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


def fill_tool_python(
    command: Sequence[str], tool_python: Path | None, *, adapter: str
) -> list[str]:
    """Return ``command`` with each ``{tool_python}`` slot filled.

    A tool that names no interpreter runs its command as written. A command
    that holds the slot then cannot run: the adapter's instantiate wrote a
    bundle the tool's runtime cannot start, which ``AdapterFailed`` says.
    """

    if tool_python is None and runs_tool_python(command):
        raise AdapterFailed(
            "instantiate",
            0,
            f"the bundle's command runs {TOOL_PYTHON_SLOT}, but the tool names "
            "no interpreter",
            adapter=adapter,
        )
    return [str(tool_python) if part == TOOL_PYTHON_SLOT else part for part in command]


def runs_tool_python(command: Sequence[str]) -> bool:
    """Return whether one of ``command``'s parts is the ``{tool_python}`` slot.

    Only a whole part is the slot: ``prefix-{tool_python}`` is not filled.
    """

    return TOOL_PYTHON_SLOT in command


def bundle_commands(manifest: Mapping[str, Any]) -> list[list[str]]:
    """Return the commands a ``tool-bundle`` manifest names.

    The contract has two: ``entrypoint`` and, for a tool that serves first,
    ``serve.argv``. One that is not a list of strings is left out; the entry
    that runs it refuses it.
    """

    serve = manifest.get("serve")
    candidates = [
        manifest.get("entrypoint"),
        serve.get("argv") if isinstance(serve, Mapping) else None,
    ]
    return [
        command
        for command in candidates
        if isinstance(command, list) and all(isinstance(a, str) for a in command)
    ]


def read_manifest(bundle: Path) -> dict[str, Any]:
    """Return the bundle's ``bundle.json`` as an object (empty if it is not)."""

    manifest = json.loads((bundle / BUNDLE_MANIFEST).read_text(encoding="utf-8"))
    return manifest if isinstance(manifest, dict) else {}


__all__ = [
    "ADAPTER_TIMEOUT_SECONDS",
    "AdapterFailed",
    "BUNDLE",
    "BUNDLE_MANIFEST",
    "BundleEntry",
    "EXIT_CAPABILITY_GAP",
    "PREPARE_SCRIPT",
    "RUN_SETTINGS",
    "TEMPLATE",
    "TOOL_PYTHON_SLOT",
    "VALUES",
    "bundle_commands",
    "fill_tool_python",
    "read_manifest",
    "run_command",
    "runs_tool_python",
]
