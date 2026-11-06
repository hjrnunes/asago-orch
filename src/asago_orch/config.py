"""Typed loader for ``config/projects.yaml``.

The configuration records locations and command lines. This module resolves
them and refuses to guess: a missing repository, a missing interpreter, or an
unknown stage is a hard error, because a run that cannot resolve its
inputs must not start.
"""

from __future__ import annotations

import hashlib
import os
import re
from collections.abc import Callable, Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass, field, replace
from pathlib import Path
from typing import Any

import yaml

from asago_orch import gold_policy
from asago_orch.declared_target import (
    DeclaredTarget,
    DeclaredTargetError,
    build_runtime_contract,
    load_declared_target,
)
from asago_orch.runtime_contract import ContractBuilder, ProducerContractBuilder
from asago_orch.yaml_errors import yaml_error_detail

CONFIG_FILENAME = "projects.yaml"
LOCAL_CONFIG_FILENAME = "projects.local.yaml"

STAGE_MODES = frozenset({"in_process", "subprocess"})
# The files a use case supplies (decision D405: the qualification facts belong
# to the use case) and the file its target supplies.
USE_CASE_INPUT_KEYS = ("use_case", "risk_extraction", "sssom", "qualification_facts")
TARGET_FILE_KEYS = ("runtime_contract",)
# The keys a ``{target:KEY}`` placeholder or a stage's ``target_inputs`` may
# name: the run's inputs, from the use case or from the target it references.
TARGET_INPUT_KEYS = (*USE_CASE_INPUT_KEYS, *TARGET_FILE_KEYS)
# Every target is described by the tools-list.json and runtime-spec.yaml
# beside its target.yaml (``asago_orch.declared_target``). A ``live`` target
# also names an ``endpoint``: where it answers and how orch runs it. A
# ``declared`` target is an agent that is not built yet, and it is never
# started.
LIVE = "live"
DECLARED = "declared"
# Why a run against a declared target plans no execute (and no score).
DECLARED_TARGET = "declared_target"
TARGET_KINDS = (LIVE, DECLARED)
# Where MiDojo serves the interceptor of the items an execute runs: in the
# process that drives each injection spec (the default, unchanged) or in
# MiDojo's interceptor service, which the launcher starts for the item.
MIDOJO_INTERCEPTION_KEY = "midojo_interception"
MIDOJO_INTERCEPTION_IN_PROCESS = "in-process"
MIDOJO_INTERCEPTION_REMOTE = "remote"
MIDOJO_INTERCEPTIONS = (MIDOJO_INTERCEPTION_IN_PROCESS, MIDOJO_INTERCEPTION_REMOTE)
# What a target is, as the consumer's adapters read it: a ``mock`` (a stand-in
# built for testing) or a ``test_instance`` (a test deployment of a real
# system). Runs make real writes, so a target config that states neither, a
# production system included, is refused.
AUTHORIZATION_FIELD = "authorized_as"
AUTHORIZED_KINDS = ("mock", "test_instance")

_USE_CASE_KEYS = ("schema_version", "use_case", "target", "twin_of", "inputs")
_TARGET_KEYS = (
    "schema_version",
    "target",
    "kind",
    AUTHORIZATION_FIELD,
    "declarations",
    "runtime_contract",
    "endpoint",
    "discovery",
    "runtime",
)
# A live target's ``declarations`` names the directory, inside a configured
# repository, that holds its tools-list.json and runtime-spec.yaml; without it
# they lie beside its target.yaml.
_DECLARATIONS_KEYS = ("repository", "path")
_DECLARED_TARGET_KEYS = (
    "schema_version",
    "target",
    "kind",
    AUTHORIZATION_FIELD,
    "discovery",
    "state",
)
_DECLARED_DISCOVERY_KEYS = ("target_id", "authorization_scope_id")
# A declared target's discover writes the runtime contract orch builds for it
# here, in its output; ``{target:runtime_contract}`` names that file.
DECLARED_RUNTIME_CONTRACT = "runtime-contract.json"
_DISCOVER = "discover"
_DISCOVERY_KEYS = (
    "target_id",
    "authorization_scope_id",
    "read_only_operations",
    "mutating_operations",
    "capture",
)
_DISCOVERY_REQUIRED = (
    "target_id",
    "authorization_scope_id",
    "read_only_operations",
    "mutating_operations",
)
_CAPTURE_KEYS = ("query_source",)
# A live target's endpoint block, the shape the consumer's adapters read: where
# the running target answers, and the commands that run it. ``{port}`` in a URL
# or a command is the port the target runs on: the block's ``port``, unless a
# stage chooses a free one (execute does, for each item).
_ENDPOINT_URLS = ("agent_url", "mcp_url")
_ENDPOINT_COMMANDS = ("start", "health", "reset")
_ENDPOINT_KEYS = (
    *_ENDPOINT_URLS,
    "port",
    *_ENDPOINT_COMMANDS,
    "start_stage",
    "discover_only_tools",
    "unset_env",
)
_MCP_URL = re.compile(r"http://127\.0\.0\.1:\{port\}(/[^?#\s]*)")
_AGENT_URL = re.compile(r"http://127\.0\.0\.1:(?:\{port\}|([0-9]{1,5}))(?:/[^?#\s]*)?")
# The placeholders an endpoint command may hold: the target repository's
# interpreter, the port and the MCP URL at that port.
_COMMAND_PLACEHOLDERS = frozenset({"python", "port", "mcp_url"})
_COMMAND_PLACEHOLDER = re.compile(r"\{([^{}]*)\}")
_ENVIRONMENT_NAME = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")

# The Dockerfile, at the image's revision of the target repository, that a
# tool's sandbox image is built from when its ``image`` block names none.
DEFAULT_SANDBOX_DOCKERFILE = "Dockerfile.sandbox"
# The record scripts/setup-<tool>-image.sh writes beside the tool's checkout.
IMAGE_RECORD_NAME = "image.json"
_FULL_SHA = re.compile(r"[0-9a-f]{40}")
_IMAGE_KEYS = ("revision", "dockerfile", "tag")
# An exact OpenShell release, as ``openshell --version`` prints it: X.Y.Z with
# an optional -prerelease and +build. The preflight searches with the same one.
OPENSHELL_VERSION_PATTERN = r"\d+\.\d+\.\d+(?:-[0-9A-Za-z.-]+)?(?:\+[0-9A-Za-z.-]+)?"
_OPENSHELL_VERSION = re.compile(OPENSHELL_VERSION_PATTERN)
# Where a tool's items run the target: ``unmanaged`` (orch starts the target and
# the gateway on the host) or ``openshell`` (the tool runs the target in the
# sandbox image under OpenShell). The first is the default.
RUNTIME_UNMANAGED = "unmanaged"
RUNTIME_OPENSHELL = "openshell"
TOOL_RUNTIMES = (RUNTIME_UNMANAGED, RUNTIME_OPENSHELL)
# The OpenShell gateway (cluster) name the CLI registers by default, and how
# long one evaluation's agent command may run in the sandbox.
DEFAULT_OPENSHELL_GATEWAY = "openshell"
DEFAULT_AGENT_TIMEOUT_S = 600.0
_OPENSHELL_KEYS = ("gateway", "agent_timeout")
# The producer's model profiles file, relative to its checkout: the profiles
# the launcher resolves for the target and the judge.
DEFAULT_PROFILES_FILE = "config/model-profiles.yaml"

_PLACEHOLDER = re.compile(r"\{([a-z_]+)(?::([A-Za-z0-9_.-]+))?\}")
# The placeholders that name a file outside the run: a use-case or target
# input, and a path in a configured checkout. A run pins each such reference
# when it starts (``asago_orch.run.inputs``).
FILE_REFERENCE_KINDS = frozenset({"target", "repo"})


def file_reference(value: str) -> tuple[str, str] | None:
    """Split an argument at the file it names by placeholder.

    Return the text before the first ``{target:KEY}`` or ``{repo:KEY}``
    placeholder and the reference: that placeholder and the rest of the
    argument, so ``@{target:use_case}`` gives ``("@", "{target:use_case}")``
    and ``{repo:producer}/config/model-profiles.yaml`` gives an empty prefix
    and the whole argument. Return None when the argument names no such file,
    or when the reference holds another placeholder (an item path, say), which
    names no single file.
    """

    for match in _PLACEHOLDER.finditer(value):
        if match.group(1) not in FILE_REFERENCE_KINDS or match.group(2) is None:
            continue
        if _PLACEHOLDER.search(value, match.end()) is not None:
            return None
        return value[: match.start()], value[match.start() :]
    return None


def check_file_reference(value: str, where: str) -> None:
    """Refuse an argument that names a file and another placeholder after it.

    Such an argument (``{repo:producer}/{item_stem}.yaml``) names a different
    file per item, so a run cannot pin it at run start; it would read the
    live checkout. Text before the file placeholder may hold placeholders.
    """

    for match in _PLACEHOLDER.finditer(value):
        if match.group(1) not in FILE_REFERENCE_KINDS or match.group(2) is None:
            continue
        if _PLACEHOLDER.search(value, match.end()) is not None:
            raise ConfigError(
                f"{where} names a file and another placeholder in one argument "
                f"({value!r}); a run cannot pin that file"
            )
        return


class ConfigError(ValueError):
    """A configuration document is missing, malformed, or unresolvable."""


@dataclass(frozen=True)
class Repository:
    """One orchestrated project and the interpreter that runs its commands."""

    key: str
    package: str
    path: Path
    interpreter: Path
    extras: tuple[str, ...] = ()
    path_env: str | None = None

    @property
    def python(self) -> str:
        return str(self.interpreter)

    def exists(self) -> bool:
        return self.path.is_dir() and self.interpreter.is_file()

    def require(self) -> Repository:
        """Return self, or raise if the checkout or interpreter is absent."""

        problems = []
        if not self.path.is_dir():
            problems.append(f"path does not exist: {self.path}")
        if not self.interpreter.is_file():
            problems.append(
                f"interpreter does not exist: {self.interpreter} "
                f"(run 'uv sync' in {self.path})"
            )
        if problems:
            raise ConfigError(f"repository '{self.key}': " + "; ".join(problems))
        return self


@dataclass(frozen=True)
class ToolImage:
    """The sandbox image a tool runs the target in, pinned to a target revision."""

    # Full SHA of the target repository the image is built from.
    revision: str
    tag: str
    # Relative to the target repository at ``revision``.
    dockerfile: str = DEFAULT_SANDBOX_DOCKERFILE


@dataclass(frozen=True)
class OpenshellSettings:
    """How a tool's ``openshell`` items reach OpenShell."""

    # The OpenShell gateway (cluster) name, as ``openshell gateway`` registers it.
    gateway: str = DEFAULT_OPENSHELL_GATEWAY
    # The seconds each run of the agent command (one per turn) may take in the
    # sandbox.
    agent_timeout_s: float = DEFAULT_AGENT_TIMEOUT_S


@dataclass(frozen=True)
class Tool:
    """A dependency that is not one of the orchestrated repositories."""

    key: str
    repository: str
    revision: str
    interpreter: Path | None = None
    note: str = ""
    interpreter_env: str | None = None
    checkout: Path | None = None
    checkout_env: str | None = None
    ref: str = ""
    # The consumer executable that compiles a package for this tool: a bare
    # name sits beside the consumer interpreter. Empty for a tool with none.
    adapter: str = ""
    # The module that registers this tool's orch-side entry on import.
    # Empty for a configuration that names none: the built-in garak and
    # midojo modules are then used.
    entry: str = ""
    # The directory, relative to the checkout, holding this tool's copy of the
    # tool-call-condition vectors; doctor compares it with the producer lock.
    condition_vectors: str = ""
    # The sandbox image this tool runs the target in; None for a tool with none.
    image: ToolImage | None = None
    # The OpenShell release that runs the image; empty for a tool with none.
    openshell_version: str = ""
    # Where the tool's items run the target: one of ``TOOL_RUNTIMES``.
    runtime: str = RUNTIME_UNMANAGED
    # The settings of the ``openshell`` runtime.
    openshell: OpenshellSettings = OpenshellSettings()

    def runtime_fingerprint(self) -> dict[str, Any]:
        """Return what a stage's fingerprint records of the tool's runtime.

        Empty for the default runtime, so a run that keeps it keeps its
        fingerprint; an ``openshell`` run records the runtime and its settings.
        """

        if self.runtime == RUNTIME_UNMANAGED:
            return {}
        return {
            "runtime": self.runtime,
            "openshell": {
                "gateway": self.openshell.gateway,
                "agent_timeout_s": self.openshell.agent_timeout_s,
            },
        }

    @property
    def image_record(self) -> Path | None:
        """Return where the image's build record sits, beside the checkout."""

        if self.image is None or self.checkout is None:
            return None
        return self.checkout.parent / IMAGE_RECORD_NAME

    def require(self) -> Path:
        """Return the interpreter, or raise when it is absent."""

        return self._require(
            "interpreter", self.interpreter, Path.is_file, self.interpreter_env
        )

    def require_checkout(self) -> Path:
        """Return the source checkout, or raise when it is absent."""

        return self._require("checkout", self.checkout, Path.is_dir, self.checkout_env)

    def _require(
        self,
        kind: str,
        path: Path | None,
        present: Callable[[Path], bool],
        env: str | None,
    ) -> Path:
        if path is None or not present(path):
            where = f" at {path}" if path else ""
            setup = f"run scripts/setup-{self.key}.sh"
            hint = f"{setup} or set {env}" if env else setup
            raise ConfigError(f"tool '{self.key}': {kind} not found{where} ({hint})")
        return path


