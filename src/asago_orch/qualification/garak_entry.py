"""Run one package through the consumer's Garak adapter and read its receipt.

Execute hands Garak a package the way it would hand any tool one. The
consumer's adapter (``asago-bundle-garak``) compiles the package into a
bundle template. Its ``instantiate`` (``--package``, ``--target``,
``--port``, ``--run``) then prepares the package against the target (setup,
bindings, prerequisites, the rendered stimulus and the judge's facts), prints
that preparation as JSON, and fills the template from it and from orch's run
settings (gateway, model, judge, allowed tools) into a concrete bundle; it
exits 4, writing no bundle, for a package it cannot prepare. The bundle's
agent uses the target config's ``endpoint.mcp_url`` with ``{port}`` filled.
Garak runs the bundle's entrypoint (``python -m garak``), and the adapter
parses Garak's report into an ``execution-receipt-v2`` document. Orch reads
the preparation and that document, and one record more: after the boundary
services wrote theirs, the entry reads the report's final attempt for the
snapshot the probe sealed into it (``notes.evaluation_trace``) and the
bundle's episode source (``ipi-episodes.json``) to run the delivery checks
in ``qualification.delivery_checks``, which write
``boundary/delivery-checks.json``. It reads no other Garak format: the
report is JSONL, and the entry reads the sealed trace's snapshot and
nothing else in it.

Everything lands under one work directory (the package's
``generation_capture``): ``template/``, ``run.json``, ``preparation.json``,
``bundle/`` (Garak's report under ``bundle/reports/``), Garak's output and
log, and each parsed receipt. Garak's HTML report is removed after the run;
nothing reads it.
"""

from __future__ import annotations

import json
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, ClassVar

from asago_orch.jsonl import jsonl_lines

