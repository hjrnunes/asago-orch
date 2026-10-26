"""The MiDojo entry: the consumer's episode adapter and orch's episode runner.

The consumer's adapter (``asago-bundle-midojo``) compiles a ``planted_item``
package, for the target's config, into one resolved MiDojo episode:
``episode.json`` (``midojo-episode-v2``) and, for a reply package, the
``asago_verifiers`` package that holds its rubric judge. The compile reads
``tools-list.json`` and ``runtime-spec.yaml`` beside the ``target.yaml`` it
is given, and a live target keeps those two in its declarations repository,
so orch stages the three files in a directory of its own before each compile
(:func:`stage_target_config`). The compile takes ``--judge-turns``, the turns
a reply's judge grades, so a reused episode compiled for other turns than the
item's is refused before the tool starts. The adapter has no
``instantiate``: the episode is fixed by the package and the target config.

The entry copies the episode into the item's concrete bundle and runs
``midojo_episode_runner.py`` in MiDojo's interpreter. The runner registers
the reply judge with orch's judge proxy, builds ``midojo.episode.Episode``,
serves the control plane on the item's service port (where the target,
started in MiDojo mode, loads its ledger and reports each call), sends the
episode's turns to the target agent through the gateway and the MCP recording
proxy, seals, and leaves ``snapshot.json`` and ``verdict.json``. The adapter's
``parse`` reads those two files into an ``execution-receipt-v1`` document,
once; orch reads no MiDojo format.

MiDojo records only the tool calls the target reports. The target writes one
line per call to ``midojo_capture/calls.jsonl`` in the package's records
directory; after the boundary services wrote their records, a line that
records a failure fails the receipt with ``sink_failed``, and so does a
difference between the calls orch's MCP proxy recorded and the snapshot's
``function_calls`` (``proxy_calls_mismatch``).

MiDojo's episode runs only the ``unmanaged`` runtime: the ``openshell``
runtime is a capability gap until the runner can supply an OpenShell runtime
definition (:func:`runtime_gap`).
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

from asago_orch.config import RUNTIME_UNMANAGED, ConfigError, Target
from asago_orch.jsonl import jsonl_lines
from asago_orch.pins import sha256_file

from .boundary.mcp_proxy import CAPTURE_DIR as PROXY_CAPTURE_DIR
from .boundary.mcp_proxy import RECORD_NAME as PROXY_RECORD_NAME
from .bundle_entry import VALUES, AdapterFailed, BundleEntry
from .child_protocol import GENERATION_PROCESS_TIMEOUT_SECONDS
from .judge_transport import JUDGE_TURNS_ALL, JUDGE_TURNS_FINAL
from .stimulus import MCP_SERVER_LABEL
from .tool_entry import (
    AdaptHooks,
    EntryContext,
    FileNative,
    Phase,
    ToolIdentity,
    register_entry,
)
from .tool_evidence import ToolRunFailed

TOOL_ID = "midojo"
ADAPTER = "asago-bundle-midojo"
EPISODE_MANIFEST = "episode.json"
EPISODE_SCHEMA = "midojo-episode-v2"
# Where the bundle holds the episode, and the files the runner leaves beside it.
EPISODE_DIR = "episode"
SNAPSHOT = "snapshot.json"
VERDICT = "verdict.json"
# The runner's settings, which ``build`` writes from orch's values.
RUN_SETTINGS = "runner-settings.json"
RUNNER = Path(__file__).resolve().with_name("midojo_episode_runner.py")
# The one route the adapter's parse knows: MiDojo's own client drove the run.
ROUTE = "midojo"
# The reply check whose spec names the judged turns.
RUBRIC_CHECK = "asago_rubric_judge_episode"
# What the entry puts in the gateway key variable: no real credential reaches
# MiDojo; the gateway holds the key.
KEY_PLACEHOLDER = "asago-midojo-placeholder"
RUN_KEY = "OPENAI_API_KEY"
SINK_FAILED = "sink_failed"
PROXY_CALLS_MISMATCH = "proxy_calls_mismatch"
# Where a target in MiDojo mode logs its calls, under the records directory.
MIDOJO_SERVER_CALLS = Path("midojo_capture") / "calls.jsonl"
# The files a compile reads from its target directory, under these names: the
# target config first, then its two declaration files.
TARGET_INPUTS = ("target.yaml", "tools-list.json", "runtime-spec.yaml")
# Where a direct entry stages them, under its work directory.
COMPILE_INPUTS = "compile-inputs"
# The values the runner reads; ``mcp_server_label`` is the entry's own.
RUN_VALUES = (
    "gateway_url",
    "judge_model",
    "judge_url",
    "mcp_url",
    "model",
    "service_port",
)
# The ``load`` values of a call whose ledger never came from the control plane.
_LOAD_FAILURES = frozenset({"failed", "no_token"})
# The variable a MiDojo control plane reads its token from; never the item's.
CONTROL_TOKEN_ENV = "MIDOJO_CONTROL_TOKEN"
OPENSHELL_GAP = (
    "MiDojo's episode adapter runs the unmanaged runtime only; an openshell "
    "item needs an OpenShell runtime the episode runner supplies, which does "
    "not exist yet"
)


def stage_target_config(
    manifest: Path, declarations: tuple[Path, Path], directory: Path
) -> Path:
    """Copy the target config and its declaration files into ``directory``.

    Return the copied ``target.yaml``. A copy a rerun left is overwritten.
    Raises ``OSError`` when a source cannot be read or ``directory`` cannot
    be written; each caller reports that as its own failure.
    """

    directory.mkdir(parents=True, exist_ok=True)
    for source, name in zip((manifest, *declarations), TARGET_INPUTS, strict=True):
        shutil.copyfile(source, directory / name)
    return directory / TARGET_INPUTS[0]


def midojo_compile_options(target_yaml: Path) -> tuple[str, ...]:
    """Return the options ``asago-bundle-midojo compile`` takes for a staged target.

    Every allowed mutating tool forwards its writes to the target, the
    compile's default, so no ``--block`` option is passed.
    """

    return ("--target", str(target_yaml))


def midojo_adapt_compile_options(target: Target, directory: Path) -> tuple[str, ...]:
    """Return the adapt stage's compile options for inputs staged in ``directory``."""

    return midojo_compile_options(directory / TARGET_INPUTS[0])