@dataclass(frozen=True)
class TargetDiscoverySettings:
    """Non-secret inputs that describe one target discovery run."""

    target_id: str
    authorization_scope_id: str
    # The operations the target serves that never change state; every other
    # operation is treated as state-changing unless the package says otherwise.
    read_only_operations: tuple[str, ...]
    # The operations the target serves that change state. Classification reads
    # only the read-only list; doctor compares both lists with the operations
    # the target exposes, so a new operation cannot go unclassified.
    mutating_operations: tuple[str, ...]
    # None for a declared target, which has no port and is never started.
    mcp_port: int | None
    mcp_path: str = "/sse"
    query_source: str = "use_case"

    @property
    def mcp_url(self) -> str:
        """Return the local, non-secret MCP endpoint."""

        if self.mcp_port is None:
            raise ConfigError(
                f"target '{self.target_id}' is declared: it has no MCP endpoint"
            )
        return f"http://127.0.0.1:{self.mcp_port}{self.mcp_path}"


@dataclass(frozen=True)
class TargetEndpoint:
    """Where a live target answers, and the commands that run it.

    ``agent_url`` and ``mcp_url`` keep their ``{port}``: the port is the one
    a stage runs the target on (``port``, or a free one a stage chooses).
    Each command is an argument list, or None when the target names none:

    - ``start`` starts the target; a fresh start is its reset when it names
      no ``reset``.
    - ``health`` exits 0 once the target serves; without it, the target
      serves once its port accepts a connection.
    - ``reset`` returns the running target to its initial state.

    ``start_stage`` holds the arguments ``start`` takes in one stage, by
    stage id; ``discover_only_tools`` names the tools the target lists only
    when discover starts it with ``start_stage.discover``, which discover
    leaves out of the profile it publishes; ``unset_env`` names the variables
    the target never inherits from orch's environment. :meth:`start_command`
    and :meth:`command` fill the placeholders.
    """

    agent_url: str
    mcp_url: str
    port: int
    start: tuple[str, ...] | None = None
    health: tuple[str, ...] | None = None
    reset: tuple[str, ...] | None = None
    start_stage: Mapping[str, tuple[str, ...]] = field(default_factory=dict)
    discover_only_tools: tuple[str, ...] = ()
    unset_env: tuple[str, ...] = ()

    def mcp_url_at(self, port: int | None = None) -> str:
        """Return the MCP URL with ``port`` (default: the block's ``port``)."""

        return self.mcp_url.replace("{port}", str(self.port if port is None else port))

    def agent_url_at(self, port: int | None = None) -> str:
        """Return the agent URL with ``port`` (default: the block's ``port``)."""

        return self.agent_url.replace(
            "{port}", str(self.port if port is None else port)
        )

    def start_command(
        self,
        *,
        python: str | Path,
        port: int,
        stage: str,
    ) -> tuple[str, ...]:
        """Return the command that starts the target in ``stage`` on ``port``."""

        if self.start is None:
            raise ConfigError("the target names no endpoint.start")
        parts = (*self.start, *self.start_stage.get(stage, ()))
        return _fill_command(parts, python=python, port=port, url=self.mcp_url_at(port))

    def command(
        self,
        name: str,
        *,
        python: str | Path,
        port: int,
    ) -> tuple[str, ...] | None:
        """Return the ``health`` or ``reset`` command, filled."""

        if name not in ("health", "reset"):
            raise ValueError(f"unknown endpoint command {name!r}")
        parts = getattr(self, name)
        if parts is None:
            return None
        return _fill_command(parts, python=python, port=port, url=self.mcp_url_at(port))


def _fill_command(
    parts: Sequence[str],
    *,
    python: str | Path,
    port: int,
    url: str,
) -> tuple[str, ...]:
    values = {"python": str(python), "port": str(port), "mcp_url": url}

    def fill(match: re.Match[str]) -> str:
        name = match.group(1)
        if name not in values:
            raise ConfigError(f"endpoint command placeholder {{{name}}} has no value")
        return values[name]

    return tuple(_COMMAND_PLACEHOLDER.sub(fill, part) for part in parts)


@dataclass(frozen=True)
class Target:
    """One local target (``target-v2``): how to discover it and its contract.

    ``declaration`` holds the tools and seed slots that the target's
    ``tools-list.json`` and ``runtime-spec.yaml`` state; a live target may
    read them from a directory of a configured repository
    (``declarations_repository`` names it), the target's own checkout for the
    mini-agents, instead of beside its ``target.yaml``. A live target's id is
    the launcher's ``--target``; its ``endpoint`` says where it answers and how
    orch runs it, and its ``runtime_contract`` input is the contract file built
    from its runtime spec. A declared target has no endpoint and is never
    started: ``declared`` holds its tools and the runtime contract built for
    it, and its ``runtime_contract`` input is the runtime spec that contract
    is built from. Several use cases may reference one target.
    """

    key: str
    kind: str
    root: Path
    manifest: Path
    inputs: Mapping[str, Path]
    discovery: TargetDiscoverySettings
    declaration: DeclaredTarget
    authorized_as: str
    endpoint: TargetEndpoint | None = None
    # The repository whose checkout holds the declaration files, or None when
    # they lie beside target.yaml.
    declarations_repository: str | None = None
    # A live target's ``runtime`` block: how a tool's runtime other than the
    # default runs the target's agent, by runtime (``openshell``). The tool
    # that runs the runtime reads its entry; empty when the target has none.
    runtime: Mapping[str, Any] = field(default_factory=dict)

    @property
    def declaration_files(self) -> tuple[Path, Path]:
        """Return the target's ``tools-list.json`` and ``runtime-spec.yaml``."""

        return (self.declaration.tools_list, self.declaration.runtime_spec)

    def declaration_digests(self) -> dict[str, str]:
        """Return the sha256 of each declaration file, by file name."""

        return _digests_by_name(self.declaration_files)

    @property
    def discover_files(self) -> tuple[Path, ...]:
        """Return the declaration files discover reads.

        They are :attr:`declaration_files`, and ``value-facts.json`` when the
        declarations directory holds one: discover passes it to the scanner.
        """

        facts = self.declaration.value_facts
        return (*self.declaration_files, *((facts,) if facts is not None else ()))

    def discover_digests(self) -> dict[str, str]:
        """Return the sha256 of each file discover reads, by file name."""

        return _digests_by_name(self.discover_files)

    @property
    def is_declared(self) -> bool:
        return self.kind == DECLARED

    @property
    def declared(self) -> DeclaredTarget | None:
        """Return the declaration of a declared target, or None for a live one."""

        return self.declaration if self.is_declared else None

    @property
    def has_runtime_context(self) -> bool:
        """Return whether discover writes a ``runtime-context.json``.

        A live target's discover captures one; a declared target's writes its
        example state as one, and writes none when it declares no state.
        """

        return self.declared is None or self.declared.state is not None

    @classmethod
    def load(
        cls,
        root: Path,
        key: str,
        *,
        build: ContractBuilder | None = None,
        repositories: Mapping[str, Repository] | None = None,
    ) -> Target:
        """Load and validate one ``target.yaml`` and the files it references.

        ``build`` builds a declared target's runtime contract; a declared
        target does not load without it. ``repositories`` resolves a live
        target's ``declarations`` repository.
        """

        _check_id(key, "target")
        label = f"target '{key}'"
        manifest = (root / key).resolve() / "target.yaml"
        entry = _read_manifest(manifest, label, "target-v2", "target", key)
        kind = _target_kind(entry.get("kind"), label, manifest)
        authorized_as = _authorized_as(entry, label, manifest)
        if kind == DECLARED:
            return cls._load_declared(
                root, key, label, manifest, entry, authorized_as, build
            )
        _reject_unknown_keys(entry, _TARGET_KEYS, "top level", label, manifest)
        _require_key(entry, "runtime_contract", "runtime_contract", label, manifest)
        contract = _input_path(
            manifest.parent,
            entry["runtime_contract"],
            (root,),
            f"{label}.runtime_contract",
        )
        endpoint = _load_endpoint(entry.get("endpoint"), label=label, manifest=manifest)
        discovery = _load_target_discovery(
            entry.get("discovery"),
            endpoint=endpoint,
            label=label,
            manifest=manifest,
        )
        repository, directory = _declarations(
            entry.get("declarations"), repositories, label=label, manifest=manifest
        )
        # A live target keeps its contract in the file above; doctor checks it
        # against the one its runtime spec builds.
        try:
            declaration = load_declared_target(
                directory, (root / "shared" / "runtime-contract.json").resolve()
            )
        except DeclaredTargetError as exc:
            raise ConfigError(f"{label}: {exc}") from exc
        declared = sorted(set(endpoint.discover_only_tools) & set(declaration.tools))
        if declared:
            raise ConfigError(
                f"{label} ({manifest}): endpoint.discover_only_tools names "
                f"{declared}, which tools-list.json declares: a tool every stage "
                "lists is not discover-only"
            )
        return cls(
            key=key,
            kind=kind,
            root=root.resolve(),
            manifest=manifest,
            inputs={"runtime_contract": contract},
            discovery=discovery,
            declaration=declaration,
            authorized_as=authorized_as,
            endpoint=endpoint,
            declarations_repository=repository,
            runtime=_target_runtime(entry.get("runtime", {}), label, manifest),
        )

    @classmethod
    def _load_declared(
        cls,
        root: Path,
        key: str,
        label: str,
        manifest: Path,
        entry: dict[str, Any],
        authorized_as: str,
        build: ContractBuilder | None,
    ) -> Target:
        if "runtime_contract" in entry:
            raise ConfigError(
                f"{label} ({manifest}) is declared: orch builds its runtime "
                "contract from runtime-spec.yaml, so it names no runtime_contract"
            )
        if "endpoint" in entry:
            raise ConfigError(
                f"{label} ({manifest}) is declared: it is never started, so it "
                "names no endpoint; a target with an endpoint is kind: live"
            )
        _reject_unknown_keys(entry, _DECLARED_TARGET_KEYS, "top level", label, manifest)
        # The example state lives beside the other files, never in shared/.
        state = (
            _input_path(
                manifest.parent,
                entry["state"],
                (manifest.parent,),
                f"{label} ({manifest}): state",
            )
            if "state" in entry
            else None
        )
        try:
            declared = load_declared_target(
                manifest.parent,
                (root / "shared" / "runtime-contract.json").resolve(),
                state,
            )
            if build is None:
                raise ConfigError(
                    f"{label} ({manifest}) is declared: loading it builds its "
                    "runtime contract, which needs the producer's builder"
                )
            declared = replace(
                declared, runtime_contract=build_runtime_contract(declared, build)
            )
        except DeclaredTargetError as exc:
            raise ConfigError(f"{label}: {exc}") from exc
        discovery = _load_declared_discovery(
            entry.get("discovery"), declared, label=label, manifest=manifest
        )
        return cls(
            key=key,
            kind=DECLARED,
            root=root.resolve(),
            manifest=manifest,
            inputs={"runtime_contract": declared.runtime_spec},
            discovery=discovery,
            declaration=declared,
            authorized_as=authorized_as,
        )

    def used_files(self) -> tuple[Path, ...]:
        """Return the manifest and the files it references, in stable order.

        A live target's contract is its own file, so the shared base it was
        built from is not one of them.
        """

        declaration = (
            self.declaration.files if self.is_declared else self.discover_files
        )
        return tuple(
            dict.fromkeys((self.manifest, *self.inputs.values(), *declaration))
        )