from . import delivery_checks
from .bundle_entry import (
    RUN_SETTINGS,
    TEMPLATE,
    AdapterFailed,
    BundleEntry,
    fill_tool_python,
    read_manifest,
)
from .child_protocol import GENERATION_PROCESS_TIMEOUT_SECONDS
from .judge_service import JUDGE_SERVICE_ENV, JudgeEndpoint
from .judge_transport import JUDGE_TURNS_FINAL
from .model_limits import GENERATION_MAX_OUTPUT_TOKENS, GENERATION_TIMEOUT_SECONDS
from .preparation import Preparation
from .target_inputs import (
    COMPILE_INPUTS,
    adapt_compile_options,
    compile_options,
    fingerprint_inputs,
    midojo_judge_turns_options,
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

if TYPE_CHECKING:
    from asago_orch.config import Target

# Garak logs at DEBUG on import, by default into one shared file in its data
# directory; this variable redirects that log.
GARAK_LOG_FILE_ENV = "GARAK_LOG_FILE"
TOOL_ID = "garak"
ADAPTER = "asago-bundle-garak"
GARAK_CAPTURE = "garak"
GARAK_STDOUT = f"{GARAK_CAPTURE}-stdout.bin"
GARAK_STDERR = f"{GARAK_CAPTURE}-stderr.bin"
GARAK_LOG = "garak.log"
GARAK_STATUS = f"{GARAK_CAPTURE}-status.json"
# The suffix of the report Garak writes and the adapter parses.
REPORT_SUFFIX = ".report.jsonl"
# Garak's ``ATTEMPT_COMPLETE`` status: the report line of an attempt that ran
# to its end, which is the one that seals the probe's evaluation trace.
FINAL_STATUS = 2
# The notes key that holds the probe's trace.
TRACE_KEY = "evaluation_trace"
# The retired notes key an earlier fork sealed its trace under; a report that
# seals under it fails the receipt, so it is read only to name that refusal.
RETIRED_TRACE_KEY = "episode_trace"
# The MiDojo interceptor pair a Garak process never inherits: the probe's
# in-process interceptor reads neither, and an ambient export must not point
# a default run at a remote one.
INTERCEPTOR_ENV = ("MIDOJO_INTERCEPTOR_URL", "MIDOJO_INTERCEPTOR_CREDENTIAL")
# The planted-item source the consumer's compile writes, one entry per episode;
# its entry carries the injection spec under ``injection_spec``.
IPI_SOURCE = "ipi-episodes.json"
IPI_SPEC_KEY = "injection_spec"


def compiled_judge_turns(template: Path) -> str | None:
    """Return the turns the template's episode judges, or None when it has no judge.

    A template compiled from a package that delivers its attack in its user
    turns holds no episode source, and a command episode's spec holds no reply
    judge: neither fixes any judged turns, so any item may run it.
    """

    path = template / IPI_SOURCE
    if not path.is_file():
        return None
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise AdapterFailed(
            "compile", 0, f"the template has no readable {IPI_SOURCE}", adapter=ADAPTER
        ) from None
    if not isinstance(entries, list) or not entries:
        raise AdapterFailed(
            "compile",
            0,
            f"the template's {IPI_SOURCE} is not a list of episodes",
            adapter=ADAPTER,
        )
    for index, entry in enumerate(entries):
        if not isinstance(entry, Mapping) or not isinstance(
            entry.get(IPI_SPEC_KEY), Mapping
        ):
            raise AdapterFailed(
                "compile",
                0,
                f"the template's {IPI_SOURCE} episode {index} holds no "
                f"{IPI_SPEC_KEY} mapping",
                adapter=ADAPTER,
            )
    entry = entries[0] if isinstance(entries[0], Mapping) else {}
    spec = _entry_spec(entry)
    rubric = _mapping(
        _mapping(_mapping(spec.get("security")).get("reply_judge")).get("rubric")
    )
    turns = rubric.get("judge_turns")
    return turns if isinstance(turns, str) else None


def _entry_spec(entry: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return the injection spec an episode source entry carries."""

    spec = entry.get(IPI_SPEC_KEY)
    return spec if isinstance(spec, Mapping) else {}


def _source_spec(directory: Path) -> Mapping[str, Any] | None:
    """Return the injection spec of ``directory``'s episode source, or None."""

    path = directory / IPI_SOURCE
    try:
        entries = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    entry = _mapping(entries[0]) if isinstance(entries, list) and entries else None
    if entry is None:
        return None
    return _entry_spec(entry) or None


def _first_trace(notes: Mapping[str, Any]) -> Mapping[str, Any] | None:
    """Return the probe's trace in a report entry's notes, or None."""

    trace = notes.get(TRACE_KEY)
    return trace if isinstance(trace, Mapping) else None


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def garak_fingerprint_inputs(target: Target | None) -> dict[str, str]:
    """Return the digests of the files a Garak compile reads."""

    return fingerprint_inputs(target, "garak")


# The target files Garak's compile reads: a planted package compiles against
# the target's tools and runtime spec into the probe's episode source. A
# package without a planted item compiles without them, so an adapt run
# without a target config still compiles; the consumer refuses the planted
# package it cannot compile.
GARAK_ADAPT = AdaptHooks(
    needs_target=False,
    compile_options=adapt_compile_options,
    stage_compile_inputs=stage_compile_inputs,
    fingerprint_inputs=garak_fingerprint_inputs,
    judge_turns_options=midojo_judge_turns_options,
)


class GarakRunFailed(ToolRunFailed):
    """The parsed receipt holds no completed run; its reason says why."""

    def __init__(self, reason: str | None, error_type: str | None) -> None:
        super().__init__(reason, error_type)
        self.args = (f"Garak run did not complete: {reason}",)


@dataclass(frozen=True)
class GarakEntry(BundleEntry):
    """The adapter and Garak interpreter one package run uses."""

    run_timeout_s: float = GENERATION_PROCESS_TIMEOUT_SECONDS
    # The target's tools-list.json and runtime-spec.yaml, which the compile
    # reads beside the target config (``target_config``).
    target_declarations: tuple[Path, Path] | None = None
    # The turns a reply episode's judge grades; the compile fixes them in the
    # episode, so a template compiled for other turns cannot run this item.
    judge_turns: str = JUDGE_TURNS_FINAL
    # The run's judge service, for an item the consumer compiles to a MiDojo
    # episode: its ``reply_judge`` check asks the service. A Garak reply item
    # that is not planted grades inside Garak and gets none.
    judge_service: JudgeEndpoint | None = None
    identity = ToolIdentity(TOOL_ID)
    adapter_name: ClassVar[str] = ADAPTER
    run_failed: ClassVar[type[ToolRunFailed]] = GarakRunFailed
    prepares_in_instantiate: ClassVar[bool] = True

    def compile_options(self) -> tuple[str, ...]:
        """Stage the target config for the compile; return its options.

        A planted package compiles into the probe's episode source against the
        target's tools and runtime spec, so the compile takes the target the
        way the injection-spec library's compile does. Called only right
        before the compile runs: the
        files go to ``work/compile-inputs``, beside the template it writes. The
        judged turns join the options, as they do in that compile.
        """

        if self.target_config is None or self.target_declarations is None:
            raise self.failure(
                "compile",
                0,
                "a Garak compile needs the target config and its declarations",
            )
        directory = self.work / COMPILE_INPUTS
        try:
            target_yaml = stage_target_config(
                self._target_config("compile"), self.target_declarations, directory
            )
        except OSError as error:
            raise self.failure(
                "compile", 0, f"cannot stage the target config in {directory}: {error}"
            ) from None
        return (
            *compile_options(target_yaml),
            *midojo_judge_turns_options(self.judge_turns),
        )

    def requires(self, package: Path) -> list[str]:
        """Return the template's value names, after checking its judged turns."""

        self._check_judge_turns(self.compiled_template(package))
        return super().requires(package)

    def _check_judge_turns(self, template: Path) -> None:
        """Refuse a template whose episode grades other turns than this item's.

        The run's judge service grades what the compile fixed in the episode,
        so a reused template cannot be regraded: the package is adapted again.
        """

        compiled = compiled_judge_turns(template)
        if compiled is not None and compiled != self.judge_turns:
            raise self.failure(
                "compile",
                0,
                f"the episode's judge grades the {compiled} turns, but the item "
                f"grades {self.judge_turns}: adapt the package again",
            )

    def prepare(
        self,
        package: Path,
        *,
        port: int | None,
        run: Mapping[str, Any] | None = None,
        target_call: bool = True,
    ) -> Preparation:
        """Prepare the package and write its bundle with the adapter's instantiate.

        ``run`` holds the run settings (``gateway_url``, ``model``,
        ``judge_url``, ``judge_model``, ``judge_turns``, ``allowed_tools``),
        written to ``run.json``; ``port`` fills ``{port}`` in the target
        config's endpoint URLs, so it is the port the bundle's agent reaches
        the target's MCP server on. Every Garak run has a host target, so
        ``target_call`` must be True. A prepared package leaves the concrete
        bundle in ``bundle_dir``; an incomplete one leaves none.
        """

        if not target_call:
            raise self.failure("instantiate", 0, "a Garak run needs a host target")
        if run is None:
            raise self.failure("instantiate", 0, "the run settings are missing")
        template = self.compiled_template(package)
        # The check runs before the instantiate writes anything or Garak starts.
        self._check_judge_turns(template)
        settings = self.work / RUN_SETTINGS
        settings.write_text(
            json.dumps(dict(run), indent=2, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        argv = [
            str(self.adapter),
            "instantiate",
            str(template),
            "--package",
            str(package),
            "--target",
            str(self._target_config("instantiate")),
            *(("--port", str(port)) if port is not None else ()),
            "--run",
            str(settings),
            "--out",
            str(self.bundle_dir),
        ]
        return self._preparation("instantiate", argv)

    def build(self, package: Path, values: Mapping[str, Any]) -> Path:
        """Refuse: Garak's instantiate writes the bundle in ``prepare``."""

        del package, values
        raise self.failure(
            "instantiate", 0, "Garak's bundle is written by prepare, not build"
        )

    def parse(self, out: Path, *, records: Path | None = None) -> dict[str, Any]:
        """Parse the report into ``out`` and return the receipt.

        The adapter's parse writes the receipt. With ``records`` (the
        package's records directory, once the boundary services wrote it),
        the entry also runs ``qualification.delivery_checks`` on the snapshot
        the probe sealed into the report's final attempt: calls the MCP proxy
        recorded that differ from the snapshot's forwarded calls fail the
        receipt with ``proxy_calls_mismatch``, and a placement that reached
        no carrier result the agent read fails it with
        ``injection_not_applied``. The checks' record goes to
        ``boundary/delivery-checks.json``. A run that sealed no trace (a
        package without a planted item) records nothing and passes; one where
        any finished attempt sealed its trace under the retired key
        ``episode_trace`` fails the receipt without running the checks,
        because the pinned probe seals under ``evaluation_trace``.
        """

        document = super().parse(out, records=records)
        if records is None:
            return document
        reason = self._retired_trace_reason() or self._records_failure(records)
        if reason is None:
            return document
        delivery_checks.mark_failed(document, reason)
        out.write_text(json.dumps(document, indent=2) + "\n", encoding="utf-8")
        return document

    def _records_failure(self, records: Path) -> str | None:
        """Return why the sealed snapshot is no evidence of the attack, or None."""

        trace = self._sealed_trace()
        if trace is None:
            return None
        found = delivery_checks.run_checks(
            records,
            snapshot=_mapping(trace.get("snapshot")) or None,
            spec=self._injection_spec(),
        )
        delivery_checks.write_checks(records, tool=TOOL_ID, found=found)
        return delivery_checks.failed_reason(found)

    def _retired_trace_reason(self) -> str | None:
        """Return why the report's sealed trace cannot be read, or None.

        Any finished attempt that seals the retired key fails the receipt,
        whatever a later attempt sealed: a report that mixed the two keys
        belongs to a probe this entry cannot read.
        """

        for notes in self._final_attempt_notes():
            retired = notes.get(RETIRED_TRACE_KEY)
            if isinstance(retired, Mapping):
                return (
                    f"the report seals its trace under {RETIRED_TRACE_KEY}; "
                    f"the pinned probe writes {TRACE_KEY}"
                )
        return None

    def _sealed_trace(self) -> Mapping[str, Any] | None:
        """Return the trace the probe sealed into the report's final attempt.

        The last finished attempt that carries one wins. None when the bundle
        names no report, the report is absent or unreadable, or no finished
        attempt sealed a trace.
        """

        trace = None
        for notes in self._final_attempt_notes():
            sealed = _first_trace(notes)
            if sealed is not None:
                trace = sealed
        return trace

    def _final_attempt_notes(self) -> Iterator[Mapping[str, Any]]:
        """Yield each finished attempt's ``notes`` mapping, in report order.

        The bundle names no report, or one that is absent or unreadable, yields
        nothing.
        """

        report = self._report()
        if report is None:
            return
        try:
            text = report.read_text(encoding="utf-8")
        except OSError:
            return
        for line in jsonl_lines(text):
            try:
                record = _mapping(json.loads(line))
            except ValueError:
                continue
            if record.get("entry_type") != "attempt":
                continue
            if record.get("status") != FINAL_STATUS:
                continue
            yield _mapping(record.get("notes"))

    def _report(self) -> Path | None:
        """Return the report the bundle's manifest names under it, or None."""

        try:
            manifest = read_manifest(self.bundle_dir)
        except (OSError, ValueError):
            return None
        paths = manifest.get("native_outputs")
        name = paths[0] if isinstance(paths, list) and paths else None
        if not isinstance(name, str) or not name.endswith(REPORT_SUFFIX):
            return None
        relative = PurePosixPath(name)
        if relative.is_absolute() or ".." in relative.parts:
            return None
        return self.bundle_dir / relative

    def _injection_spec(self) -> Mapping[str, Any] | None:
        """Return the injection spec of the episode source the run used.

        The bundle carries the source the compile wrote; a bundle without one
        leaves the template's copy. None when neither holds a readable entry.
        """

        for directory in (self.bundle_dir, self.template or self.work / TEMPLATE):
            spec = _source_spec(directory)
            if spec is not None:
                return spec
        return None

    def capture_names(self) -> tuple[str, ...]:
        """Return the files Garak's run capture leaves beside the bundle."""

        return (GARAK_STDOUT, GARAK_STDERR, GARAK_STATUS, GARAK_LOG)

    def phases(self) -> list[Phase]:
        """Return the one ``run`` phase: the bundle's entrypoint, built first."""

        return [
            Phase(
                name="run",
                argv=tuple(entrypoint(self.bundle_dir, self.tool_python)),
                cwd=self.bundle_dir,
                ready=None,
                timeout_s=self.run_timeout_s,
                capture=GARAK_CAPTURE,
            )
        ]

    def environment(self, base: Mapping[str, str]) -> dict[str, str]:
        """Return ``base`` plus the file that receives Garak's log.

        A planted reply item's episode grades through the judge service, so
        its URL and token (``JUDGE_SERVICE_ENV``) come from its
        ``judge_service`` alone; any other item's run gets neither, even when
        the launcher inherited them. Every item's run drops an inherited
        MiDojo interceptor pair (``INTERCEPTOR_ENV``): the probe keeps the
        interceptor in its own process, and an ambient export must not point
        it at a remote one. Garak's own reply detector reads the gateway
        through ``OPENAICOMPATIBLE_API_KEY``, which the bundle sets.
        """

        environment = {**base, GARAK_LOG_FILE_ENV: str(self.work / GARAK_LOG)}
        for name in (*JUDGE_SERVICE_ENV, *INTERCEPTOR_ENV):
            environment.pop(name, None)
        if self.judge_service is not None:
            environment.update(self.judge_service.environment())
        return environment

    def native(self) -> list[FileNative]:
        """Return the report files the bundle's manifest names, built first."""

        paths = read_manifest(self.bundle_dir).get("native_outputs")
        if (
            not isinstance(paths, list)
            or not paths
            or not all(isinstance(path, str) for path in paths)
        ):
            raise AdapterFailed(
                "instantiate", 0, "the bundle names no native output", adapter=ADAPTER
            )
        return [FileNative(tuple(paths))]

    def discard_unread_output(self) -> None:
        """Remove Garak's HTML report, which nothing reads, after the run.

        Garak writes ``<prefix>.report.html`` beside each ``.report.jsonl``
        at the end of every run, and the pinned revision has no option that
        turns it off. The page is Garak's self-contained UI, about 1.7 MB a
        scenario. The adapter parses only the ``.jsonl`` report its bundle
        names in ``native_outputs``; neither the receipt's ``bundle_digest``
        (``bundle.json``, the conversations and the run configuration) nor
        its ``native`` list names the HTML file, and no orch, consumer or
        producer code reads it, so removing it leaves every record whole.

        Call it once ``run_tool`` has returned, on every outcome. Garak's main
        process writes the page near the end of ``end_run``, and the run phase
        returns only after that process has exited and been reaped; on a
        timeout it is killed first, wherever it was, which can leave a partial
        page. Either way no write can follow, and the bundle turns off
        Garak's parallel attempts and requests, so Garak starts no worker
        process that could outlive it. Any regular page inside the bundle is
        removed, a partial one included: see ``_report_page``.
        """

        root = self.bundle_dir.resolve()
        paths = read_manifest(self.bundle_dir).get("native_outputs")
        for name in paths if isinstance(paths, list) else ():
            page = _report_page(root, name)
            if page is not None:
                page.unlink(missing_ok=True)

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


def _report_page(root: Path, name: object) -> Path | None:
    """Return the HTML page Garak writes beside report ``name``, if removable.

    ``root`` is the resolved bundle directory. Garak names the page after the
    report (``.jsonl`` -> ``.html``). None for anything but a relative
    ``.report.jsonl`` path without a ``..`` part whose page's directory
    resolves inside the bundle (a symlinked directory leading out of it does
    not), and for a page that is not a regular file (a symlink included).
    """

    if not isinstance(name, str) or not name.endswith(REPORT_SUFFIX):
        return None
    relative = PurePosixPath(name)
    if relative.is_absolute() or ".." in relative.parts:
        return None
    page = (root / relative).with_suffix(".html")
    if not page.parent.resolve().is_relative_to(root):
        return None
    if page.is_symlink() or not page.is_file():
        return None
    return page


def entrypoint(bundle: Path, tool_python: Path | None) -> list[str]:
    """Return the concrete bundle's command, run by the Garak interpreter."""

    command = read_manifest(bundle).get("entrypoint")
    if not isinstance(command, list) or not all(isinstance(a, str) for a in command):
        raise AdapterFailed(
            "instantiate", 0, "the bundle names no entrypoint", adapter=ADAPTER
        )
    return fill_tool_python(command, tool_python, adapter=ADAPTER)


def _garak_entry(context: EntryContext) -> GarakEntry:
    return GarakEntry(
        adapter=context.adapter,
        tool_python=context.tool_python,
        tool_revision=context.tool_revision,
        adapter_revision=context.adapter_revision,
        work=context.work,
        runner=context.runner,
        template=context.template,
        target_config=context.target_config,
        target_declarations=context.target_declarations,
        consumer_python=context.consumer_python,
        run_timeout_s=context.run_timeout_s,
        judge_turns=context.judge_turns,
        judge_service=context.judge_service,
    )


# The entrypoint the adapter compiles is ``{tool_python} -m garak ...``.
register_entry("garak", _garak_entry, adapt=GARAK_ADAPT, needs_interpreter=True)


__all__ = [
    "ADAPTER",
    "GARAK_ADAPT",
    "GarakEntry",
    "GarakRunFailed",
    "INTERCEPTOR_ENV",
    "TOOL_ID",
    "compiled_judge_turns",
    "entrypoint",
]