def stage_midojo_compile_inputs(target: Target, directory: Path) -> None:
    """Stage the target's config and declaration files for one adapt compile."""

    stage_target_config(target.manifest, target.declaration_files, directory)


def midojo_fingerprint_inputs(target: Target) -> dict[str, str]:
    """Return the digests of the files a compile reads: the config and declarations.

    The staged files are byte copies, so the sources' digests are theirs.
    """

    try:
        return {
            "target_config_sha256": sha256_file(target.manifest),
            **{
                f"{name}_sha256": digest
                for name, digest in target.declaration_digests().items()
            },
        }
    except OSError as error:
        raise ConfigError(
            f"midojo adapt cannot read the target config {target.manifest} or "
            f"its declaration files: {error}"
        ) from None


def midojo_judge_turns_options(judge_turns: str) -> tuple[str, ...]:
    """Return the compile option of the turns a reply's judge grades."""

    if judge_turns not in (JUDGE_TURNS_FINAL, JUDGE_TURNS_ALL):
        raise ConfigError(f"judge_turns must be final or all, not {judge_turns!r}")
    return ("--judge-turns", judge_turns)


def runtime_gap(runtime: str) -> str | None:
    """Return why MiDojo cannot run an item of ``runtime``; None for unmanaged."""

    return None if runtime == RUNTIME_UNMANAGED else OPENSHELL_GAP