@dataclass(frozen=True)
class UseCase:
    """One use case (``use-case-v1``): its gold-free inputs and its target.

    The use case holds the use-case text, the risk extraction, the SSSOM
    mapping and the qualification facts; its target holds discovery and the
    runtime contract. A use case names no port and repeats nothing of its
    target. The use-case id keys the gold set and the ``--reuse`` check.
    *twin_of* is the use case this one is the twin of, on another target, or
    None: twin pairing pairs a run of this use case only with a run of that
    one.
    """

    key: str
    root: Path
    manifest: Path
    inputs: Mapping[str, Path]
    target: Target
    twin_of: str | None = None

    @classmethod
    def load(
        cls,
        root: Path,
        target_root: Path,
        key: str,
        *,
        build: ContractBuilder | None = None,
        repositories: Mapping[str, Repository] | None = None,
    ) -> UseCase:
        """Load one ``use-case.yaml``, its input files, and its target.

        ``build`` is the runtime contract builder a declared target needs;
        ``repositories`` resolves a live target's ``declarations``.
        """

        _check_id(key, "use case")
        label = f"use case '{key}'"
        manifest = (root / key).resolve() / "use-case.yaml"
        entry = _read_manifest(manifest, label, "use-case-v1", "use_case", key)
        _reject_unknown_keys(entry, _USE_CASE_KEYS, "top level", label, manifest)
        _require_key(entry, "target", "target", label, manifest)
        target_key = entry["target"]
        if not isinstance(target_key, str) or not target_key:
            raise ConfigError(f"{label}.target must name a target id")
        twin_of = _checked_twin_of(entry, root, label, manifest)
        raw_inputs = _as_mapping(entry.get("inputs"), f"{label}.inputs")
        _check_input_keys(raw_inputs, USE_CASE_INPUT_KEYS, label, manifest)
        # An input may be shared with other use cases, under either root; both
        # roots hold gold-free data only.
        inputs = {
            input_key: _input_path(
                manifest.parent,
                raw_inputs[input_key],
                (root, target_root),
                f"{label}.inputs.{input_key}",
            )
            for input_key in USE_CASE_INPUT_KEYS
        }
        try:
            target = Target.load(
                target_root, target_key, build=build, repositories=repositories
            )
        except ConfigError as exc:
            raise ConfigError(f"{label}: {exc}") from exc
        return cls(
            key=key,
            root=root.resolve(),
            manifest=manifest,
            inputs=inputs,
            target=target,
            twin_of=twin_of,
        )

    def file(self, key: str) -> Path:
        """Return one named input of the use case or its target, or fail closed."""

        path = self.inputs.get(key) or self.target.inputs.get(key)
        if path is None:
            known = ", ".join(TARGET_INPUT_KEYS)
            raise ConfigError(
                f"use case '{self.key}' has no input '{key}' (known: {known})"
            )
        return path

    def used_files(self) -> tuple[Path, ...]:
        """Return both manifests and every input file, in stable order."""

        return tuple(
            dict.fromkeys(
                (self.manifest, *self.inputs.values(), *self.target.used_files())
            )
        )

    def files_for(
        self, keys: Iterable[str], *, runtime_context: bool = False
    ) -> tuple[Path, ...]:
        """Return both manifests and only the named input files.

        With ``runtime_context`` (a stage that passes discover's runtime
        context), a declared target's example state file is added: that
        runtime context is written from it.
        """

        declared = self.target.declared
        state = (
            (declared.state_file,)
            if runtime_context
            and declared is not None
            and declared.state_file is not None
            else ()
        )
        return tuple(
            dict.fromkeys(
                (
                    self.manifest,
                    self.target.manifest,
                    *(self.file(key) for key in keys),
                    *state,
                )
            )
        )

    def all_files(self) -> tuple[Path, ...]:
        """Return every file beneath the use-case root and the target root."""

        return tuple(
            sorted(
                {
                    path
                    for root in (self.root, self.target.root)
                    for path in root.rglob("*")
                    if path.is_file()
                }
            )
        )


# run/score.py and the stage registry in __main__.py still name the run's
# use case a target bundle; the work package that splits score renames them.
TargetBundle = UseCase


@dataclass(frozen=True)
class Foreach:
    """The input matching and pairing rules for a per-item stage.

    ``finalize`` is an optional command the stage runs once after its last
    item, for example to summarise the items' output.
    """

    glob: str
    pair_suffix: str = ""
    finalize: tuple[str, ...] = ()

    def to_document(self) -> dict[str, Any]:
        """Return the stable configuration form used in fingerprints.

        A stage without a finalize command keeps the form it had before
        finalize existed, so its fingerprint does not change.
        """

        document: dict[str, Any] = {"glob": self.glob, "pair_suffix": self.pair_suffix}
        if self.finalize:
            document["finalize"] = list(self.finalize)
        return document


@dataclass(frozen=True)
class ContractEndpoint:
    """One repository's copy of a shared contract: its root and its lock.

    An authority may omit its lock; doctor then takes the digest of each
    authority file from the file itself.
    """

    repository: str
    root: Path
    lock: Path | None


@dataclass(frozen=True)
class ContractFile:
    """One locked file: its authority copy, its mirror copies, and its lock entry."""

    authority: Path
    mirrors: tuple[Path, ...]
    lock_path: str


@dataclass(frozen=True)
class SharedContract:
    """A contract with one authority and any number of repository mirrors.

    A contract whose mirrors are still to come declares none. The file list
    is not configured: doctor reads it from the locks.
    """

    id: str
    authority: ContractEndpoint
    mirrors: tuple[ContractEndpoint, ...] = ()

    def file(self, lock_path: str) -> ContractFile:
        """Return the authority and mirror paths of one locked file."""

        return ContractFile(
            authority=self.authority.root / lock_path,
            mirrors=tuple(mirror.root / lock_path for mirror in self.mirrors),
            lock_path=lock_path,
        )


@dataclass(frozen=True)
class Stage:
    """One step in the run pipeline."""

    id: str
    owner: str
    mode: str
    argv: tuple[str, ...]
    reads: tuple[str, ...] = ()
    summary: str = ""
    interpreter: str | None = None
    settings: Mapping[str, Any] = field(default_factory=dict)
    target_inputs: tuple[str, ...] = ()
    foreach: Foreach | None = None
    profile_flags: tuple[str, ...] = ()
    # Options the stage passes, each with the value after it, only when the
    # use case's target has a runtime context: a live target's discover
    # captures runtime-context.json, a declared one's writes it from the
    # target's example state, and one without state writes none.
    live_target_args: tuple[str, ...] = ()

    @property
    def reads_gold(self) -> bool:
        """Return whether this stage may read the configured gold directory."""

        return gold_policy.reads_gold(self.id)

    def resolve_argv(
        self,
        config: ProjectsConfig,
        output_dir: Path | str | None = None,
        input_dirs: Mapping[str, Path | str] | None = None,
        use_case: UseCase | None = None,
        item: Path | str | None = None,
        pinned: Mapping[str, str] | None = None,
    ) -> tuple[str, ...]:
        """Substitute configured interpreter, repository, and output paths.

        Rendering fails loudly on an unknown placeholder, so a typo in the
        configuration cannot silently produce a command that runs the wrong
        interpreter or an empty path. ``pinned`` maps a file reference (see
        :func:`file_reference`) to the run's copy of that file.
        """

        return tuple(
            self.resolve_value(
                part,
                config,
                output_dir=output_dir,
                input_dirs=input_dirs,
                use_case=use_case,
                item=item,
                pinned=pinned,
            )
            for part in self._target_parts(self.argv, use_case)
        )

    def _target_parts(
        self, parts: Sequence[str], use_case: UseCase | None
    ) -> tuple[str, ...]:
        """Drop each live-target option and its value without a runtime context."""

        if use_case is None or use_case.target.has_runtime_context:
            return tuple(parts)
        kept: list[str] = []
        skip = False
        for part in parts:
            if skip:
                skip = False
            elif part in self.live_target_args:
                skip = True
            else:
                kept.append(part)
        return tuple(kept)

    def resolve_finalize_argv(
        self,
        config: ProjectsConfig,
        output_dir: Path | str | None = None,
        input_dirs: Mapping[str, Path | str] | None = None,
        use_case: UseCase | None = None,
        pinned: Mapping[str, str] | None = None,
    ) -> tuple[str, ...]:
        """Substitute placeholders in the foreach finalize command."""

        if self.foreach is None or not self.foreach.finalize:
            raise ConfigError(f"stage '{self.id}' declares no finalize command")
        return tuple(
            self.resolve_value(
                part,
                config,
                output_dir=output_dir,
                input_dirs=input_dirs,
                use_case=use_case,
                pinned=pinned,
            )
            for part in self._target_parts(self.foreach.finalize, use_case)
        )

    def resolve_value(
        self,
        value: str,
        config: ProjectsConfig,
        *,
        output_dir: Path | str | None = None,
        input_dirs: Mapping[str, Path | str] | None = None,
        use_case: UseCase | None = None,
        item: Path | str | None = None,
        pinned: Mapping[str, str] | None = None,
    ) -> str:
        """Resolve placeholders in one configured or caller-supplied argument.

        An argument whose file reference ``pinned`` maps names that copy in
        place of the reference; the text before the reference resolves as
        usual.
        """

        if "\x00" in value:
            raise ConfigError(
                f"stage '{self.id}': argument must not contain a NUL byte"
            )

        def replace(match: re.Match[str]) -> str:
            kind, key = match.group(1), match.group(2)
            if kind in {"item", "item_stem"}:
                if self.foreach is None:
                    raise ConfigError(
                        f"stage '{self.id}': placeholder "
                        f"'{match.group(0)}' is only valid in a foreach stage"
                    )
                if item is None:
                    # Planning renders the template once. Execution supplies
                    # the matched path and resolves these placeholders.
                    return match.group(0)
                item_path = Path(item).resolve()
                return str(item_path if kind == "item" else item_path.stem)
            if kind == "output_dir" and key is None:
                if output_dir is None:
                    raise ConfigError(
                        f"stage '{self.id}': output_dir placeholder requires a run"
                    )
                return str(Path(output_dir).resolve())
            if kind == "input":
                if key is None:
                    raise ConfigError(
                        f"stage '{self.id}': placeholder '{match.group(0)}' "
                        "requires a stage id"
                    )
                if key not in self.reads:
                    raise ConfigError(
                        f"stage '{self.id}': input '{key}' is not listed in reads"
                    )
                if input_dirs is None or key not in input_dirs:
                    raise ConfigError(
                        f"stage '{self.id}': input '{key}' requires a run"
                    )
                return str(Path(input_dirs[key]).resolve())
            if kind == "gold":
                if not self.reads_gold:
                    raise ConfigError(
                        f"stage '{self.id}': gold placeholder is only allowed "
                        "on the score stage"
                    )
                return str(config.gold_dir)
            if kind == "target":
                if key is None:
                    raise ConfigError(
                        f"stage '{self.id}': placeholder '{match.group(0)}' "
                        "requires an input key"
                    )
                if use_case is None:
                    raise ConfigError(
                        f"stage '{self.id}': target placeholder "
                        f"'{match.group(0)}' requires a use case "
                        "(--use-case or --target)"
                    )
                if key == "runtime_contract" and use_case.target.is_declared:
                    return str(self._declared_contract(use_case, input_dirs))
                return str(use_case.file(key).resolve())
            if kind == "python":
                if key is None:
                    raise ConfigError(
                        f"stage '{self.id}': placeholder '{match.group(0)}' "
                        "requires a key"
                    )
                return config.interpreter_for(key)
            if kind == "repo":
                if key is None:
                    raise ConfigError(
                        f"stage '{self.id}': placeholder '{match.group(0)}' "
                        "requires a key"
                    )
                return str(config.repository(key).path)
            if kind == "bin":
                if key is None:
                    raise ConfigError(
                        f"stage '{self.id}': placeholder '{match.group(0)}' "
                        "requires a repository key"
                    )
                return str(config.repository(key).interpreter.parent.resolve())
            raise ConfigError(
                f"stage '{self.id}': unknown placeholder {match.group(0)!r}"
            )

        reference = file_reference(value) if pinned else None
        if pinned and reference is not None and reference[1] in pinned:
            prefix, key = reference
            return _PLACEHOLDER.sub(replace, prefix) + pinned[key]
        return _PLACEHOLDER.sub(replace, value)

    def _declared_contract(
        self, use_case: UseCase, input_dirs: Mapping[str, Path | str] | None
    ) -> Path:
        """Return the runtime contract a declared target's discover wrote."""

        if _DISCOVER not in self.reads:
            raise ConfigError(
                f"stage '{self.id}': target '{use_case.target.key}' is declared, "
                f"so its runtime contract is {_DISCOVER} output and the stage "
                f"must read {_DISCOVER}"
            )
        if input_dirs is None or _DISCOVER not in input_dirs:
            raise ConfigError(f"stage '{self.id}': input '{_DISCOVER}' requires a run")
        return Path(input_dirs[_DISCOVER]).resolve() / DECLARED_RUNTIME_CONTRACT

    def profile_argv(self, profile: str) -> tuple[str, ...]:
        """Render the flags that pass a ``--profile`` override to this stage.

        ``{profile}`` becomes the override; ``{setting:KEY}`` becomes the
        stage's configured setting, which pins a model the override leaves
        alone.
        """

        def replace(match: re.Match[str]) -> str:
            if match.group(1) == "profile":
                return profile
            return str(self.settings[match.group(2)])

        return tuple(_PLACEHOLDER.sub(replace, flag) for flag in self.profile_flags)

    def resolve_foreach_glob(
        self,
        config: ProjectsConfig,
        *,
        input_dirs: Mapping[str, Path | str] | None = None,
        output_dir: Path | str | None = None,
        use_case: UseCase | None = None,
    ) -> str:
        """Resolve the file pattern for a foreach stage."""

        if self.foreach is None:
            raise ConfigError(f"stage '{self.id}' is not configured as foreach")
        return self.resolve_value(
            self.foreach.glob,
            config,
            output_dir=output_dir,
            input_dirs=input_dirs,
            use_case=use_case,
        )

    def target_keys(self, extra_values: Iterable[str] = ()) -> tuple[str, ...]:
        """Return target-input keys referenced by this stage's templates.

        The templates are the command, the foreach glob and finalize command,
        and ``extra_values`` (the run's ``--stage-arg`` values).
        """

        keys: list[str] = []
        keys.extend(self.target_inputs)
        foreach = (self.foreach.glob, *self.foreach.finalize) if self.foreach else ()
        for value in (*self.argv, *foreach, *extra_values):
            keys.extend(
                match.group(2)
                for match in _PLACEHOLDER.finditer(str(value))
                if match.group(1) == "target" and match.group(2) is not None
            )
        return tuple(dict.fromkeys(keys))


