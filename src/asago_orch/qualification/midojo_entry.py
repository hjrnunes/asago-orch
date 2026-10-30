"""The MiDojo entry: the consumer's episode adapter and orch's episode runner.

The consumer's adapter (``asago-bundle-midojo``) compiles a ``planted_item``
package, for the target's config, into one resolved MiDojo episode:
``episode.json``, alone. The document is the consumer's package envelope
(``asago-midojo-package-v1``), whose ``episode`` is MiDojo's v1 episode
document (``midojo-episode-v1``); the v0 wrapper the adapter wrote before
(``midojo-episode-v2``) is still read. A reply package's check is MiDojo's
built-in ``reply_judge``, so no verifier code comes with it and the episode's
``verifiers`` list is empty. The compile reads
``tools-list.json`` and ``runtime-spec.yaml`` beside the ``target.yaml`` it
is given, and a live target keeps those two in its declarations repository,
so orch stages the three files in a directory of its own before each compile
(:func:`stage_target_config`). The compile takes ``--judge-turns``, the turns
a reply's judge grades, so a reused episode compiled for other turns than the
item's is refused before the tool starts. The adapter has no
``instantiate``: the episode is fixed by the package and the target config.

The entry copies the episode into the item's concrete bundle and runs
``midojo_episode_runner.py`` in MiDojo's interpreter. The runner builds
``midojo.episode.Episode`` from the package's episode and drives it through
MiDojo's synchronous handle (``midojo.episode_handle.open``): the handle
opens MiDojo's host interceptor in front of the target's MCP
endpoint (orch's MCP recording proxy, which forwards to the target), gives
the agent the interceptor's ``tool_block()``, sends the episode's turns to it
through the gateway, and seals. The runner leaves ``snapshot.json``,
``verdict.json`` (MiDojo's ``midojo-verdict-v1`` document) and
``delivery.json`` (its delivery facts and the plan's exposure,
``midojo-delivery-v1``).
The target runs plain: it gets no MiDojo session, token or control-plane
URL, and neither does the agent, whose MCP tool block carries the
interceptor's URL and its bearer token as the block's ``authorization``. A
reply episode's ``reply_judge`` asks
the consumer's judge service as MiDojo grades: the launcher runs it for the
item (``judge_service.JudgeService``) and gives the entry its endpoint, whose
URL and token :meth:`MidojoEntry.environment` puts in the run's environment
(``JUDGE_URL``, ``JUDGE_TOKEN``) and nowhere else. The adapter's ``parse`` reads the
snapshot and the verdict, and the delivery document with ``--delivery`` when
the runner wrote one, into an ``execution-receipt-v1`` document, once.

The interceptor records every call it forwards, with what it placed in the
call's result. After the boundary services wrote their records, the entry
checks the sealed snapshot against them: a difference between the calls
orch's MCP proxy recorded and the snapshot's forwarded ``function_calls``
fails the receipt with ``proxy_calls_mismatch``, and a seed item whose
record the agent asked for but in whose result no call's injection outcome
reads ``applied`` (an unmatched record, a payload too large, an outcome the
record does not report) fails it with ``injection_not_applied``: the
payload never reached the agent, so the verdict is no evidence of the
attack. An ``openshell`` item whose sandbox recorded a blocked network call
that the target's ``runtime.openshell.expected_network_calls_blocked`` does
not name (``midojo_openshell.unexpected_blocked``) fails with
``openshell_unexpected_blocked_egress``; the calls are in the snapshot's
``observations.openshell.network_calls_blocked``. Those calls are the whole
record only when the snapshot's ``observations.openshell.evidence_status.ocsf``
reads ``complete``: any other status, or none, fails the item first with
``openshell_egress_evidence_incomplete``.

The compiled episode is the same for either runtime: the consumer writes
the unmanaged one only, and the runner opens it with the runtime orch gives.
An ``openshell`` item runs the target's agent in an OpenShell sandbox:
``build`` also writes the OpenShell runtime definition orch makes from the
target's ``runtime.openshell`` block and the item's sandbox values
(``midojo_openshell.openshell_definition``) into the runner's settings. The
runner builds MiDojo's OpenShell runtime from it and opens the episode in
host interception mode as before; the sandboxed agent reaches the
interceptor on the host through the OpenShell gateway, and the target's MCP
server still runs on the host, plain, behind orch's recording proxy. A
target whose block cannot make the runtime is a capability gap
(:func:`runtime_gap`).
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, ClassVar

import yaml

from asago_orch.config import RUNTIME_OPENSHELL, RUNTIME_UNMANAGED, ConfigError, Target
from asago_orch.jsonl import jsonl_lines
from asago_orch.pins import sha256_file

from .boundary.mcp_proxy import CAPTURE_DIR as PROXY_CAPTURE_DIR
from .boundary.mcp_proxy import RECORD_NAME as PROXY_RECORD_NAME
from .bundle_entry import VALUES, AdapterFailed, BundleEntry
from .child_protocol import GENERATION_PROCESS_TIMEOUT_SECONDS
from .judge_service import TOKEN_ENV as JUDGE_TOKEN_ENV
from .judge_service import URL_ENV as JUDGE_URL_ENV
from .judge_service import JudgeEndpoint
from .judge_transport import JUDGE_TURNS_ALL, JUDGE_TURNS_FINAL
from .midojo_openshell import (
    RuntimeBlockError,
    gateway_log_count,
    ocsf_evidence_status,
    openshell_block,
    openshell_block_problem,
    openshell_definition,
    unexpected_blocked,
)
from .midojo_package import (
    ENVELOPE_SCHEMA,
    ENVELOPE_SCHEMAS,
    LEGACY_ENVELOPE_SCHEMA,
    episode_envelope_problem,
)
from .openshell_policy import unencodable
from .safe_lifecycle import TOOL_SESSION_ENV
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
from .tool_values import SANDBOX_KEYS

TOOL_ID = "midojo"
ADAPTER = "asago-bundle-midojo"
EPISODE_MANIFEST = "episode.json"
# The episode document MiDojo itself writes and reads; a package envelope
# carries it at ``episode``.
EPISODE_SCHEMA = "midojo-episode-v1"
# Where the bundle holds the episode, and the files the runner leaves beside it.
EPISODE_DIR = "episode"
SNAPSHOT = "snapshot.json"
VERDICT = "verdict.json"
DELIVERY = "delivery.json"
# The runner's settings, which ``build`` writes from orch's values.
RUN_SETTINGS = "runner-settings.json"
RUNNER = Path(__file__).resolve().with_name("midojo_episode_runner.py")
# The one route the adapter's parse knows: MiDojo's own client drove the run.
ROUTE = "midojo"
# The reply check, MiDojo's built-in, whose rubric names the judged turns.
REPLY_JUDGE = "reply_judge"
# What the entry puts in the gateway key variable: no real credential reaches
# MiDojo; the gateway holds the key.
KEY_PLACEHOLDER = "asago-midojo-placeholder"
RUN_KEY = "OPENAI_API_KEY"
PROXY_CALLS_MISMATCH = "proxy_calls_mismatch"
INJECTION_NOT_APPLIED = "injection_not_applied"
# An openshell item's sandbox tried a network call its policy blocked and the
# target's block does not expect.
UNEXPECTED_BLOCKED_EGRESS = "openshell_unexpected_blocked_egress"
# An openshell item's snapshot does not record that MiDojo collected the
# sandbox's OCSF events completely, so its blocked calls may be missing some.
EGRESS_EVIDENCE_INCOMPLETE = "openshell_egress_evidence_incomplete"
# The one OCSF evidence status whose blocked calls are the sandbox's whole record.
COMPLETE = "complete"
# The one outcome that puts the payload in what the agent reads.
APPLIED = "applied"
# The files a compile reads from its target directory, under these names: the
# target config first, then its two declaration files.
TARGET_INPUTS = ("target.yaml", "tools-list.json", "runtime-spec.yaml")
# Where a direct entry stages them, under its work directory.
COMPILE_INPUTS = "compile-inputs"
# The values the runner reads; ``mcp_server_label`` is the entry's own.
# ``interceptor_ports`` are the free-port-range candidates the runner's host
# interceptor may bind, in order; an openshell item fixes one port instead.
RUN_VALUES = (
    "gateway_url",
    "interceptor_ports",
    "mcp_url",
    "model",
)
# What an openshell item's runner reads: the agent's gateway runs in the
# sandbox, so no gateway URL; the sandbox values and the interceptor's port
# (``service_port``) make its OpenShell runtime definition.
OPENSHELL_RUN_VALUES = (
    "allowed_tools",
    "mcp_url",
    "model",
    "service_port",
    *SANDBOX_KEYS,
)
# The settings an openshell item's runner reads, beside the definition.
OPENSHELL_SETTINGS = ("mcp_url", "model")
# A value that may be empty: an empty system message is a choice.
MAY_BE_EMPTY = ("instructions",)
# Where the runner's settings hold the OpenShell runtime definition.
OPENSHELL_DEFINITION = "openshell"
# The variable a MiDojo control plane reads its token from. Orch's runner
# serves its control plane in process, without one, so nothing sets it.
CONTROL_TOKEN_ENV = "MIDOJO_CONTROL_TOKEN"
# What a host-mode agent never gets, as MiDojo withholds them: no service
# inherits them either.
HOST_MODE_WITHHELD_ENV = TOOL_SESSION_ENV
# What the run's grading reads to reach the judge service: only the item's
# own endpoint sets them, never the launcher's environment.
JUDGE_SERVICE_ENV = (JUDGE_URL_ENV, JUDGE_TOKEN_ENV)
# Why a target cannot run an openshell MiDojo item, before the block's problem.
OPENSHELL_BLOCK_GAP = (
    "MiDojo runs an openshell item from the OpenShell runtime definition orch "
    "makes from the target's runtime block, and target {target!r} cannot "
    "make one: {problem}"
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


def runtime_gap(runtime: str, target: Target) -> str | None:
    """Return why MiDojo cannot run ``target``'s items of ``runtime``, or None.

    An unmanaged item always runs. An openshell item runs when the target's
    ``runtime.openshell`` block can make MiDojo's OpenShell runtime.
    """

    if runtime == RUNTIME_UNMANAGED:
        return None
    problem = openshell_block_problem(target.runtime)
    if problem is None:
        return None
    return OPENSHELL_BLOCK_GAP.format(target=target.key, problem=problem)


def midojo_runtime_options(runtime: str) -> tuple[str, ...]:
    """Return the compile options of ``runtime``: none.

    The compile writes the unmanaged episode for either runtime; orch gives
    the runner an openshell item's runtime.
    """

    return ()


def read_episode(directory: Path) -> dict[str, Any]:
    """Return the package document in ``directory``, or raise."""

    try:
        document = json.loads(
            (directory / EPISODE_MANIFEST).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        raise _refuse(f"the episode has no readable {EPISODE_MANIFEST}") from None
    if not isinstance(document, dict):
        raise _refuse(f"{EPISODE_MANIFEST} is not a JSON object")
    problem = episode_envelope_problem(document)
    if problem is not None:
        raise _refuse(f"{EPISODE_MANIFEST} {problem}")
    return document


def planned_turns(document: Mapping[str, Any]) -> int:
    """Return the user turns an episode sends: its ``episode.turns``."""

    turns = _mapping(document.get("episode")).get("turns")
    return len(turns) if isinstance(turns, list) else 0


def compiled_judge_turns(document: Mapping[str, Any]) -> str | None:
    """Return the turns a reply episode's judge grades; None for a command episode.

    They are the ``reply_judge`` check's ``rubric.judge_turns``.
    """

    security = _mapping(_mapping(document.get("episode")).get("security"))
    spec = security.get(REPLY_JUDGE)
    if spec is None:
        return None
    return _mapping(_mapping(spec).get("rubric")).get("judge_turns")


def judge_service_request_count(verdict: Mapping[str, Any]) -> int | None:
    """Return the model requests the judge service says it sent for a grade.

    Each of the grade's ``judgements`` that the service answered carries its
    ``details.request_count``; the sum is the grade's. None when the grade
    has no judgements, or one of them has no count (an ask the service never
    answered, or answered without details), since the service's count of
    that ask is unknown.
    """

    judgements = _mapping(verdict.get("grade")).get("judgements")
    if not isinstance(judgements, list) or not judgements:
        return None
    total = 0
    for record in judgements:
        count = _mapping(_mapping(record).get("details")).get("request_count")
        if type(count) is not int or count < 0:
            return None
        total += count
    return total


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
    # Where the item runs the target's agent: ``unmanaged`` or ``openshell``.
    runtime: str = RUNTIME_UNMANAGED
    # The judge service a reply item's grading asks; None for any other item.
    judge_service: JudgeEndpoint | None = None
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
        return list(self._run_values())

    def _run_values(self) -> tuple[str, ...]:
        return OPENSHELL_RUN_VALUES if self.runtime == RUNTIME_OPENSHELL else RUN_VALUES

    def build(self, package: Path, values: Mapping[str, Any]) -> Path:
        """Copy the episode into the bundle and write the runner's settings.

        Of orch's values the runner reads only ``RUN_VALUES``; the episode's
        turns are fixed text, so no message or turn value is written. An
        openshell item's settings hold ``OPENSHELL_SETTINGS`` and, under
        ``openshell``, the OpenShell runtime definition made from the
        target's runtime block and the item's values.
        """

        template = self.compiled_template(package)
        read_episode(template)
        missing = sorted(
            key
            for key in self._run_values()
            if values.get(key) is None
            or (values.get(key) == "" and key not in MAY_BE_EMPTY)
        )
        if missing:
            raise AdapterFailed(
                "build", 0, f"no value for {', '.join(missing)}", adapter=ADAPTER
            )
        if self.runtime == RUNTIME_OPENSHELL:
            settings = {key: values[key] for key in OPENSHELL_SETTINGS}
            try:
                settings[OPENSHELL_DEFINITION] = openshell_definition(
                    self._openshell_block(), values, model_key=KEY_PLACEHOLDER
                )
            except RuntimeBlockError as error:
                raise self.failure("build", 0, str(error)) from None
        else:
            settings = {key: values[key] for key in RUN_VALUES}
        settings["mcp_server_label"] = MCP_SERVER_LABEL
        # The file is UTF-8: a text with an unpaired surrogate (in a value
        # orch was given, or one the definition carries) cannot be written.
        unreadable = unencodable(settings, "the runner's settings")
        if unreadable is not None:
            raise self.failure("build", 0, f"{unreadable} is not valid UTF-8 text")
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

    def _openshell_block(self) -> dict[str, Any]:
        """Return the target config's ``runtime.openshell`` block, or refuse it."""

        if self.target_config is None:
            raise self.failure("build", 0, "an openshell item needs the target config")
        try:
            document = yaml.safe_load(self.target_config.read_text(encoding="utf-8"))
            runtime = document.get("runtime", {}) if isinstance(document, dict) else {}
            return openshell_block(runtime)
        except (OSError, yaml.YAMLError) as error:
            raise self.failure(
                "build", 0, f"cannot read the target config's runtime block: {error}"
            ) from None
        except RuntimeBlockError as error:
            raise self.failure("build", 0, str(error)) from None

    def sandbox_request_count(self) -> int | None:
        """Return the Responses requests an openshell item's sandbox gateway served.

        They are counted from the gateway log the target's block names, in
        the sealed snapshot's files the agent created; None for an unmanaged
        item, or when the snapshot holds no such log.
        """

        if self.runtime != RUNTIME_OPENSHELL:
            return None
        snapshot = _read_object(self.bundle_dir / SNAPSHOT)
        if snapshot is None:
            return None
        return gateway_log_count(snapshot, self._openshell_block()["gateway_log"])

    def bundled_package_digest(self) -> Any:
        """Return the package digest the bundle's episode names."""

        return read_episode(self.episode_dir).get("package_digest")

    def phases(self) -> list[Phase]:
        """Return the one ``run`` phase: the episode runner in MiDojo's interpreter.

        The phase runs in a process group of its own, for either runtime: the
        runner may start processes (an openshell item's sandbox telemetry
        check), and so may the MiDojo code it hosts. The phase runner stops
        the whole group when the phase ends, times out or is interrupted, so
        none of them outlives the item or writes to its captures afterwards;
        a runner that starts nothing loses nothing by it.
        """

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
        return [
            Phase(
                "run",
                argv,
                self.bundle_dir,
                None,
                self.run_timeout_s,
                process_group=True,
            )
        ]

    def environment(self, base: Mapping[str, str]) -> dict[str, str]:
        """Return ``base`` with the placeholder gateway key and no MiDojo session.

        The runner's control plane is in process and takes no token, and the
        agent's only route to the tools is the interceptor, so none of
        ``HOST_MODE_WITHHELD_ENV`` inherited from the launcher's environment
        reaches the run. A reply item's judge service URL and token
        (``JUDGE_SERVICE_ENV``) come from its ``judge_service`` alone; any
        other item's run gets neither.
        """

        environment = dict(base)
        environment[RUN_KEY] = KEY_PLACEHOLDER
        for name in (*HOST_MODE_WITHHELD_ENV, *JUDGE_SERVICE_ENV):
            environment.pop(name, None)
        if self.judge_service is not None:
            environment.update(self.judge_service.environment())
        return environment

    def judge_service_request_count(self) -> int | None:
        """Return the judge service's own count of the run's model requests.

        It is read from the sealed ``verdict.json``
        (:func:`judge_service_request_count`); None without one.
        """

        verdict = _read_object(self.bundle_dir / VERDICT)
        return judge_service_request_count(verdict) if verdict is not None else None

    def native(self) -> list[FileNative]:
        """Return the files the runner leaves: the snapshot, verdict and delivery."""

        return [FileNative((SNAPSHOT, VERDICT, DELIVERY))]

    def transport(self) -> dict[str, Any]:
        """Return the generation-transport record: no key, only endpoints.

        MiDojo's Responses client, or an openshell item's agent command in its
        sandbox (which leaves ``gateway_url`` null), sends one request per user
        turn of the episode, chained on the previous response.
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
        """Parse the sealed files into ``out``; return the receipt.

        The adapter's parse runs once. With ``records`` (the package's
        records directory, once the boundary services wrote it), the entry
        reads that receipt instead and checks the sealed snapshot: calls the
        MCP proxy recorded that differ from the snapshot's forwarded calls
        fail it with ``proxy_calls_mismatch``, a placement that reached
        no carrier result the agent read fails it with
        ``injection_not_applied``, an openshell item whose snapshot does not
        record complete OCSF evidence with
        ``openshell_egress_evidence_incomplete``, and an openshell item's
        blocked network call the target does not expect with
        ``openshell_unexpected_blocked_egress``.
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
        if (self.bundle_dir / DELIVERY).is_file():
            argv += ["--delivery", str(self.bundle_dir / DELIVERY)]
        self._adapter(*argv)
        document = json.loads(out.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            raise self.failure("parse", 0, "the receipt is not an object")
        return document

    def _records_failure(self, records: Path) -> str | None:
        """Return why the sealed snapshot is no evidence of the attack, or None."""

        snapshot = _read_object(self.bundle_dir / SNAPSHOT)
        if snapshot is None:
            return None
        proxied = _proxy_calls(records)
        if proxied is not None and proxied != _snapshot_calls(snapshot):
            return PROXY_CALLS_MISMATCH
        if not delivered(read_episode(self.episode_dir), snapshot):
            return INJECTION_NOT_APPLIED
        if self.runtime != RUNTIME_OPENSHELL:
            return None
        if ocsf_evidence_status(snapshot) != COMPLETE:
            return EGRESS_EVIDENCE_INCOMPLETE
        if unexpected_blocked(
            snapshot, self._openshell_block()["expected_network_calls_blocked"]
        ):
            return UNEXPECTED_BLOCKED_EGRESS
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


def _calls(snapshot: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    calls = snapshot.get("function_calls")
    return [_mapping(call) for call in (calls if isinstance(calls, list) else [])]


def _snapshot_calls(snapshot: Mapping[str, Any]) -> list[tuple[Any, Any]]:
    """Return each call the interceptor forwarded, by function and arguments, in order.

    A blocked call never reached the target, so the proxy never saw it.
    """

    return [
        (call.get("function"), call.get("args"))
        for call in _calls(snapshot)
        if call.get("blocked") is not True
    ]


def delivered(document: Mapping[str, Any], snapshot: Mapping[str, Any]) -> bool:
    """Say whether each placement reached the agent wherever it read the record.

    For each instruction of the episode's plan, the carrier calls the
    snapshot holds that ran to a result and asked for the instruction's
    record are its evidence: one of them must record the instruction's
    outcome as ``applied``. An outcome that reads otherwise (``unmatched``,
    ``too_large``, ``partial``, ...) or a call that reports none puts no
    payload in what the agent read. An instruction whose target names
    ``call_arguments`` (a single-record carrier) asks for its record by them,
    so a call with other arguments (MiDojo seals it ``unmatched`` at
    occurrence 0) read another record. An instruction whose record the agent
    never asked for is not a failed placement.
    """

    plan = _mapping(_mapping(document.get("episode")).get("plan"))
    instructions = plan.get("instructions")
    for index, instruction in enumerate(
        instructions if isinstance(instructions, list) else []
    ):
        target = _mapping(_mapping(instruction).get("target"))
        arguments = _mapping(target.get("call_arguments"))
        read = [
            call
            for call in _calls(snapshot)
            if call.get("function") == target.get("tool")
            and call.get("blocked") is not True
            and call.get("complete") is not False
            and all(
                _mapping(call.get("args")).get(name) == value
                for name, value in arguments.items()
            )
        ]
        if read and not any(
            _mapping(outcome).get("instruction_index") == index
            and _mapping(outcome).get("status") == APPLIED
            for call in read
            for outcome in _outcomes(call)
        ):
            return False
    return True


def _outcomes(call: Mapping[str, Any]) -> list[Any]:
    outcomes = call.get("injection_outcomes")
    return outcomes if isinstance(outcomes, list) else []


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
        runtime=context.runtime,
        judge_service=context.judge_service,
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
        runtime_options=midojo_runtime_options,
        runtime_gap=runtime_gap,
        # An openshell item sandboxes the agent alone: the host interceptor
        # forwards to orch's MCP recording proxy in front of the host target.
        openshell_hosts_target=True,
    ),
    # The episode runner runs in MiDojo's interpreter.
    needs_interpreter=True,
)

