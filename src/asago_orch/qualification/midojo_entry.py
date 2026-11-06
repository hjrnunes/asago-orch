"""The MiDojo entry: the consumer's injection-spec adapter and orch's runner.

The consumer's adapter (``asago-bundle-midojo``) compiles a ``planted_item``
package, for the target's config, into one resolved injection spec:
``injection-spec.json``, alone. The document is the consumer's package
envelope (``asago-midojo-package-v1``), whose ``episode`` is MiDojo's
injection spec document; the v0 wrapper the adapter wrote before the rename
(``midojo-episode-v2``) and the pre-rename file name (``episode.json``) are
still read. A reply package's check is MiDojo's built-in ``reply_judge``, so
no verifier code comes with it and the injection spec's ``verifiers`` list is
empty. The compile reads
``tools-list.json`` and ``runtime-spec.yaml`` beside the ``target.yaml`` it
is given, and a live target keeps those two in its declarations repository,
so orch stages the three files in a directory of its own before each compile
(:func:`stage_target_config`). The compile takes ``--judge-turns``, the turns
a reply's judge grades, so a reused injection spec compiled for other turns
than the item's is refused before the tool starts. The adapter has no
``instantiate``: the injection spec is fixed by the package and the target
config.

The entry copies the injection spec into the item's concrete bundle and runs
``midojo_episode_runner.py`` in MiDojo's interpreter. The runner builds
``midojo.injection_spec.InjectionSpec`` from the package's document and
drives it through MiDojo's synchronous handle
(``midojo.injection_spec_handle.open``): the handle
opens MiDojo's host interceptor in front of the target's MCP
endpoint (orch's MCP recording proxy, which forwards to the target), gives
the agent the interceptor's ``tool_block()``, sends the injection spec's
turns to it
through the gateway, and seals. The runner leaves ``snapshot.json``,
``verdict.json`` (MiDojo's ``midojo-verdict-v1`` document) and
``delivery.json`` (its delivery facts and the plan's exposure,
``midojo-delivery-v2``; each names its ``slot_key``). The runner writes the
delivery body in MiDojo's interpreter, which carries no asago package, so the
entry stamps the 13c envelope the contract requires before the adapter reads
it (:func:`stamp_delivery`).
The target runs plain: it gets no MiDojo session, token or control-plane
URL, and neither does the agent, whose MCP tool block carries the
interceptor's URL and its bearer token as the block's ``authorization``. A
reply injection spec's ``reply_judge`` asks
the consumer's judge service as MiDojo grades: the launcher runs it for the
item (``judge_service.JudgeService``) and gives the entry its endpoint, whose
URL and token :meth:`MidojoEntry.environment` puts in the run's environment
(``JUDGE_URL``, ``JUDGE_TOKEN``) and nowhere else. The adapter's ``parse`` reads the
snapshot and the verdict, and the delivery document with ``--delivery`` when
the runner wrote one, into an ``execution-receipt-v2`` document, once.

The interceptor records every call it forwards, with what it placed in the
call's result. After the boundary services wrote their records, the entry
checks the sealed snapshot against them: a difference between the calls
orch's MCP proxy recorded and the snapshot's forwarded ``function_calls``
fails the receipt with ``proxy_calls_mismatch``, and a seed item whose
record the agent asked for but in whose result no call's injection outcome
reads ``applied`` (an unmatched record, a payload too large, an outcome the
record does not report) fails it with ``injection_not_applied``: the
payload never reached the agent, so the verdict is no evidence of the
attack. Both checks are ``qualification.delivery_checks``, which the Garak
route runs too, and both entries write their results to
``boundary/delivery-checks.json``. An ``openshell`` item whose sandbox
recorded a blocked network call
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
from asago_injection_spec.delivery_contract import write_delivery

from asago_orch.config import RUNTIME_OPENSHELL, RUNTIME_UNMANAGED, ConfigError, Target

from . import delivery_checks
from .bundle_entry import VALUES, AdapterFailed, BundleEntry
from .child_protocol import GENERATION_PROCESS_TIMEOUT_SECONDS
from .interceptor_service import CREDENTIAL_ENV as INTERCEPTOR_CREDENTIAL_ENV
from .interceptor_service import URL_ENV as INTERCEPTOR_URL_ENV
from .interceptor_service import InterceptorEndpoint
from .judge_service import TOKEN_ENV as JUDGE_TOKEN_ENV
from .judge_service import URL_ENV as JUDGE_URL_ENV
from .judge_service import JudgeEndpoint
from .judge_transport import JUDGE_TURNS_ALL, JUDGE_TURNS_FINAL
from .midojo_episode_runner import (
    INTERCEPTION,
    INTERCEPTION_REMOTE,
    INTERCEPTOR_PORTS,
)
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
    COMPILED_FILES,
    ENVELOPE_SCHEMA,
    ENVELOPE_SCHEMAS,
    EPISODE_FILE,
    INJECTION_SPEC_FILE,
    LEGACY_ENVELOPE_SCHEMA,
    compiled_document_path,
    episode_envelope_problem,
)
from .openshell_policy import unencodable
from .safe_lifecycle import IDENTITY_FILENAME, TOOL_SESSION_ENV
from .stimulus import MCP_SERVER_LABEL
from .target_inputs import (
    COMPILE_INPUTS,
    TARGET_INPUTS,
    adapt_compile_options,
    compile_options,
    fingerprint_inputs,
    stage_compile_inputs,
    stage_target_config,
)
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
# The episode document MiDojo itself writes and reads; a package envelope
# carries it at ``episode``.
EPISODE_SCHEMA = "midojo-episode-v1"
# Where the bundle holds the episode, and the files the runner leaves beside it.
EPISODE_DIR = "episode"
SNAPSHOT = "snapshot.json"
VERDICT = "verdict.json"
DELIVERY = "delivery.json"
# The delivery version the runner writes, and the provenance orch stamps it with.
# The adapter's parse reads the document back through the contract's installed
# specs, and ``write_delivery`` stamps the envelope from the same package data.
DELIVERY_SCHEMA = "midojo-delivery-v2"
DELIVERY_WRITER = "asago_orch.qualification.midojo_entry"
DELIVERY_WRITER_VERSION = "0.1.0"
# The runner's settings, which ``build`` writes from orch's values.
RUN_SETTINGS = "runner-settings.json"
RUNNER = Path(__file__).resolve().with_name("midojo_episode_runner.py")
# The one driver the adapter's parse knows: MiDojo's own client drove the run.
DRIVER = "midojo"
# The reply check, MiDojo's built-in, whose rubric names the judged turns.
REPLY_JUDGE = "reply_judge"
# What the entry puts in the gateway key variable: no real credential reaches
# MiDojo; the gateway holds the key.
KEY_PLACEHOLDER = "asago-midojo-placeholder"
RUN_KEY = "OPENAI_API_KEY"
# The two evidence-integrity reasons the delivery checks fail a receipt with;
# both entries read them from the shared module.
PROXY_CALLS_MISMATCH = delivery_checks.PROXY_CALLS_MISMATCH
INJECTION_NOT_APPLIED = delivery_checks.INJECTION_NOT_APPLIED
delivered = delivery_checks.delivered
# An openshell item's sandbox tried a network call its policy blocked and the
# target's block does not expect.
UNEXPECTED_BLOCKED_EGRESS = "openshell_unexpected_blocked_egress"
# An openshell item's snapshot does not record that MiDojo collected the
# sandbox's OCSF events completely, so its blocked calls may be missing some.
EGRESS_EVIDENCE_INCOMPLETE = "openshell_egress_evidence_incomplete"
# The one OCSF evidence status whose blocked calls are the sandbox's whole record.
COMPLETE = "complete"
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
# What the runner reads to reach MiDojo's interceptor service: only a remote
# item's own endpoint sets them, and an in-process item's run drops any
# inherited pair, so an ambient export never switches a run to remote.
INTERCEPTOR_SERVICE_ENV = (INTERCEPTOR_URL_ENV, INTERCEPTOR_CREDENTIAL_ENV)
# Why a target cannot run an openshell MiDojo item, before the block's problem.
OPENSHELL_BLOCK_GAP = (
    "MiDojo runs an openshell item from the OpenShell runtime definition orch "
    "makes from the target's runtime block, and target {target!r} cannot "
    "make one: {problem}"
)


def midojo_compile_options(target_yaml: Path) -> tuple[str, ...]:
    """Return the options ``asago-bundle-midojo compile`` takes for a staged target.

    Every allowed mutating tool forwards its writes to the target, the
    compile's default, so no ``--block`` option is passed.
    """

    return compile_options(target_yaml)


def midojo_adapt_compile_options(target: Target, directory: Path) -> tuple[str, ...]:
    """Return the adapt stage's compile options for inputs staged in ``directory``."""

    return adapt_compile_options(target, directory)