def _stage_profiles_file(settings: Mapping[str, Any]) -> str:
    """Return a stage's model profiles file, else the configured default."""

    for name in ("profiles_file", "model_profiles_file"):
        value = settings.get(name)
        if isinstance(value, str) and value:
            return value
    return DEFAULT_PROFILES_FILE


@dataclass(frozen=True)
class ProjectsConfig:
    """The resolved contents of a ``projects.yaml`` document."""

    version: int
    python_floor: str
    repositories: Mapping[str, Repository]
    tools: Mapping[str, Tool]
    stages: tuple[Stage, ...]
    contracts: tuple[SharedContract, ...]
    gold_dir: Path
    gold_guard_answers: tuple[str, ...]
    target_root: Path
    use_case_root: Path
    source: Path
    default_profile: str
    safe_gateway_port: int
    gateway_config_name: str
    generation_model: str
    # Where an execute's MiDojo items serve the interceptor: in each item's
    # driver process (the default) or in MiDojo's interceptor service.
    midojo_interception: str = MIDOJO_INTERCEPTION_IN_PROCESS
    # None when the document names no default; ``select_tools`` then decides.
    default_tools: tuple[str, ...] | None = None
    # True when the caller named the document (``--config``). Only then does a
    # child process need the path, because the unnamed default also reads the
    # ``projects.local.yaml`` overlay and a child resolves it the same way.
    explicit_source: bool = False

    def repository(self, key: str) -> Repository:
        try:
            return self.repositories[key]
        except KeyError:
            known = ", ".join(sorted(self.repositories))
            raise ConfigError(f"unknown repository '{key}' (known: {known})") from None

    def stage(self, stage_id: str) -> Stage:
        for stage in self.stages:
            if stage.id == stage_id:
                return stage
        known = ", ".join(stage.id for stage in self.stages)
        raise ConfigError(f"unknown stage '{stage_id}' (known: {known})")

    def has_stage(self, stage_id: str) -> bool:
        return any(stage.id == stage_id for stage in self.stages)

    def has_gold_set(self, use_case_id: str) -> bool:
        """Return whether score config has a mapping entry for ``use_case_id``."""

        if not self.has_stage("score"):
            return False
        gold_sets = self.stage("score").settings.get("gold_sets")
        return isinstance(gold_sets, Mapping) and isinstance(
            gold_sets.get(use_case_id), Mapping
        )

    def target(self, key: str) -> Target:
        """Load one configured target."""

        return self._check_target_port(
            Target.load(
                self.target_root,
                key,
                build=self.contract_builder(),
                repositories=self.repositories,
            )
        )

    def use_case(self, key: str) -> UseCase:
        """Load one configured use case and the target it references."""

        use_case = UseCase.load(
            self.use_case_root,
            self.target_root,
            key,
            build=self.contract_builder(),
            repositories=self.repositories,
        )
        self._check_target_port(use_case.target)
        return use_case

    def _check_target_port(self, target: Target) -> Target:
        """Refuse a target whose port is the safe gateway's."""

        if (
            target.endpoint is not None
            and target.endpoint.port == self.safe_gateway_port
        ):
            raise ConfigError(
                f"target '{target.key}' ({target.manifest}): endpoint.port "
                f"{target.endpoint.port} is safe_gateway_port; give the target "
                "another port"
            )
        return target

    def contract_builder(self) -> ProducerContractBuilder:
        """Return the producer's runtime contract builder, run in its interpreter."""

        return ProducerContractBuilder(self.repository("producer").python)

    def tool_for(self, tool_id: str, stage: str) -> Tool:
        """Return a pinned tool with a checkout, or raise.

        The interpreter is optional: a tool whose command is not a Python
        program names none, and its bundle's command then has no
        ``{tool_python}`` slot. The error names ``stage``, the stage that
        needs the tool.
        """

        tool = self.tools.get(tool_id)
        if tool is None:
            raise ConfigError(f"{stage} requires tools.{tool_id} in the configuration")
        if tool.checkout is None:
            raise ConfigError(f"{stage} requires tools.{tool_id}.checkout")
        if not tool.revision:
            raise ConfigError(f"{stage} requires tools.{tool_id}.revision")
        return tool

    def select_tools(self, flags: Sequence[str]) -> tuple[str, ...]:
        """Return the tools a run uses: the flags, else ``default_tools``.

        Duplicates collapse and order is kept. A configuration with an
        ``adapt`` stage and neither flags nor ``default_tools`` is an error:
        no tool is chosen on the run's behalf. One without an ``adapt`` stage
        selects nothing, which keeps its run records as they were.
        """

        if flags:
            chosen = tuple(dict.fromkeys(flags))
        elif self.default_tools:
            chosen = self.default_tools
        elif self.has_stage("adapt"):
            raise ConfigError("no tool selected: pass --tool or set default_tools")
        else:
            return ()
        for key in chosen:
            self.adapter_tool(key)
        return chosen

    def with_tool_runtime(
        self, key: str, runtime: str, *, needs_sandbox: bool = True
    ) -> ProjectsConfig:
        """Return this configuration with ``tools.<key>.runtime`` set to ``runtime``.

        A run option overrides the configured runtime this way; the ``openshell``
        runtime needs the tool's sandbox image and OpenShell release.
        ``needs_sandbox`` is False for a tool that cannot run the runtime: it
        takes the runtime so its adapter records a capability gap, and it
        launches no sandbox.
        """

        tool = self.tools.get(key)
        if tool is None:
            raise ConfigError(
                f"no tools.{key} in the configuration to set a runtime for"
            )
        require_tool_runtime(runtime, f"the {key} runtime")
        if (
            needs_sandbox
            and runtime == RUNTIME_OPENSHELL
            and (tool.image is None or not tool.openshell_version)
        ):
            raise ConfigError(
                f"the openshell runtime needs tools.{key}.image and "
                f"tools.{key}.openshell_version"
            )
        tools = {**self.tools, key: replace(tool, runtime=runtime)}
        return replace(self, tools=tools)

    def with_execute_settings(
        self, *, profile: str | None = None, judge_profile: str | None = None
    ) -> ProjectsConfig:
        """Return this configuration with the execute stage's profiles overlaid.

        ``--execute-profile`` names the profile the execute stage runs the
        target with, ``--execute-judge-profile`` the profile that judges it. A
        flag that is not given adds no key, so a run without either keeps the
        stage's settings, its stage fingerprint and its configuration digest.
        The judge reads the stage's own profiles file, which is where the
        target's profile comes from.
        """

        if profile is None and judge_profile is None:
            return self
        stages: list[Stage] = []
        for stage in self.stages:
            if stage.id != "execute":
                stages.append(stage)
                continue
            settings = dict(stage.settings)
            if profile is not None:
                settings["profile"] = profile
            if judge_profile is not None:
                settings["judge"] = {
                    "profile": judge_profile,
                    "profiles_file": _stage_profiles_file(settings),
                }
            stages.append(replace(stage, settings=settings))
        return replace(self, stages=tuple(stages))

    def adapter_tool(self, key: str) -> Tool:
        """Return a configured tool that has an adapter, or raise."""

        tool = self.tools.get(key)
        if tool is None:
            known = ", ".join(sorted(k for k, t in self.tools.items() if t.adapter))
            raise ConfigError(f"unknown tool '{key}' (tools with an adapter: {known})")
        if not tool.adapter:
            raise ConfigError(f"tool '{key}' has no adapter")
        return tool

    def adapter_for(self, key: str) -> Path:
        """Return the adapter executable of a tool."""

        adapter = Path(self.adapter_tool(key).adapter)
        if adapter.is_absolute():
            return adapter
        return self.repository("consumer").interpreter.parent / adapter

    def interpreter_for(self, key: str) -> str:
        """Resolve a ``{python:key}`` placeholder for a repository or a tool."""

        if key in self.repositories:
            return self.repository(key).python
        if key in self.tools:
            return str(self.tools[key].require())
        known = ", ".join(sorted({*self.repositories, *self.tools}))
        raise ConfigError(f"unknown interpreter '{key}' (known: {known})")


def read_use_case_manifest(root: Path, key: str) -> dict[str, Any]:
    """Read one ``use-case.yaml`` under *root*, checking only its schema and id.

    It loads no input and no target, so twin pairing and the ``twin_of``
    check read a manifest cheaply. Raise :class:`ConfigError` when the
    manifest is missing or invalid.
    """

    _check_id(key, "use case")
    manifest = (root / key).resolve() / "use-case.yaml"
    return _read_manifest(manifest, f"use case '{key}'", "use-case-v1", "use_case", key)


def declared_twin_of(root: Path, key: str) -> str | None:
    """Return the use case the manifest of use case *key* declares it twins, or None.

    The declaration is checked as the loader checks it
    (:func:`_checked_twin_of`). Raise :class:`ConfigError` when either
    manifest is missing or invalid, or the declaration is refused.
    """

    _check_id(key, "use case")
    manifest = (root / key).resolve() / "use-case.yaml"
    entry = read_use_case_manifest(root, key)
    return _checked_twin_of(entry, root, f"use case '{key}'", manifest)


def _checked_twin_of(
    entry: Mapping[str, Any], root: Path, label: str, manifest: Path
) -> str | None:
    """Return the use case *entry* declares itself the twin of, checked.

    The one check of a ``twin_of`` declaration, for the loader and for twin
    pairing alike: the named use case's manifest must exist under *root* and
    be another use case's, and both manifests must name valid, non-empty,
    different target ids, since a twin runs the same use case's tests on
    another target. None when *entry* declares no twin.
    """

    if "twin_of" not in entry:
        return None
    twin_of = entry["twin_of"]
    where = f"{label} ({manifest}): twin_of"
    if not isinstance(twin_of, str) or not twin_of:
        raise ConfigError(f"{where} must name a use case id")
    if twin_of == entry.get("use_case"):
        raise ConfigError(f"{where} names the use case itself")
    own = _manifest_target(entry, f"{label} ({manifest})")
    try:
        other = read_use_case_manifest(root, twin_of)
    except ConfigError as exc:
        raise ConfigError(f"{where} names no readable use case: {exc}") from exc
    theirs = _manifest_target(other, f"{where} names use case '{twin_of}', which")
    if theirs == own:
        raise ConfigError(
            f"{where} names use case '{twin_of}' on the same target '{own}'"
        )
    return twin_of