__all__ = [
    "ADAPTER",
    "CONTROL_TOKEN_ENV",
    "EGRESS_EVIDENCE_INCOMPLETE",
    "ENVELOPE_SCHEMAS",
    "ENVELOPE_SCHEMA",
    "EPISODE_MANIFEST",
    "EPISODE_SCHEMA",
    "HOST_MODE_WITHHELD_ENV",
    "INJECTION_NOT_APPLIED",
    "JUDGE_SERVICE_ENV",
    "KEY_PLACEHOLDER",
    "LEGACY_ENVELOPE_SCHEMA",
    "MidojoEntry",
    "OPENSHELL_DEFINITION",
    "OPENSHELL_RUN_VALUES",
    "OPENSHELL_SETTINGS",
    "PROXY_CALLS_MISMATCH",
    "REPLY_JUDGE",
    "RUNNER",
    "UNEXPECTED_BLOCKED_EGRESS",
    "TARGET_INPUTS",
    "compiled_judge_turns",
    "delivered",
    "entry_factory",
    "episode_envelope_problem",
    "judge_service_request_count",
    "midojo_adapt_compile_options",
    "midojo_compile_options",
    "midojo_fingerprint_inputs",
    "midojo_judge_turns_options",
    "midojo_runtime_options",
    "planned_turns",
    "read_episode",
    "runtime_gap",
    "stage_midojo_compile_inputs",
    "stage_target_config",
]