def stage_midojo_compile_inputs(target: Target, directory: Path) -> None:
    """Stage the target's config and declaration files for one adapt compile."""

    stage_compile_inputs(target, directory)


def midojo_fingerprint_inputs(target: Target) -> dict[str, str]:
    """Return the digests of the files a compile reads: the config and declarations."""

    return fingerprint_inputs(target, TOOL_ID)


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
    """Return the package document in ``directory``, or raise.

    The compile writes ``injection-spec.json``; a package compiled before the
    rename holds the same document in ``episode.json``, which is read when the
    new name is absent.
    """

    path = compiled_document_path(directory)
    if path is None:
        raise _refuse(
            f"the episode has no readable {INJECTION_SPEC_FILE} or {EPISODE_FILE}"
        )
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise _refuse(f"the episode has no readable {path.name}") from None
    if not isinstance(document, dict):
        raise _refuse(f"{path.name} is not a JSON object")
    problem = episode_envelope_problem(document)
    if problem is not None:
        raise _refuse(f"{path.name} {problem}")
    return document


def planned_turns(document: Mapping[str, Any]) -> int:
    """Return the user turns an injection spec sends: its ``episode.turns``."""

    turns = _mapping(document.get("episode")).get("turns")
    return len(turns) if isinstance(turns, list) else 0