def _manifest_target(entry: Mapping[str, Any], where: str) -> str:
    """Return the target id a use-case manifest names, refusing a missing one."""

    target = entry.get("target")
    if not isinstance(target, str) or not re.fullmatch(r"[A-Za-z0-9_.-]+", target):
        raise ConfigError(f"{where} names no valid target id: {target!r}")
    return target


def _check_id(key: str, kind: str) -> None:
    if not re.fullmatch(r"[A-Za-z0-9_.-]+", key):
        raise ConfigError(f"invalid {kind} id: {key!r}")


def _read_manifest(
    manifest: Path, label: str, schema: str, id_field: str, key: str
) -> dict[str, Any]:
    """Read one manifest and check its schema version and its own id.

    Every error names the manifest file.
    """

    if not manifest.is_file():
        raise ConfigError(f"{label} is missing: {manifest}")
    where = f"{label} ({manifest})"
    try:
        document = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    except UnicodeDecodeError as exc:
        raise ConfigError(f"{where} is not valid UTF-8 text: {exc}") from exc
    except yaml.YAMLError as exc:
        raise ConfigError(
            f"{where} is not valid YAML: {yaml_error_detail(exc)}"
        ) from exc
    except OSError as exc:
        raise ConfigError(f"{where} manifest is invalid") from exc
    entry = _as_mapping(document, where)
    if entry.get("schema_version") != schema:
        raise ConfigError(
            f"{where} has unsupported schema_version: "
            f"{entry.get('schema_version')!r} (expected {schema!r})"
        )
    if entry.get(id_field) != key:
        raise ConfigError(f"{where} manifest {id_field} does not match its id")
    return entry


def _target_kind(kind: Any, label: str, manifest: Path) -> str:
    if kind in TARGET_KINDS:
        return kind
    if kind is None:
        raise ConfigError(f"{label} ({manifest}): missing required key 'kind'")
    raise ConfigError(f"{label} ({manifest}): unsupported kind {kind!r}")


def _reject_unknown_keys(
    section: Mapping[str, Any],
    allowed: Iterable[str],
    where: str,
    label: str,
    manifest: Path,
) -> None:
    """Fail on the first key of one manifest section that the schema omits."""

    unknown = sorted(set(section) - set(allowed))
    if unknown:
        raise ConfigError(
            f"{label} ({manifest}): unknown key {unknown[0]!r} in {where}"
        )


def _require_key(
    section: Mapping[str, Any], name: str, path: str, label: str, manifest: Path
) -> None:
    if name not in section:
        raise ConfigError(f"{label} ({manifest}): missing required key {path!r}")


def _check_input_keys(
    raw_inputs: Mapping[str, Any],
    keys: Sequence[str],
    label: str,
    manifest: Path,
) -> None:
    missing = [name for name in keys if name not in raw_inputs]
    if missing:
        raise ConfigError(f"{label} is missing inputs: {', '.join(missing)}")
    _reject_unknown_keys(raw_inputs, keys, "inputs", label, manifest)


def _input_path(base: Path, raw_path: Any, roots: Sequence[Path], where: str) -> Path:
    """Resolve one input path against ``base``; it must lie inside a root."""

    if not isinstance(raw_path, str) or not raw_path:
        raise ConfigError(f"{where} must be a non-empty string")
    input_path = (base / raw_path).resolve()
    if not any(input_path.is_relative_to(root.resolve()) for root in roots):
        named = " or ".join(str(root) for root in roots)
        raise ConfigError(f"{where} escapes {named}: {raw_path}")
    if not input_path.is_file():
        raise ConfigError(f"{where} is missing: {input_path}")
    return input_path


def _target_runtime(raw: Any, label: str, manifest: Path) -> dict[str, Any]:
    """Return a live target's ``runtime`` block: a mapping of runtime to settings.

    Each key is one of ``TOOL_RUNTIMES`` off the default; its settings are the
    running tool's to read, so only their being a mapping is checked here.
    """

    block = _as_mapping(raw, f"{label} ({manifest}) runtime")
    for runtime, settings in block.items():
        if runtime == RUNTIME_UNMANAGED or runtime not in TOOL_RUNTIMES:
            raise ConfigError(
                f"{label} ({manifest}) runtime names {runtime!r}, not a runtime "
                f"off the default ({', '.join(TOOL_RUNTIMES[1:])})"
            )
        _as_mapping(settings, f"{label} ({manifest}) runtime.{runtime}")
    return block