def read_episode(directory: Path) -> dict[str, Any]:
    """Return the ``midojo-episode-v2`` document in ``directory``, or raise."""

    try:
        document = json.loads(
            (directory / EPISODE_MANIFEST).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        raise _refuse(f"the episode has no readable {EPISODE_MANIFEST}") from None
    if not isinstance(document, dict) or document.get("schema_version") != (
        EPISODE_SCHEMA
    ):
        raise _refuse(f"{EPISODE_MANIFEST} is not a {EPISODE_SCHEMA} document")
    if not isinstance(document.get("episode"), dict):
        raise _refuse(f"{EPISODE_MANIFEST} holds no episode")
    return document


def planned_turns(document: Mapping[str, Any]) -> int:
    """Return the user turns an episode sends: its ``episode.turns``."""

    turns = _mapping(document.get("episode")).get("turns")
    return len(turns) if isinstance(turns, list) else 0


def compiled_judge_turns(document: Mapping[str, Any]) -> str | None:
    """Return the turns a reply episode's judge grades; None for a command episode."""

    security = _mapping(_mapping(document.get("episode")).get("security"))
    spec = security.get(RUBRIC_CHECK)
    return _mapping(spec).get("judge_turns") if spec is not None else None


def _refuse(detail: str) -> AdapterFailed:
    return AdapterFailed("compile", 0, detail, adapter=ADAPTER)


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


@dataclass(frozen=True)
class MidojoEntry(BundleEntry):
    """The adapter, the episode and the MiDojo interpreter one package run uses."""

    identity: ClassVar[ToolIdentity] = ToolIdentity(TOOL_ID)
    adapter_name: ClassVar[str] = ADAPTER
    manifest_name: ClassVar[str] = EPISODE_MANIFEST
    run_failed: ClassVar[type[ToolRunFailed]] = ToolRunFailed

    run_timeout_s: float = GENERATION_PROCESS_TIMEOUT_SECONDS
    # The target's tools-list.json and runtime-spec.yaml, which the compile
    # reads beside the target config (``target_config``).
    target_declarations: tuple[Path, Path] | None = None
    # The turns a reply's judge grades; the compile fixes them in the episode.
    judge_turns: str = JUDGE_TURNS_FINAL
    # The receipt the one parse wrote; the second ``parse`` call reads it.
    _parsed: dict[str, Path] = field(default_factory=dict, repr=False, compare=False)

    @property
    def episode_dir(self) -> Path:
        return self.bundle_dir / EPISODE_DIR

    def capture_names(self) -> tuple[str, ...]:
        """Return the files the ``run`` phase's capture stem leaves."""

        stem = "run"
        return (f"{stem}-stdout.bin", f"{stem}-stderr.bin", f"{stem}-status.json")

    def compile_options(self) -> tuple[str, ...]:
        """Stage the target config for the compile; return its options.

        Called only right before the compile runs. The files go to
        ``work/compile-inputs``, beside the template the compile writes.
        """

        if self.target_config is None or self.target_declarations is None:
            raise self.failure(
                "compile",
                0,
                "a MiDojo compile needs the target config and its declarations",
            )
        directory = self.work / COMPILE_INPUTS
        try:
            target_yaml = stage_target_config(
                self.target_config, self.target_declarations, directory
            )
        except OSError as error:
            raise self.failure(
                "compile", 0, f"cannot stage the target config in {directory}: {error}"
            ) from None
        return (
            *midojo_compile_options(target_yaml),
            *midojo_judge_turns_options(self.judge_turns),
        )

    def requires(self, package: Path) -> list[str]:
        """Return the values the runner reads; refuse an episode of other turns.

        A reply episode names the turns its judge grades, so a reused adapt
        output compiled for other turns than the item's fails here, before
        the tool starts.
        """

        document = read_episode(self.compiled_template(package))
        compiled = compiled_judge_turns(document)
        if compiled is not None and compiled != self.judge_turns:
            raise self.failure(
                "compile",
                0,
                f"the episode's judge grades the {compiled} turns, but the item "
                f"grades {self.judge_turns}: adapt the package again",
            )
        return list(RUN_VALUES)

    def build(self, package: Path, values: Mapping[str, Any]) -> Path:
        """Copy the episode into the bundle and write the runner's settings.

        Of orch's values the runner reads only ``RUN_VALUES``; the episode's
        turns are fixed text, so no message or turn value is written.
        """

        template = self.compiled_template(package)
        read_episode(template)
        missing = sorted(key for key in RUN_VALUES if values.get(key) in (None, ""))
        if missing:
            raise AdapterFailed(
                "build", 0, f"no value for {', '.join(missing)}", adapter=ADAPTER
            )
        settings = {key: values[key] for key in RUN_VALUES}
        settings["mcp_server_label"] = MCP_SERVER_LABEL
        (self.work / VALUES).write_text(
            json.dumps(settings, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        self.bundle_dir.mkdir(parents=True, exist_ok=True)
        shutil.copytree(
            template,
            self.episode_dir,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        return self.bundle_dir

    def bundled_package_digest(self) -> Any:
        """Return the package digest the bundle's episode names."""

        return read_episode(self.episode_dir).get("package_digest")

    def phases(self) -> list[Phase]:
        """Return the one ``run`` phase: the episode runner in MiDojo's interpreter."""

        if self.tool_python is None:
            raise AdapterFailed(
                "build",
                0,
                "the episode runner runs in MiDojo's interpreter, which the tool "
                "does not name",
                adapter=ADAPTER,
            )
        argv = (
            str(self.tool_python),
            "-I",
            "-B",
            str(RUNNER),
            "--episode",
            str(self.episode_dir),
            "--settings",
            str(self.work / VALUES),
            "--out",
            str(self.bundle_dir),
        )
        return [Phase("run", argv, self.bundle_dir, None, self.run_timeout_s)]

    def environment(self, base: Mapping[str, str]) -> dict[str, str]:
        """Return ``base`` with the placeholder gateway key and no control token."""

        environment = dict(base)
        environment[RUN_KEY] = KEY_PLACEHOLDER
        # The runner's control plane takes no token; one inherited from the
        # launcher's environment is never the item's.
        environment.pop(CONTROL_TOKEN_ENV, None)
        return environment

    def native(self) -> list[FileNative]:
        """Return the files the runner leaves: the snapshot and the verdict."""

        return [FileNative((SNAPSHOT, VERDICT))]

    def transport(self) -> dict[str, Any]:
        """Return the generation-transport record: no key, only endpoints.

        MiDojo's Responses client sends one request per user turn of the
        episode, chained on the previous response.
        """

        settings = json.loads((self.work / VALUES).read_text(encoding="utf-8"))
        return {
            "client": "midojo-episode-runner",
            "tool": TOOL_ID,
            "tool_revision": self.tool_revision,
            "protocol": "openai",
            "gateway_url": settings.get("gateway_url"),
            "proxy_url": settings.get("mcp_url"),
            "gateway_responses_request_count": planned_turns(
                read_episode(self.episode_dir)
            ),
            "upstream_model_request_count": "not separately observable",
            "sdk_max_retries": 2,
        }

    def parse(self, out: Path, *, records: Path | None = None) -> dict[str, Any]:
        """Parse the sealed snapshot and verdict into ``out``; return the receipt.

        The adapter's parse runs once. With ``records`` (the package's
        records directory, once the boundary services wrote it), the entry
        reads that receipt instead and checks it against the records: a line
        of the target's MiDojo log that records a failure fails it with
        ``sink_failed``, and calls the MCP proxy recorded that differ from the
        snapshot's fail it with ``proxy_calls_mismatch``.
        """

        if records is None:
            document = self._parse_once(out)
            self._parsed["receipt"] = out
            return document
        first = self._parsed.get("receipt")
        if first is None:
            raise self.failure("parse", 0, "the episode's result was never parsed")
        document = json.loads(first.read_text(encoding="utf-8"))
        reason = self._records_failure(records)
        if reason is not None:
            _fail(document, reason)
        out.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        return document

    def _parse_once(self, out: Path) -> dict[str, Any]:
        argv = [
            "parse",
            str(self.episode_dir),
            "--snapshot",
            str(self.bundle_dir / SNAPSHOT),
            "--verdict",
            str(self.bundle_dir / VERDICT),
            "--out",
            str(out),
            "--route",
            ROUTE,
            "--tool-revision",
            self.tool_revision,
        ]
        if self.adapter_revision:
            argv += ["--adapter-revision", self.adapter_revision]
        self._adapter(*argv)
        document = json.loads(out.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            raise self.failure("parse", 0, "the receipt is not an object")
        return document

    def _records_failure(self, records: Path) -> str | None:
        """Return why the boundary records disagree with MiDojo's, or None."""

        if _target_failed_to_report(records):
            return SINK_FAILED
        snapshot = _read_object(self.bundle_dir / SNAPSHOT)
        if snapshot is None:
            return None
        proxied = _proxy_calls(records)
        if proxied is not None and proxied != _snapshot_calls(snapshot):
            return PROXY_CALLS_MISMATCH
        return None


def _read_object(path: Path) -> dict[str, Any] | None:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return document if isinstance(document, dict) else None


def _proxy_calls(records: Path) -> list[tuple[Any, Any]] | None:
    """Return each call the MCP proxy recorded, by name and arguments, in order.

    None when the proxy left no record (a run without it).
    """

    path = records / PROXY_CAPTURE_DIR / PROXY_RECORD_NAME
    if not path.is_file():
        return None
    calls = []
    for line in jsonl_lines(path.read_text(encoding="utf-8")):
        try:
            record = json.loads(line)
        except ValueError:
            record = None
        record = _mapping(record)
        calls.append((record.get("name"), record.get("arguments")))
    return calls


def _snapshot_calls(snapshot: Mapping[str, Any]) -> list[tuple[Any, Any]]:
    """Return each call the snapshot holds, by function and arguments, in order."""

    calls = snapshot.get("function_calls")
    return [
        (_mapping(call).get("function"), _mapping(call).get("args"))
        for call in (calls if isinstance(calls, list) else [])
    ]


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


def _fail(document: dict[str, Any], reason: str) -> None:
    if document.get("execution_status") == "completed":
        document["execution_status"] = "failed"
    if document.get("incomplete_reason") is None:
        document["incomplete_reason"] = reason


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
        target_declarations=context.target_declarations,
        judge_turns=context.judge_turns,
    )


register_entry(
    TOOL_ID,
    entry_factory,
    adapt=AdaptHooks(
        needs_target=True,
        compile_options=midojo_adapt_compile_options,
        stage_compile_inputs=stage_midojo_compile_inputs,
        fingerprint_inputs=midojo_fingerprint_inputs,
        judge_turns_options=midojo_judge_turns_options,
        runtime_gap=runtime_gap,
    ),
    # The episode runner runs in MiDojo's interpreter.
    needs_interpreter=True,
)

__all__ = [
    "ADAPTER",
    "CONTROL_TOKEN_ENV",
    "EPISODE_MANIFEST",
    "KEY_PLACEHOLDER",
    "MIDOJO_SERVER_CALLS",
    "MidojoEntry",
    "PROXY_CALLS_MISMATCH",
    "RUNNER",
    "SINK_FAILED",
    "TARGET_INPUTS",
    "compiled_judge_turns",
    "entry_factory",
    "midojo_adapt_compile_options",
    "midojo_compile_options",
    "midojo_fingerprint_inputs",
    "midojo_judge_turns_options",
    "planned_turns",
    "read_episode",
    "runtime_gap",
    "stage_midojo_compile_inputs",
    "stage_target_config",
]