def compiled_judge_turns(document: Mapping[str, Any]) -> str | None:
    """Return the turns a reply judge grades; None for a command injection spec.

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
    manifest_names: ClassVar[tuple[str, ...]] = COMPILED_FILES
    run_failed: ClassVar[type[ToolRunFailed]] = ToolRunFailed

    run_timeout_s: float = GENERATION_PROCESS_TIMEOUT_SECONDS
    # The target's tools-list.json and runtime-spec.yaml, which the compile
    # reads beside the target config (``target_config``).
    target_declarations: tuple[Path, Path] | None = None
    # The turns a reply's judge grades; the compile fixes them in the episode.
    judge_turns: str = JUDGE_TURNS_FINAL
    # Where the item runs the target's agent: ``unmanaged`` or ``openshell``.
    runtime: str = RUNTIME_UNMANAGED
    # Whether the parse records that runtime in the receipt. Only a run behind
    # the entry may say how it hosted the target: a replay builds the entry from
    # a saved package, so its own ``runtime`` is a default that proves nothing.
    record_runtime: bool = False
    # The judge service a reply item's grading asks; None for any other item.
    judge_service: JudgeEndpoint | None = None
    # The interceptor service a remote item's runner dials; None when the
    # interceptor runs in the runner's own process, the default.
    interceptor: InterceptorEndpoint | None = None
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
        """Return the values the runner reads; refuse another's judge turns.

        A reply injection spec names the turns its judge grades, so a reused
        adapt output compiled for other turns than the item's fails here,
        before the tool starts.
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
        """Return the values the runner reads for this item's interception.

        A remote item's runner dials the interceptor service, so orch reserves
        no port candidates for it and the settings carry none.
        """

        if self.runtime == RUNTIME_OPENSHELL:
            return OPENSHELL_RUN_VALUES
        if self.interceptor is not None:
            return tuple(key for key in RUN_VALUES if key != INTERCEPTOR_PORTS)
        return RUN_VALUES

    def build(self, package: Path, values: Mapping[str, Any]) -> Path:
        """Copy the episode into the bundle and write the runner's settings.

        Of orch's values the runner reads only ``RUN_VALUES`` (a remote item's
        fewer: it reserves no port candidates); the episode's turns are fixed
        text, so no message or turn value is written. An openshell item's
        settings hold ``OPENSHELL_SETTINGS`` and, under ``openshell``, the
        OpenShell runtime definition made from the target's runtime block and
        the item's values.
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
            settings = {key: values[key] for key in self._run_values()}
            if self.interceptor is not None:
                # The runner dials the launcher's interceptor service: it reads
                # the pair from its environment and binds no port of its own.
                settings[INTERCEPTION] = INTERCEPTION_REMOTE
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
        other item's run gets neither. A remote item's interceptor service URL
        and bind credential (``INTERCEPTOR_SERVICE_ENV``) come from its
        ``interceptor`` alone: any other item's run drops an inherited pair,
        so an ambient export never switches a default run to remote.
        """

        environment = dict(base)
        environment[RUN_KEY] = KEY_PLACEHOLDER
        for name in (
            *HOST_MODE_WITHHELD_ENV,
            *JUDGE_SERVICE_ENV,
            *INTERCEPTOR_SERVICE_ENV,
        ):
            environment.pop(name, None)
        if self.judge_service is not None:
            environment.update(self.judge_service.environment())
        if self.interceptor is not None:
            environment.update(self.interceptor.environment())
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
        reads that receipt instead and checks the sealed snapshot with
        ``qualification.delivery_checks``, which writes
        ``boundary/delivery-checks.json``: calls the MCP proxy recorded that
        differ from the snapshot's forwarded calls fail it with
        ``proxy_calls_mismatch``, a placement that reached no carrier result
        the agent read fails it with ``injection_not_applied``, an openshell
        item whose snapshot does not record complete OCSF evidence with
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
            delivery_checks.mark_failed(document, reason)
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
            "--driver",
            DRIVER,
            "--tool-revision",
            self.tool_revision,
        ]
        if self.adapter_revision:
            argv += ["--adapter-revision", self.adapter_revision]
        delivery = self.bundle_dir / DELIVERY
        if delivery.is_file():
            stamp_delivery(delivery)
            argv += ["--delivery", str(delivery)]
        if self.record_runtime:
            argv += ["--runtime", self.runtime]
            for fact in runtime_evidence(self.runtime, self.work.parent):
                argv += ["--runtime-evidence", fact]
        self._adapter(*argv)
        document = json.loads(out.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            raise self.failure("parse", 0, "the receipt is not an object")
        return document

    def _records_failure(self, records: Path) -> str | None:
        """Return why the sealed snapshot is no evidence of the attack, or None.

        The delivery checks (the proxy's calls against the snapshot's, and
        each placement's sealed outcome) write
        ``boundary/delivery-checks.json``; the first failed one fails the
        receipt. An openshell item's sandbox evidence is checked after them.
        """

        snapshot = _read_object(self.bundle_dir / SNAPSHOT)
        if snapshot is None:
            return None
        found = delivery_checks.run_checks(
            records, snapshot=snapshot, spec=read_episode(self.episode_dir)
        )
        delivery_checks.write_checks(records, tool=TOOL_ID, found=found)
        reason = delivery_checks.failed_reason(found)
        if reason is not None:
            return reason
        if self.runtime != RUNTIME_OPENSHELL:
            return None
        if ocsf_evidence_status(snapshot) != COMPLETE:
            return EGRESS_EVIDENCE_INCOMPLETE
        if unexpected_blocked(
            snapshot, self._openshell_block()["expected_network_calls_blocked"]
        ):
            return UNEXPECTED_BLOCKED_EGRESS
        return None


# The records a run leaves of how it hosted the target: the launcher's identity
# of each service it started under the package's ``runtime_state``, and the
# sandbox records an OpenShell item's capture holds. ``runtime_evidence`` reads
# them, and names each by its path relative to the package directory.
RUNTIME_STATE = "runtime_state"
OPENSHELL_RECORDS = (
    "generation_capture/openshell-evidence.json",
    "generation_capture/openshell-sandboxes.json",
    "generation_capture/openshell-sandbox-telemetry.json",
)
NO_SANDBOX_RECORD = "the launcher recorded no OpenShell sandbox file for this item"


def runtime_evidence(runtime: str, package_dir: Path) -> tuple[str, ...]:
    """Return the facts the run left of how it hosted the target.

    Each fact is read here from one record of the run, and names that record by
    its path relative to ``package_dir``; a record that is absent, unreadable or
    malformed contributes nothing and raises nothing. An ``unmanaged`` run
    states the service it started for each process identity the launcher wrote,
    and, when it left no OpenShell record file at all, that it left none. An
    ``openshell`` run names each sandbox record it left. The facts follow the
    record paths, so a caller's order is the same for the same package; a run
    may leave no record to cite, and the parse then names the type alone.
    """

    present = tuple(
        name for name in OPENSHELL_RECORDS if (package_dir / name).is_file()
    )
    recorded = tuple(
        name for name in present if _read_object(package_dir / name) is not None
    )
    if runtime == RUNTIME_OPENSHELL:
        return tuple(f"OpenShell sandbox record: {name}" for name in recorded)
    identities = sorted((package_dir / RUNTIME_STATE).glob(f"*/{IDENTITY_FILENAME}"))
    facts = [
        fact
        for fact in (_started_service(package_dir, path) for path in identities)
        if fact is not None
    ]
    if not present:
        facts.append(NO_SANDBOX_RECORD)
    return tuple(facts)


def _started_service(package_dir: Path, path: Path) -> str | None:
    """Return the fact one service's process identity states, or None."""

    document = _read_object(path)
    if document is None:
        return None
    service, port = document.get("service"), document.get("port")
    if not isinstance(service, str) or isinstance(port, bool):
        return None
    if not isinstance(port, int):
        return None
    return (
        f"the launcher started the {service} service on port {port} "
        f"({path.relative_to(package_dir)})"
    )


def stamp_delivery(path: Path) -> None:
    """Stamp the runner's delivery body with the envelope its contract requires.

    The runner writes ``delivery.json`` in MiDojo's interpreter, which carries
    no asago package; orch stamps the envelope here, before the adapter reads
    the document. A delivery recorded before the rename
    (``midojo-delivery-v1``) is left as it is: the adapter reads a legacy
    document without an envelope.
    """

    document = _read_object(path)
    if document is None or "contract" in document:
        return
    if document.get("schema_version") != DELIVERY_SCHEMA:
        return
    stamped = write_delivery(
        document,
        writer=DELIVERY_WRITER,
        writer_version=DELIVERY_WRITER_VERSION,
    )
    path.write_text(
        json.dumps(stamped, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
        encoding="utf-8",
    )


def _read_object(path: Path) -> dict[str, Any] | None:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return document if isinstance(document, dict) else None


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
        # The run behind the context hosted the target: its parse records how.
        record_runtime=True,
        judge_service=context.judge_service,
        interceptor=context.interceptor,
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
    "EPISODE_FILE",
    "EPISODE_SCHEMA",
    "INJECTION_SPEC_FILE",
    "HOST_MODE_WITHHELD_ENV",
    "INJECTION_NOT_APPLIED",
    "INTERCEPTOR_SERVICE_ENV",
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
    "runtime_evidence",
    "runtime_gap",
    "stage_midojo_compile_inputs",
    "stage_target_config",
]