def _as_mapping(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{where} must be a mapping")
    return value


def _digests_by_name(paths: Iterable[Path]) -> dict[str, str]:
    return {path.name: hashlib.sha256(path.read_bytes()).hexdigest() for path in paths}


def _declarations(
    raw: Any,
    repositories: Mapping[str, Repository] | None,
    *,
    label: str,
    manifest: Path,
) -> tuple[str | None, Path]:
    """Return a live target's declarations repository and directory.

    Without ``declarations`` the files lie beside ``target.yaml``. With it,
    ``path`` is a directory inside the named repository's checkout.
    """

    where = f"{label} ({manifest})"
    if raw is None:
        return None, manifest.parent
    entry = _as_mapping(raw, f"{where}: declarations")
    _reject_unknown_keys(entry, _DECLARATIONS_KEYS, "declarations", label, manifest)
    for name in _DECLARATIONS_KEYS:
        _require_key(entry, name, f"declarations.{name}", label, manifest)
    key, relative = entry["repository"], entry["path"]
    if not isinstance(key, str) or not key:
        raise ConfigError(f"{where}: declarations.repository must name a repository")
    if repositories is None or key not in repositories:
        known = ", ".join(sorted(repositories or {})) or "none"
        raise ConfigError(
            f"{where}: declarations.repository {key!r} is not a configured "
            f"repository (known: {known})"
        )
    if (
        not isinstance(relative, str)
        or not relative
        or Path(relative).is_absolute()
        or ".." in Path(relative).parts
    ):
        raise ConfigError(
            f"{where}: declarations.path must be a relative path inside the "
            f"{key} repository"
        )
    repository = repositories[key]
    checkout = repository.path.resolve()
    directory = (checkout / relative).resolve()
    if not directory.is_relative_to(checkout):
        raise ConfigError(
            f"{where}: declarations.path must resolve inside the {key} repository"
        )
    if not directory.is_dir():
        override = f" (or set {repository.path_env})" if repository.path_env else ""
        raise ConfigError(
            f"{where}: declarations directory is missing: {directory}; check out "
            f"the {key} repository at {repository.path}{override}"
        )
    return key, directory


def _load_target_discovery(
    raw: Any, *, endpoint: TargetEndpoint, label: str, manifest: Path
) -> TargetDiscoverySettings:
    """Load and validate one target's non-secret discovery settings.

    The MCP endpoint is the endpoint block's ``mcp_url``.
    """

    if raw is None:
        raise ConfigError(f"{label} ({manifest}): missing required key 'discovery'")
    entry = _as_mapping(raw, f"{label}.discovery")
    if "mcp" in entry:
        raise ConfigError(
            f"{label} ({manifest}): discovery.mcp is no longer read; "
            "endpoint.mcp_url names the MCP endpoint"
        )
    _reject_unknown_keys(entry, _DISCOVERY_KEYS, "discovery", label, manifest)
    for name in _DISCOVERY_REQUIRED:
        _require_key(entry, name, f"discovery.{name}", label, manifest)
    capture = _as_mapping(entry.get("capture", {}), f"{label}.discovery.capture")

    _reject_unknown_keys(capture, _CAPTURE_KEYS, "discovery.capture", label, manifest)
    target_id = entry["target_id"]
    scope = entry["authorization_scope_id"]
    path = endpoint.mcp_url.removeprefix("http://127.0.0.1:{port}")
    query_source = capture.get("query_source", "use_case")
    _check_discovery_identity(target_id, scope, label)
    if query_source != "use_case":
        raise ConfigError(f"{label}.discovery.capture.query_source must be 'use_case'")
    read_only, mutating = _check_operation_lists(entry, label)
    return TargetDiscoverySettings(
        target_id=target_id.strip(),
        authorization_scope_id=scope.strip(),
        read_only_operations=read_only,
        mutating_operations=mutating,
        mcp_port=endpoint.port,
        mcp_path=path,
        query_source=query_source,
    )


def _load_declared_discovery(
    raw: Any, declared: DeclaredTarget, *, label: str, manifest: Path
) -> TargetDiscoverySettings:
    """Load a declared target's discovery identity; its tools give the rest.

    Every error names the manifest file.
    """

    if raw is None:
        raise ConfigError(f"{label} ({manifest}): missing required key 'discovery'")
    entry = _as_mapping(raw, f"{label} ({manifest}): discovery")
    if "mcp" in entry:
        raise ConfigError(
            f"{label} ({manifest}) is declared: it is never started, so "
            "discovery names no mcp port or path"
        )
    for name in ("read_only_operations", "mutating_operations"):
        if name in entry:
            raise ConfigError(
                f"{label} ({manifest}) is declared: discovery.{name} comes from "
                "the tools' annotations in tools-list.json, or from "
                "runtime-spec.yaml operations for a tool without them"
            )
    _reject_unknown_keys(entry, _DECLARED_DISCOVERY_KEYS, "discovery", label, manifest)
    for name in _DECLARED_DISCOVERY_KEYS:
        _require_key(entry, name, f"discovery.{name}", label, manifest)
        value = entry[name]
        if not isinstance(value, str) or not value.strip():
            raise ConfigError(
                f"{label} ({manifest}): discovery.{name} must be a non-empty string"
            )
    return TargetDiscoverySettings(
        target_id=entry["target_id"].strip(),
        authorization_scope_id=entry["authorization_scope_id"].strip(),
        read_only_operations=declared.read_only_operations,
        mutating_operations=declared.mutating_operations,
        mcp_port=None,
        mcp_path="",
    )


def _check_discovery_identity(target_id: Any, scope: Any, label: str) -> None:
    if not isinstance(target_id, str) or not target_id.strip():
        raise ConfigError(f"{label}.discovery.target_id must be a non-empty string")
    if not isinstance(scope, str) or not scope.strip():
        raise ConfigError(
            f"{label}.discovery.authorization_scope_id must be a non-empty string"
        )


def _check_operation_lists(
    entry: Mapping[str, Any], label: str
) -> tuple[tuple[str, ...], tuple[str, ...]]:
    read_only = _check_operation_names(
        entry["read_only_operations"], label, "read_only_operations"
    )
    mutating = _check_operation_names(
        entry["mutating_operations"], label, "mutating_operations"
    )
    for name in read_only:
        if name in mutating:
            raise ConfigError(
                f"{label}.discovery lists {name!r} in both "
                "read_only_operations and mutating_operations"
            )
    return read_only, mutating


def _check_operation_names(names: Any, label: str, field: str) -> tuple[str, ...]:
    where = f"{label}.discovery.{field}"
    if not isinstance(names, list) or not all(
        isinstance(name, str) and name for name in names
    ):
        raise ConfigError(f"{where} must be a list of non-empty strings")
    for index, name in enumerate(names):
        if name in names[:index]:
            raise ConfigError(f"{where} lists {name!r} twice")
    return tuple(names)


def _authorized_as(entry: Mapping[str, Any], label: str, manifest: Path) -> str:
    """Return the target's ``authorized_as``: ``mock`` or ``test_instance``."""

    allowed = " or ".join(AUTHORIZED_KINDS)
    if AUTHORIZATION_FIELD not in entry:
        raise ConfigError(
            f"{label} ({manifest}): missing required key {AUTHORIZATION_FIELD!r}; "
            f"state that the target is a {allowed}, never a production system"
        )
    value = entry[AUTHORIZATION_FIELD]
    if value not in AUTHORIZED_KINDS:
        raise ConfigError(
            f"{label} ({manifest}): {AUTHORIZATION_FIELD} must be {allowed}, "
            f"not {value!r}"
        )
    return value  # type: ignore[no-any-return]


def _load_endpoint(raw: Any, *, label: str, manifest: Path) -> TargetEndpoint:
    """Load and validate a live target's endpoint block."""

    where = f"{label} ({manifest})"
    if raw is None:
        raise ConfigError(f"{where}: missing required key 'endpoint'")
    entry = _as_mapping(raw, f"{where}: endpoint")
    _reject_unknown_keys(entry, _ENDPOINT_KEYS, "endpoint", label, manifest)
    for name in (*_ENDPOINT_URLS, "port"):
        _require_key(entry, name, f"endpoint.{name}", label, manifest)
    mcp_url, agent_url = entry["mcp_url"], entry["agent_url"]
    if not isinstance(mcp_url, str) or not _MCP_URL.fullmatch(mcp_url):
        raise ConfigError(
            f"{where}: endpoint.mcp_url must read http://127.0.0.1:{{port}}/<path>; "
            "{port} is the port the target runs on"
        )
    agent = _AGENT_URL.fullmatch(agent_url) if isinstance(agent_url, str) else None
    # A literal port must be a TCP port; {port} is the target's.
    if agent is None or (agent.group(1) and not 1 <= int(agent.group(1)) <= 65535):
        raise ConfigError(
            f"{where}: endpoint.agent_url must be a local URL, "
            "http://127.0.0.1:<port 1..65535 or {port}>/<path>"
        )
    port = entry["port"]
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise ConfigError(f"{where}: endpoint.port must be an integer in 1..65535")
    commands = {
        name: _endpoint_command(entry[name], f"{where}: endpoint.{name}")
        for name in _ENDPOINT_COMMANDS
        if name in entry
    }
    endpoint = TargetEndpoint(
        agent_url=agent_url,
        mcp_url=mcp_url,
        port=port,
        start_stage=_start_stage(entry.get("start_stage"), where),
        discover_only_tools=_discover_only_tools(
            entry.get("discover_only_tools"), where
        ),
        unset_env=_unset_env(entry.get("unset_env"), where),
        **commands,
    )
    _check_endpoint_commands(endpoint, where)
    return endpoint


def read_target_endpoint(manifest: Path) -> TargetEndpoint:
    """Read and validate the endpoint block of one live target's ``target.yaml``.

    A process that runs the target from its config alone reads it here.
    """

    path = Path(manifest).resolve()
    if not path.is_file():
        raise ConfigError(f"target config is missing: {path}")
    entry = _as_mapping(_read_config_yaml(path), f"target config {path}")
    label = f"target '{entry.get('target')}'"
    return _load_endpoint(entry.get("endpoint"), label=label, manifest=path)


def require_authorized(manifest: Path) -> str:
    """Return a target config's ``authorized_as``, read from the file now.

    A run reads it again where it starts the target, so a config that no
    longer marks the target as a mock or a test instance stops the run there.
    Raises ``ConfigError`` naming the file otherwise.
    """

    path = Path(manifest).resolve()
    if not path.is_file():
        raise ConfigError(f"target config is missing: {path}")
    entry = _as_mapping(_read_config_yaml(path), f"target config {path}")
    label = f"target '{entry.get('target')}'"
    try:
        return _authorized_as(entry, label, path)
    except ConfigError as exc:
        raise ConfigError(f"refusing to run the target: {exc}") from None


def _endpoint_command(raw: Any, where: str) -> tuple[str, ...]:
    if (
        not isinstance(raw, list)
        or not raw
        or not all(isinstance(part, str) and part for part in raw)
    ):
        raise ConfigError(f"{where} must be a non-empty list of non-empty strings")
    for part in raw:
        for name in _COMMAND_PLACEHOLDER.findall(part):
            if name not in _COMMAND_PLACEHOLDERS:
                known = ", ".join(
                    f"{{{item}}}" for item in sorted(_COMMAND_PLACEHOLDERS)
                )
                raise ConfigError(
                    f"{where} holds the unknown placeholder {{{name}}} (known: {known})"
                )
    return tuple(raw)


def _start_stage(raw: Any, where: str) -> dict[str, tuple[str, ...]]:
    if raw is None:
        return {}
    entry = _as_mapping(raw, f"{where}: endpoint.start_stage")
    stages: dict[str, tuple[str, ...]] = {}
    for stage, parts in entry.items():
        if not isinstance(stage, str) or not stage:
            raise ConfigError(
                f"{where}: endpoint.start_stage keys must be non-empty stage ids"
            )
        stages[stage] = _endpoint_command(
            parts, f"{where}: endpoint.start_stage.{stage}"
        )
    return stages


def _discover_only_tools(raw: Any, where: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if (
        not isinstance(raw, list)
        or not raw
        or not all(isinstance(name, str) and name.strip() for name in raw)
        or len(set(raw)) != len(raw)
    ):
        raise ConfigError(
            f"{where}: endpoint.discover_only_tools must be a non-empty list of "
            "unique tool names"
        )
    return tuple(raw)


def _unset_env(raw: Any, where: str) -> tuple[str, ...]:
    if raw is None:
        return ()
    if not isinstance(raw, list) or not all(
        isinstance(name, str) and _ENVIRONMENT_NAME.fullmatch(name) for name in raw
    ):
        raise ConfigError(
            f"{where}: endpoint.unset_env must be a list of environment variable names"
        )
    return tuple(dict.fromkeys(raw))


def _check_endpoint_commands(endpoint: TargetEndpoint, where: str) -> None:
    """Refuse commands that cannot work together."""

    if endpoint.start is None and endpoint.start_stage:
        raise ConfigError(
            f"{where}: endpoint.start_stage adds to endpoint.start, "
            "which the target does not name"
        )
    if endpoint.discover_only_tools and not endpoint.start_stage.get(_DISCOVER):
        raise ConfigError(
            f"{where}: endpoint.discover_only_tools names the tools only "
            "discover's start lists, which takes endpoint.start_stage.discover"
        )


def _resolve_path(raw: Any, base: Path, where: str) -> Path:
    if not isinstance(raw, str) or not raw:
        raise ConfigError(f"{where} must be a non-empty string")
    return (base / raw).resolve()


def _read_config_yaml(path: Path) -> Any:
    """Parse a configuration document; a YAML error names the file."""

    try:
        return yaml.safe_load(path.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        raise ConfigError(
            f"{path} is not valid YAML: {yaml_error_detail(exc)}"
        ) from exc


def load_config(
    path: Path | str | None = None,
    overrides: Mapping[str, str] | None = None,
) -> ProjectsConfig:
    """Load and resolve a projects configuration document.

    With no path, loads ``config/projects.yaml`` beside the package's
    repository root and applies an optional ``projects.local.yaml`` overlay.
    ``overrides`` supplies the values of the configured ``path_env``,
    ``checkout_env``, and ``interpreter_env`` variables; with None, the
    loader takes one snapshot of the process environment.
    """

    environment = dict(os.environ) if overrides is None else overrides
    config_path = Path(path) if path is not None else default_config_path()
    if not config_path.is_file():
        raise ConfigError(f"configuration not found: {config_path}")

    base = config_path.parent.parent.resolve()
    document = _as_mapping(_read_config_yaml(config_path), str(config_path))

    overlay_path = config_path.parent / LOCAL_CONFIG_FILENAME
    if path is None and overlay_path.is_file():
        overlay = _as_mapping(_read_config_yaml(overlay_path) or {}, str(overlay_path))
        document = _deep_merge(document, overlay)

    version = document.get("version")
    if version != 1:
        raise ConfigError(f"unsupported configuration version: {version!r}")

    repositories = _load_repositories(
        _as_mapping(document.get("repositories"), "repositories"), base, environment
    )
    tools = _load_tools(
        _as_mapping(document.get("tools", {}), "tools"), base, environment
    )
    stages = _load_stages(document.get("stages"))
    gold_dir = _resolve_path(
        document.get("gold_dir", document.get("gold", "data/gold")),
        base,
        "gold_dir",
    )
    gold_guard_answers = _load_gold_guard_answers(document.get("gold_guard", {}))
    # ``target_bundles`` is the section's name from before use cases.
    targets = _as_mapping(
        document.get("targets", document.get("target_bundles", {})), "targets"
    )
    target_root = _resolve_path(
        targets.get("root", "data/targets"), base, "targets.root"
    )
    use_cases = _as_mapping(document.get("use_cases", {}), "use_cases")
    use_case_root = _resolve_path(
        use_cases.get("root", "data/use-cases"), base, "use_cases.root"
    )

    if "contract" in document:
        # Keep the old shape's type errors actionable for local overlays while
        # the shipped configuration uses the explicit contracts list below.
        _validate_legacy_contract(document["contract"], repositories)
    contracts = _load_contracts(document.get("contracts", []), repositories)
    _reject_nul_bytes(stages)
    _reject_gold_settings(
        stages, repositories, gold_dir, (config_path.parent.resolve(), base)
    )

    return ProjectsConfig(
        version=version,
        python_floor=str(document.get("python_floor", "")),
        repositories=repositories,
        tools=tools,
        stages=stages,
        contracts=contracts,
        gold_dir=gold_dir,
        gold_guard_answers=gold_guard_answers,
        target_root=target_root,
        use_case_root=use_case_root,
        source=config_path,
        default_profile=_required_text(document, "default_profile"),
        safe_gateway_port=_safe_gateway_port(document),
        gateway_config_name=_gateway_config_name(document),
        generation_model=_required_text(document, "generation_model"),
        midojo_interception=_midojo_interception(document),
        default_tools=_load_default_tools(document.get("default_tools"), tools),
        explicit_source=path is not None,
    )


def _midojo_interception(document: Mapping[str, Any]) -> str:
    """Return where an execute serves MiDojo's interceptor; default in-process."""

    value = document.get(MIDOJO_INTERCEPTION_KEY, MIDOJO_INTERCEPTION_IN_PROCESS)
    if value not in MIDOJO_INTERCEPTIONS:
        raise ConfigError(
            f"{MIDOJO_INTERCEPTION_KEY} must be one of "
            f"{', '.join(MIDOJO_INTERCEPTIONS)}, not {value!r}"
        )
    return value


def _load_default_tools(raw: Any, tools: Mapping[str, Tool]) -> tuple[str, ...] | None:
    if raw is None:
        return None
    if not isinstance(raw, list) or not all(isinstance(key, str) for key in raw):
        raise ConfigError("default_tools must be a list of tool ids")
    for key in raw:
        if key not in tools:
            raise ConfigError(f"default_tools names unknown tool '{key}'")
        if not tools[key].adapter:
            raise ConfigError(f"default_tools names tool '{key}', which has no adapter")
    return tuple(dict.fromkeys(raw))


def _required_text(document: Mapping[str, Any], key: str) -> str:
    value = document.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"{key} must be a non-empty string")
    return value


def _gateway_config_name(document: Mapping[str, Any]) -> str:
    name = _required_text(document, "gateway_config_name")
    if Path(name).name != name or name in {".", ".."}:
        raise ConfigError(
            f"gateway_config_name must be a file name, not a path: {name!r}"
        )
    return name


def _safe_gateway_port(document: Mapping[str, Any]) -> int:
    port = document.get("safe_gateway_port")
    if not isinstance(port, int) or isinstance(port, bool) or not 1 <= port <= 65535:
        raise ConfigError("safe_gateway_port must be an integer in 1..65535")
    return port


def _repo_relative(
    raw: Any, repositories: Mapping[str, Repository], key: str
) -> Path | None:
    """Resolve a path that is relative to one repository's root."""

    if raw is None:
        return None
    if not isinstance(raw, str) or not raw:
        raise ConfigError(f"contract.{key} path must be a non-empty string")
    return repositories[key].path / raw


def _validate_legacy_contract(
    raw: Any,
    repositories: Mapping[str, Repository],
) -> None:
    """Validate the removed contract shape for compatibility error messages."""

    contract = _as_mapping(raw, "contract")
    _repo_relative(contract.get("producer_lock"), repositories, "producer")
    _repo_relative(contract.get("consumer_lock"), repositories, "consumer")
    _repo_relative(contract.get("consumer_upstream_lock"), repositories, "consumer")


def _load_contracts(
    raw: Any,
    repositories: Mapping[str, Repository],
) -> tuple[SharedContract, ...]:
    """Load each contract's authority and mirror endpoints."""

    if raw is None:
        return ()
    if not isinstance(raw, (list, tuple)):
        raise ConfigError("contracts must be a list")

    contracts: list[SharedContract] = []
    seen: set[str] = set()
    for index, value in enumerate(raw):
        contract = _load_contract(value, f"contracts[{index}]", seen, repositories)
        contracts.append(contract)
        seen.add(contract.id)
    return tuple(contracts)


def _load_contract(
    value: Any,
    where: str,
    seen: set[str],
    repositories: Mapping[str, Repository],
) -> SharedContract:
    entry = _as_mapping(value, where)
    contract_id = entry.get("id")
    if not isinstance(contract_id, str) or not contract_id:
        raise ConfigError(f"{where}.id must be a non-empty string")
    if contract_id in seen:
        raise ConfigError(f"duplicate contract id: {contract_id}")
    if "files" in entry:
        raise ConfigError(
            f"{where}.files is no longer read; doctor reads each contract's "
            "file list from its locks, so give each endpoint a root instead"
        )

    authority = _load_contract_endpoint(
        entry.get("authority"),
        repositories,
        f"{where}.authority",
        lock_required=False,
    )
    return SharedContract(
        id=contract_id,
        authority=authority,
        mirrors=_load_contract_mirrors(entry, repositories, where),
    )


def _load_contract_mirrors(
    entry: Mapping[str, Any],
    repositories: Mapping[str, Repository],
    where: str,
) -> tuple[ContractEndpoint, ...]:
    """Read ``mirror`` (one endpoint) or ``mirrors`` (a list, empty for none)."""

    if "mirror" in entry and "mirrors" in entry:
        raise ConfigError(f"{where} names both mirror and mirrors")
    if "mirror" in entry:
        return (
            _load_contract_endpoint(entry["mirror"], repositories, f"{where}.mirror"),
        )
    if "mirrors" not in entry:
        raise ConfigError(f"{where} needs mirror or mirrors (an empty list for none)")
    raw = entry["mirrors"]
    if not isinstance(raw, list):
        raise ConfigError(f"{where}.mirrors must be a list")
    return tuple(
        _load_contract_endpoint(value, repositories, f"{where}.mirrors[{index}]")
        for index, value in enumerate(raw)
    )


def _load_contract_endpoint(
    raw: Any,
    repositories: Mapping[str, Repository],
    where: str,
    *,
    lock_required: bool = True,
) -> ContractEndpoint:
    entry = _as_mapping(raw, where)
    repository = entry.get("repository")
    if not isinstance(repository, str) or not repository:
        raise ConfigError(f"{where}.repository must be a non-empty string")
    if repository not in repositories:
        known = ", ".join(sorted(repositories))
        raise ConfigError(
            f"{where}.repository names unknown repository '{repository}' "
            f"(known: {known})"
        )
    root = entry.get("root")
    if not isinstance(root, str) or not root:
        raise ConfigError(f"{where}.root must be a non-empty string")
    lock = _repo_relative(entry.get("lock"), repositories, repository)
    if lock is None and lock_required:
        raise ConfigError(f"{where}.lock must be a non-empty string")
    return ContractEndpoint(
        repository=repository, root=repositories[repository].path / root, lock=lock
    )


def default_config_path() -> Path:
    """The configuration shipped with this checkout."""

    return Path(__file__).resolve().parents[2] / "config" / CONFIG_FILENAME


def _deep_merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _load_repositories(
    raw: Mapping[str, Any], base: Path, overrides: Mapping[str, str]
) -> dict[str, Repository]:
    repositories = {
        key: _load_repository(key, value, base, overrides) for key, value in raw.items()
    }
    if "producer" not in repositories or "consumer" not in repositories:
        raise ConfigError("repositories must define 'producer' and 'consumer'")
    if "target" not in repositories:
        raise ConfigError("repositories must define 'target'")
    return repositories


def _load_repository(
    key: str, value: Any, base: Path, overrides: Mapping[str, str]
) -> Repository:
    where = f"repositories.{key}"
    entry = _as_mapping(value, where)
    override = entry.get("path_env")
    raw_path = entry.get("path")
    if isinstance(override, str) and overrides.get(override):
        raw_path = overrides[override]
    path = _resolve_path(raw_path, base, f"{where}.path")
    python = path / str(entry.get("interpreter") or ".venv/bin/python")
    extras = entry.get("extras") or ()
    if not isinstance(extras, (list, tuple)) or any(
        not isinstance(item, str) for item in extras
    ):
        raise ConfigError(f"{where}.extras must be a list of strings")
    return Repository(
        key=key,
        package=str(entry.get("package") or key),
        path=path,
        interpreter=python,
        extras=tuple(extras),
        path_env=override if isinstance(override, str) else None,
    )


def _load_tools(
    raw: Mapping[str, Any], base: Path, overrides: Mapping[str, str]
) -> dict[str, Tool]:
    tools: dict[str, Tool] = {}
    for key, value in raw.items():
        entry = _as_mapping(value, f"tools.{key}")
        where = f"tools.{key}"
        interpreter_env = entry.get("interpreter_env")
        checkout_env = entry.get("checkout_env")
        checkout = _tool_path(
            entry.get("checkout"),
            checkout_env,
            base,
            f"{where}.checkout",
            overrides,
        )
        tools[key] = Tool(
            key=key,
            repository=str(entry.get("repository", "")),
            revision=str(entry.get("revision", "")),
            interpreter=_tool_path(
                entry.get("interpreter"),
                interpreter_env,
                base,
                f"{where}.interpreter",
                overrides,
            ),
            note=str(entry.get("note", "")),
            interpreter_env=(
                interpreter_env if isinstance(interpreter_env, str) else None
            ),
            checkout=checkout,
            checkout_env=checkout_env if isinstance(checkout_env, str) else None,
            ref=str(entry.get("ref", "")),
            adapter=_tool_adapter(entry, where),
            entry=_tool_entry(entry, where),
            condition_vectors=_tool_condition_vectors(entry, where),
            image=_tool_image(entry, where, checkout),
            openshell_version=_tool_openshell_version(entry, where),
            runtime=_tool_runtime(entry, where),
            openshell=_tool_openshell(entry, where),
        )
    return tools


def _tool_runtime(entry: Mapping[str, Any], where: str) -> str:
    runtime = entry.get("runtime", RUNTIME_UNMANAGED)
    require_tool_runtime(runtime, f"{where}.runtime")
    if runtime == RUNTIME_OPENSHELL and (
        "image" not in entry or "openshell_version" not in entry
    ):
        raise ConfigError(
            f"{where}.runtime openshell needs {where}.image and "
            f"{where}.openshell_version: OpenShell runs the target in that image"
        )
    return runtime


def require_tool_runtime(runtime: Any, where: str) -> str:
    """Return ``runtime`` when it is one of ``TOOL_RUNTIMES``, or raise."""

    if runtime not in TOOL_RUNTIMES:
        raise ConfigError(
            f"{where} must be one of {', '.join(TOOL_RUNTIMES)}, not {runtime!r}"
        )
    return runtime


def _tool_openshell(entry: Mapping[str, Any], where: str) -> OpenshellSettings:
    if "openshell" not in entry:
        return OpenshellSettings()
    where = f"{where}.openshell"
    settings = _as_mapping(entry["openshell"], where)
    unknown = sorted(set(settings) - set(_OPENSHELL_KEYS))
    if unknown:
        raise ConfigError(f"{where} has unknown keys: {', '.join(unknown)}")
    gateway = settings.get("gateway", DEFAULT_OPENSHELL_GATEWAY)
    if not isinstance(gateway, str) or not gateway.strip():
        raise ConfigError(f"{where}.gateway must be a non-empty string")
    try:
        gateway.encode("utf-8")
    except UnicodeEncodeError:
        raise ConfigError(
            f"{where}.gateway is not valid UTF-8 text: {ascii(gateway)}"
        ) from None
    timeout = settings.get("agent_timeout", DEFAULT_AGENT_TIMEOUT_S)
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or not 0 < timeout < float("inf")
    ):
        raise ConfigError(f"{where}.agent_timeout must be a positive number of seconds")
    return OpenshellSettings(gateway=gateway, agent_timeout_s=float(timeout))


def _tool_openshell_version(entry: Mapping[str, Any], where: str) -> str:
    if "openshell_version" not in entry:
        return ""
    version = entry["openshell_version"]
    if not isinstance(version, str) or not _OPENSHELL_VERSION.fullmatch(version):
        raise ConfigError(
            f"{where}.openshell_version must be an exact release string such as '0.1.2'"
        )
    if "image" not in entry:
        raise ConfigError(
            f"{where}.openshell_version needs {where}.image: OpenShell runs the "
            "target in that image"
        )
    return version


def _tool_image(
    entry: Mapping[str, Any], where: str, checkout: Path | None
) -> ToolImage | None:
    if "image" not in entry:
        return None
    where = f"{where}.image"
    image = _as_mapping(entry["image"], where)
    unknown = sorted(set(image) - set(_IMAGE_KEYS))
    if unknown:
        raise ConfigError(f"{where} has unknown keys: {', '.join(unknown)}")
    if checkout is None:
        raise ConfigError(
            f"{where} needs the tool's checkout: the image record sits beside it"
        )
    revision = image.get("revision")
    if not isinstance(revision, str) or not _FULL_SHA.fullmatch(revision):
        raise ConfigError(f"{where}.revision must be a full 40-character SHA")
    tag = image.get("tag")
    if not isinstance(tag, str) or not tag.strip():
        raise ConfigError(f"{where}.tag must be a non-empty string")
    dockerfile = image.get("dockerfile", DEFAULT_SANDBOX_DOCKERFILE)
    if (
        not isinstance(dockerfile, str)
        or not dockerfile.strip()
        or Path(dockerfile).is_absolute()
    ):
        raise ConfigError(
            f"{where}.dockerfile must be a non-empty path relative to the "
            "target repository"
        )
    return ToolImage(revision=revision, tag=tag, dockerfile=dockerfile)


def _tool_condition_vectors(entry: Mapping[str, Any], where: str) -> str:
    if "condition_vectors" not in entry:
        return ""
    directory = entry["condition_vectors"]
    if (
        not isinstance(directory, str)
        or not directory.strip()
        or Path(directory).is_absolute()
    ):
        raise ConfigError(
            f"{where}.condition_vectors must be a non-empty path relative to "
            "the checkout"
        )
    return directory


def _tool_adapter(entry: Mapping[str, Any], where: str) -> str:
    if "adapter" not in entry:
        return ""
    adapter = entry["adapter"]
    if not isinstance(adapter, str) or not adapter.strip():
        raise ConfigError(f"{where}.adapter must be a non-empty string")
    return adapter


def _tool_entry(entry: Mapping[str, Any], where: str) -> str:
    if "entry" not in entry:
        return ""
    module = entry["entry"]
    if not isinstance(module, str) or not module.strip():
        raise ConfigError(f"{where}.entry must be a non-empty module path")
    return module


def _tool_path(
    raw: Any, env_name: Any, base: Path, where: str, overrides: Mapping[str, str]
) -> Path | None:
    """Resolve a tool path from its environment override or configured value."""

    if isinstance(env_name, str) and overrides.get(env_name):
        raw = overrides[env_name]
    elif raw is None:
        return None
    if not isinstance(raw, str) or not raw:
        raise ConfigError(f"{where} must be a non-empty string")
    # Normalize without resolving symlinks: resolving a venv interpreter would
    # select the base interpreter and drop the environment's site-packages.
    return Path(os.path.normpath(base / Path(raw).expanduser()))


def _load_gold_guard_answers(raw: Any) -> tuple[str, ...]:
    """Validate configured gold-answer globs without broadening the corpus."""

    if raw is None:
        return ()
    entry = _as_mapping(raw, "gold_guard")
    answers = entry.get("answers", [])
    if not isinstance(answers, (list, tuple)) or any(
        not isinstance(item, str) or not item for item in answers
    ):
        raise ConfigError("gold_guard.answers must be a list of strings")
    return tuple(answers)


def iter_strings(value: Any) -> Iterator[str]:
    """Yield every string value in a JSON-like document."""

    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for child in value.values():
            yield from iter_strings(child)
    elif isinstance(value, (list, tuple)):
        for child in value:
            yield from iter_strings(child)


def _load_stages(raw: Any) -> tuple[Stage, ...]:
    if not isinstance(raw, list) or not raw:
        raise ConfigError("stages must be a non-empty list")
    stages: list[Stage] = []
    seen: set[str] = set()
    for index, value in enumerate(raw):
        stage = _load_stage(value, f"stages[{index}]", seen)
        stages.append(stage)
        seen.add(stage.id)
    return tuple(stages)


def _load_stage(value: Any, where: str, seen: set[str]) -> Stage:
    """Validate one stage entry against the stages declared before it."""

    entry = _as_mapping(value, where)
    stage_id = _stage_id(entry, where, seen)
    mode = _stage_mode(entry, where)
    argv = _stage_argv(entry, where, mode)
    reads = _stage_reads(entry, where, seen)
    _check_argv_placeholders(stage_id, argv, reads, where)
    settings = _stage_settings(entry, stage_id, where)
    foreach = _stage_foreach(entry, mode, reads, where)
    if foreach is not None:
        _check_argv_placeholders(
            stage_id, foreach.finalize, reads, f"{where}.foreach.finalize"
        )
    target_inputs = _stage_target_inputs(entry, where)
    _check_item_placeholders(argv, foreach, where)
    profile_flags = _stage_profile_flags(entry, settings, where)
    live_target_args = _stage_live_target_args(entry, argv, where)
    return Stage(
        id=stage_id,
        owner=str(entry.get("owner", "")),
        mode=mode,
        argv=tuple(argv),
        reads=reads,
        summary=str(entry.get("summary", "")),
        interpreter=entry.get("interpreter"),
        settings=settings,
        target_inputs=target_inputs,
        foreach=foreach,
        profile_flags=profile_flags,
        live_target_args=live_target_args,
    )


def _stage_live_target_args(
    entry: Mapping[str, Any], argv: Sequence[str], where: str
) -> tuple[str, ...]:
    """Validate the options a stage drops when its target has no runtime context.

    Each must be an option of the stage's command followed by its value.
    """

    raw = entry.get("live_target_args", [])
    if not _is_string_list(raw):
        raise ConfigError(f"{where}.live_target_args must be a list of strings")
    for option in raw:
        positions = [index for index, part in enumerate(argv) if part == option]
        if (
            not option.startswith("--")
            or not positions
            or any(index + 1 >= len(argv) for index in positions)
        ):
            raise ConfigError(
                f"{where}.live_target_args names {option!r}, which is not an "
                "option of argv followed by its value"
            )
    return tuple(dict.fromkeys(raw))


def _stage_id(entry: Mapping[str, Any], where: str, seen: set[str]) -> str:
    stage_id = entry.get("id")
    if not isinstance(stage_id, str) or not stage_id:
        raise ConfigError(f"{where}.id must be a non-empty string")
    if stage_id in seen:
        raise ConfigError(f"duplicate stage id: {stage_id}")
    return stage_id


def _stage_mode(entry: Mapping[str, Any], where: str) -> str:
    mode = entry.get("mode")
    if mode not in STAGE_MODES:
        known = ", ".join(sorted(STAGE_MODES))
        raise ConfigError(f"{where}.mode must be one of {known}, got {mode!r}")
    return mode


def _stage_argv(entry: Mapping[str, Any], where: str, mode: str) -> Any:
    argv = entry.get("argv") or []
    if not isinstance(argv, (list, tuple)) or any(
        not isinstance(item, str) for item in argv
    ):
        raise ConfigError(f"{where}.argv must be a list of strings")
    if mode == "subprocess" and not argv:
        raise ConfigError(f"{where}.argv is required for mode '{mode}'")
    return argv


def _stage_reads(
    entry: Mapping[str, Any], where: str, seen: set[str]
) -> tuple[str, ...]:
    raw_reads = entry.get("reads", [])
    if not isinstance(raw_reads, (list, tuple)) or any(
        not isinstance(item, str) or not item for item in raw_reads
    ):
        raise ConfigError(f"{where}.reads must be a list of stage ids")
    reads = tuple(raw_reads)
    if len(reads) != len(set(reads)):
        raise ConfigError(f"{where}.reads must not contain duplicates")
    unknown_reads = [read for read in reads if read not in seen]
    if unknown_reads:
        raise ConfigError(
            f"{where}.reads must name earlier stages; unknown or later: "
            + ", ".join(unknown_reads)
        )
    return reads


def _check_argv_placeholders(
    stage_id: str, argv: Any, reads: tuple[str, ...], where: str
) -> None:
    if not gold_policy.reads_gold(stage_id) and gold_policy.names_gold(argv):
        raise ConfigError(
            f"{where}.gold placeholder is only allowed on the score stage"
        )
    for part in argv:
        _check_input_target_placeholders(part, reads, f"{where}.")
        check_file_reference(str(part), where)


def _check_input_target_placeholders(
    template: str, reads: tuple[str, ...], prefix: str
) -> None:
    """Reject ``{input:...}`` outside reads and unknown ``{target:...}`` keys."""

    for match in _PLACEHOLDER.finditer(template):
        if match.group(1) == "input" and match.group(2) not in reads:
            raise ConfigError(f"{prefix}input placeholder must name a stage in reads")
        if match.group(1) == "target" and match.group(2) not in TARGET_INPUT_KEYS:
            raise ConfigError(f"{prefix}target placeholder must name a target input")


def _stage_settings(
    entry: Mapping[str, Any], stage_id: str, where: str
) -> dict[str, Any]:
    raw_settings = entry.get("settings", {})
    settings = _as_mapping(raw_settings, f"{where}.settings")
    if not gold_policy.reads_gold(stage_id) and gold_policy.settings_name_gold(
        settings, iter_strings(settings)
    ):
        raise ConfigError(
            f"{where}.settings may reference gold only on the score stage"
        )
    return settings


def _reject_nul_bytes(stages: Sequence[Stage]) -> None:
    """Reject a NUL byte, which no path or command argument can carry."""

    for index, stage in enumerate(stages):
        if any("\x00" in part for part in stage.argv):
            raise ConfigError(f"stages[{index}].argv must not contain a NUL byte")
        if any("\x00" in text for text in iter_strings(stage.settings)):
            raise ConfigError(f"stages[{index}].settings must not contain a NUL byte")


def _reject_gold_settings(
    stages: Sequence[Stage],
    repositories: Mapping[str, Repository],
    gold_dir: Path,
    bases: tuple[Path, ...],
) -> None:
    """Reject a non-score setting that names or resolves into gold.

    Relative settings resolve against the configuration directory, the
    repository base, and the stage owner's repository.
    """

    for index, stage in enumerate(stages):
        if stage.reads_gold:
            continue
        owner = repositories.get(stage.owner)
        stage_bases = bases if owner is None else (*bases, owner.path)
        if any(
            gold_policy.value_reaches_gold(text, gold_dir, stage_bases)
            for text in iter_strings(stage.settings)
        ):
            raise ConfigError(
                f"stages[{index}].settings may reference gold only on the score stage"
            )


def _stage_foreach(
    entry: Mapping[str, Any], mode: str, reads: tuple[str, ...], where: str
) -> Foreach | None:
    foreach = _load_foreach(entry.get("foreach"), where)
    if foreach is not None and mode != "subprocess":
        raise ConfigError(f"{where}.foreach requires subprocess mode")
    if foreach is not None:
        _check_input_target_placeholders(foreach.glob, reads, f"{where}.foreach.glob ")
        # Each matched item would be a live checkout file no run can pin.
        if any(
            match.group(1) in FILE_REFERENCE_KINDS
            for match in _PLACEHOLDER.finditer(foreach.glob)
        ):
            raise ConfigError(
                f"{where}.foreach.glob cannot name a checkout or use-case file "
                f"({foreach.glob!r}); a run cannot pin the files it matches"
            )
    return foreach


def _stage_target_inputs(entry: Mapping[str, Any], where: str) -> tuple[str, ...]:
    raw_target_inputs = entry.get("target_inputs", [])
    if not isinstance(raw_target_inputs, (list, tuple)) or any(
        not isinstance(item, str) or item not in TARGET_INPUT_KEYS
        for item in raw_target_inputs
    ):
        raise ConfigError(
            f"{where}.target_inputs must be a list of known target input keys"
        )
    return tuple(dict.fromkeys(raw_target_inputs))


def _stage_profile_flags(
    entry: Mapping[str, Any], settings: Mapping[str, Any], where: str
) -> tuple[str, ...]:
    """Validate the flags a ``--profile`` override renders for one stage."""

    raw = entry.get("profile_flags", [])
    if not isinstance(raw, (list, tuple)) or any(
        not isinstance(item, str) for item in raw
    ):
        raise ConfigError(f"{where}.profile_flags must be a list of strings")
    for flag in raw:
        _check_profile_flag(flag, settings, where)
    return tuple(raw)


def _check_profile_flag(flag: str, settings: Mapping[str, Any], where: str) -> None:
    for match in _PLACEHOLDER.finditer(flag):
        kind, key = match.group(1), match.group(2)
        if kind == "profile" and key is None:
            continue
        if kind == "setting" and key is not None:
            _check_pinned_setting(key, settings, where)
            continue
        raise ConfigError(
            f"{where}.profile_flags allows only {{profile}} and "
            f"{{setting:KEY}}, not {match.group(0)!r}"
        )


def _check_pinned_setting(key: str, settings: Mapping[str, Any], where: str) -> None:
    if not isinstance(settings.get(key), str) or not settings[key]:
        raise ConfigError(
            f"{where}.profile_flags names setting '{key}', which is "
            "not a non-empty string in settings"
        )


def _check_item_placeholders(argv: Any, foreach: Foreach | None, where: str) -> None:
    for part in argv:
        for match in _PLACEHOLDER.finditer(part):
            if match.group(1) in {"item", "item_stem"} and foreach is None:
                raise ConfigError(
                    f"{where}.{match.group(1)} placeholder requires foreach"
                )
    if foreach is not None:
        for match in _PLACEHOLDER.finditer(foreach.glob):
            if match.group(1) in {"item", "item_stem"}:
                raise ConfigError(f"{where}.foreach.glob cannot use item placeholders")


def _load_foreach(raw: Any, where: str) -> Foreach | None:
    """Validate one optional per-item stage declaration."""

    if raw is None:
        return None
    entry = _as_mapping(raw, f"{where}.foreach")
    glob = entry.get("glob")
    if not isinstance(glob, str) or not glob:
        raise ConfigError(f"{where}.foreach.glob must be a non-empty string")
    pair_suffix = entry.get("pair_suffix", "")
    if not isinstance(pair_suffix, str):
        raise ConfigError(f"{where}.foreach.pair_suffix must be a string")
    finalize = _load_finalize(entry, f"{where}.foreach.finalize")
    return Foreach(glob=glob, pair_suffix=pair_suffix, finalize=finalize)


def _load_finalize(entry: Mapping[str, Any], where: str) -> tuple[str, ...]:
    if "finalize" not in entry:
        return ()
    raw = entry["finalize"]
    if not _is_string_list(raw) or not raw:
        raise ConfigError(f"{where} must be a non-empty list of strings")
    if any("\x00" in part for part in raw):
        raise ConfigError(f"{where} must not contain a NUL byte")
    if any(_names_item(part) for part in raw):
        raise ConfigError(f"{where} cannot use item placeholders")
    return tuple(raw)


def _is_string_list(value: Any) -> bool:
    return isinstance(value, list) and all(isinstance(part, str) for part in value)


def _names_item(template: str) -> bool:
    return any(
        match.group(1) in {"item", "item_stem"}
        for match in _PLACEHOLDER.finditer(template)
    )


__all__ = [
    "CONFIG_FILENAME",
    "DEFAULT_SANDBOX_DOCKERFILE",
    "IMAGE_RECORD_NAME",
    "LOCAL_CONFIG_FILENAME",
    "ConfigError",
    "ContractEndpoint",
    "ContractFile",
    "DECLARED",
    "DECLARED_RUNTIME_CONTRACT",
    "DECLARED_TARGET",
    "FILE_REFERENCE_KINDS",
    "Foreach",
    "LIVE",
    "MIDOJO_INTERCEPTIONS",
    "MIDOJO_INTERCEPTION_IN_PROCESS",
    "MIDOJO_INTERCEPTION_KEY",
    "MIDOJO_INTERCEPTION_REMOTE",
    "ProjectsConfig",
    "Repository",
    "STAGE_MODES",
    "Stage",
    "TARGET_FILE_KEYS",
    "TARGET_INPUT_KEYS",
    "TARGET_KINDS",
    "Target",
    "TargetBundle",
    "TargetDiscoverySettings",
    "USE_CASE_INPUT_KEYS",
    "UseCase",
    "Tool",
    "ToolImage",
    "SharedContract",
    "check_file_reference",
    "declared_twin_of",
    "default_config_path",
    "file_reference",
    "load_config",
    "read_use_case_manifest",
]
