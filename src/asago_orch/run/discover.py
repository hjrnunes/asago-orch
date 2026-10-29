"""Target discovery orchestration.

The hub owns the boundary around target discovery. Qualification code in
``asago_orch.qualification`` owns lifecycle and runtime-context capture; this
module starts one live target as its config's endpoint block says (in the
``discover`` stage, so with the arguments ``endpoint.start_stage.discover``
names), invokes the scanner, and publishes paired outputs. The tools the
endpoint names in ``discover_only_tools``, which the target lists only with
those arguments, stay out of the published profile; capture still selects
its observer from the scanner's profile.

A declared target is never started. Its discover runs the scanner on the
target's ``tools-list.json`` (``asago-target-scan file``) with the options a
live scan gets, publishes the profile the same way, and writes the runtime
contract orch built from the target's runtime spec. It captures nothing: when
the target declares example state, discover writes that state as
``runtime-context.json`` (``runtime-context-v1``, no reads, paired with the
published profile's digest), and otherwise writes none.

When the target's declarations directory holds ``value-facts.json``, either
kind's scanner command adds ``--value-facts`` with it: the run's pinned copy
(``asago_orch.run.inputs``), or the checkout file in a plan or a dry run.
"""

from __future__ import annotations

import functools
import json
import shlex
import shutil
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

from asago_orch.config import (
    DECLARED_RUNTIME_CONTRACT,
    ConfigError,
    ProjectsConfig,
    Stage,
    Target,
    UseCase,
)
from asago_orch.declared_target import declared_runtime_context
from asago_orch.qualification import orch_root
from asago_orch.run.carrier_marking import APPLIED as MARKING_APPLIED
from asago_orch.run.carrier_marking import EVIDENCE_FILENAME as MARKING_EVIDENCE
from asago_orch.run.carrier_marking import mark_carriers
from asago_orch.run.inputs import copied_sources
from asago_orch.run.interrupt import StageInterrupted
from asago_orch.run.process import CommandRunner, run_command
from asago_orch.run.profile_tools import drop_tools, listed_tools
from asago_orch.run.record import RunRecord, sha256_file
from asago_orch.run.stage_runner import (
    Failure,
    StageDefaults,
    StageFailure,
    StageResult,
    failure_from_exception,
)

_DISCOVERY_PROFILE_FLAGS = {
    "--profile",
    "--profiles-file",
    "--mode",
    "--interpretation-batch-size",
}
_CAPTURE_PROFILE_FLAGS = {
    "--query-profile",
    "--profiles",
    "--gateway-profile",
    "--target-model-profile",
}
# Both producer tools refuse an existing output directory, so each writes its
# own subdirectory; the subdirectories stay as discovery evidence.
_DISCOVERY_DIR = "discovery"
# The stage id the target's endpoint block keys discover's start arguments by.
_DISCOVER_STAGE = "discover"
_CAPTURE_DIR = "capture"
# The tools discover left out of the published profile because only its start
# of the target lists them (``endpoint.discover_only_tools``).
_DISCOVER_ONLY_EVIDENCE = "discover-only-tools.json"


_RUNTIME_CONTEXT_VERSION = "runtime-context-v1"
_VIOLATION_MESSAGE_LIMIT = 200


@functools.cache
def _runtime_context_validator() -> Draft202012Validator:
    """Load orch's runtime-context schema once, on first use."""

    path = (
        orch_root()
        / "contracts"
        / "runtime-context"
        / f"{_RUNTIME_CONTEXT_VERSION}.schema.json"
    )
    return Draft202012Validator(json.loads(path.read_text(encoding="utf-8")))


def runtime_context_violation(document: Any) -> str | None:
    """Return the first contract violation of a runtime context, or ``None``.

    The text reads ``<json pointer> fails <keyword>: <message>``. The pointer is
    ``/`` for the document itself. ``best_match`` picks the violation, as the
    contract's own tests do, so the answer does not depend on iteration order.
    """

    error = best_match(_runtime_context_validator().iter_errors(document))
    if error is None:
        return None
    pointer = "/" + "/".join(str(part) for part in error.absolute_path)
    message = error.message[:_VIOLATION_MESSAGE_LIMIT]
    return f"{pointer} fails {error.validator}: {message}"


class DiscoveryError(RuntimeError):
    """A discovery stage action failed with a typed failure kind."""

    def __init__(
        self,
        kind: str,
        detail: str,
        *,
        subprocesses: Sequence[Mapping[str, Any]] = (),
    ) -> None:
        super().__init__(detail)
        self.kind = kind
        self.subprocesses = tuple(dict(item) for item in subprocesses)


def _setting(
    settings: Mapping[str, Any],
    names: Sequence[str],
    default: Any,
) -> Any:
    for name in names:
        if name in settings:
            return settings[name]
    return default


def _item_timeout(settings: Mapping[str, Any], stage: str, default: float) -> float:
    """Return a stage's positive ``item_timeout_s`` setting, or ``default``."""

    timeout = _setting(settings, ("item_timeout_s",), default)
    if (
        isinstance(timeout, bool)
        or not isinstance(timeout, (int, float))
        or timeout <= 0
    ):
        raise ConfigError(f"{stage} item_timeout_s must be a positive number")
    return float(timeout)


def _parse_stage_options(values: Sequence[str]) -> dict[str, str]:
    """Parse the supported ``--stage-arg discover=...`` overrides."""

    parsed: dict[str, str] = {}
    pending: str | None = None
    for value in values:
        if value.startswith("--"):
            if pending is not None:
                raise ConfigError(
                    f"discover stage argument {pending!r} requires a value"
                )
            pending = value
            continue
        if pending is None:
            raise ConfigError(
                "discover stage arguments must alternate option and value"
            )
        parsed[pending] = value
        pending = None
    if pending is not None:
        raise ConfigError(f"discover stage argument {pending!r} requires a value")
    unknown = sorted(set(parsed) - _DISCOVERY_PROFILE_FLAGS - _CAPTURE_PROFILE_FLAGS)
    if unknown:
        raise ConfigError(
            "unsupported discover stage argument(s): " + ", ".join(unknown)
        )
    return parsed


@dataclass
class DiscoverRunner(StageDefaults):
    """Run the lifecycle, scanner, and capture commands for one target."""

    config: ProjectsConfig
    use_case: UseCase | None
    extra_argv: Sequence[str] = ()
    command_runner: CommandRunner | None = None
    timeout: float = 3600.0
    fingerprint_repositories: tuple[str, ...] = ("producer", "target")

    def fingerprint_inputs(self, stage: Stage) -> dict[str, Any]:
        """Return the external profile file that discovery reads."""

        options = self._options(stage)
        producer = self.config.repository("producer")
        path = self._profiles_path(producer.path, options["profiles_file"])
        inputs: dict[str, Any] = {
            "profiles_file": str(path),
            "profiles_sha256": sha256_file(path) if path.is_file() else None,
        }
        declared = self._declared()
        if declared is not None:
            # Only a declared target's discover reads these; a live
            # fingerprint keeps its earlier form.
            inputs["declared_files"] = {
                str(file): sha256_file(file) for file in declared.files
            }
        elif self.use_case is not None:
            # A live target's declaration files describe what discover scans
            # and name the carriers it marks; they may live in the target
            # checkout, outside every recorded input.
            inputs["declarations"] = self.use_case.target.discover_digests()
        return inputs

    def fingerprint_profiles(self, stage: Stage) -> dict[str, tuple[str, Path]]:
        """Return the model profiles discovery and capture resolve."""

        options = self._options(stage)
        producer = self.config.repository("producer")
        path = self._profiles_path(producer.path, options["profiles_file"])
        # A declared target has no capture and no gateway.
        roles = (
            ("discovery_profile",)
            if self._declared() is not None
            else ("discovery_profile", "capture_query_profile", "gateway_profile")
        )
        return {role: (str(options[role]), path) for role in roles}

    def _declared(self) -> Any:
        """Return the use case's declared target, or None for a live one."""

        if self.use_case is None:
            return None
        return self.use_case.target.declared

    def _commands(
        self,
        stage: Stage,
        ledger: RunRecord,
    ) -> tuple[tuple[str, ...], ...]:
        use_case, producer, target_repository = self._require_inputs()
        # The target supplies the domain, port and discovery identity; the use
        # case supplies the capture query text.
        target = use_case.target
        options = self._options(stage)
        output_dir = ledger.stage_output_dir(stage.id)
        lifecycle_dir = ledger.stage_dir(stage.id) / "lifecycle"
        discovery_output = output_dir / _DISCOVERY_DIR
        profile_path = self._profiles_path(producer.path, options["profiles_file"])
        scanner = producer.interpreter.parent / "asago-target-scan"
        scan_options = (
            "--target-id",
            target.discovery.target_id,
            "--authorization-scope",
            target.discovery.authorization_scope_id,
            "--output-dir",
            str(discovery_output.resolve()),
            "--profile",
            str(options["discovery_profile"]),
            "--profiles-file",
            str(profile_path),
            "--mode",
            str(options["discovery_mode"]),
            "--interpretation-batch-size",
            str(options["interpretation_batch_size"]),
            *self._value_facts_options(target, ledger),
        )
        if target.declared is not None:
            # Nothing starts: the scanner reads the declared tools list.
            tools_list = str(target.declared.tools_list)
            return ((str(scanner), "file", "--tools-list", tools_list, *scan_options),)
        start, verify, stop = (
            self._lifecycle_command(
                command,
                target=target,
                orch_python=self.config.repository("orch").interpreter,
                target_repository=target_repository,
                lifecycle_dir=lifecycle_dir,
            )
            for command in ("start", "verify", "stop")
        )
        discover = (
            str(scanner),
            "mcp",
            "--server-url",
            target.discovery.mcp_url,
            *scan_options,
        )
        capture_output = output_dir / _CAPTURE_DIR
        capture = (
            str(self.config.repository("orch").interpreter),
            "-m",
            "asago_orch.qualification.capture_runtime_context",
            "--mcp-url",
            target.discovery.mcp_url,
            "--target-profile",
            str((output_dir / "execution-target-profile.json").resolve()),
            "--query-text-file",
            str(use_case.file(target.discovery.query_source).resolve()),
            "--query-profile",
            str(options["capture_query_profile"]),
            "--profiles",
            str(profile_path),
            "--output",
            str(capture_output.resolve()),
        )
        if _discover_only_tools(target):
            # The published profile leaves out the tools only discover's start
            # lists; capture takes its observer from the scanner's profile.
            capture = (
                *capture,
                "--observer-profile",
                str((discovery_output / "execution-target-profile.json").resolve()),
            )
        return (start, verify, discover, capture, stop)

    @staticmethod
    def _value_facts_options(target: Target, ledger: RunRecord) -> tuple[str, ...]:
        """Return the scanner's ``--value-facts`` option, or none without facts.

        The scanner reads the run's copy when the run pinned one.
        """

        facts = target.declaration.value_facts
        if facts is None:
            return ()
        read = copied_sources(ledger).get(facts.resolve(), facts)
        return ("--value-facts", str(read))

    def plan_commands(
        self,
        stage: Stage,
        ledger: RunRecord,
    ) -> tuple[tuple[str, ...], ...]:
        """Resolve commands without touching the target or calling a model."""

        return self._commands(stage, ledger)

    def plan(
        self,
        stage: Stage,
        ledger: RunRecord,
    ) -> tuple[str, ...]:
        """Return each resolved subprocess command as one plan entry."""

        return tuple(
            shlex.join(command) for command in self.plan_commands(stage, ledger)
        )

    def run(self, stage: Stage, ledger: RunRecord) -> StageResult:
        """Execute the discovery sequence and always stop after a start."""

        subprocesses: list[dict[str, Any]] = []
        try:
            self._run_sequence(stage, ledger, subprocesses)
        except DiscoveryError as error:
            raise StageFailure(
                StageResult(
                    subprocesses=tuple(subprocesses),
                    failure=Failure(error.kind, str(error)),
                )
            ) from error
        except StageInterrupted as interrupted:
            raise StageFailure(
                StageResult(subprocesses=tuple(subprocesses)),
                interrupted=interrupted,
            ) from interrupted
        except Exception as error:  # noqa: BLE001 - stage boundary
            raise StageFailure(
                StageResult(
                    subprocesses=tuple(subprocesses),
                    failure=failure_from_exception(error),
                )
            ) from error
        return StageResult(subprocesses=tuple(subprocesses))

    def _run_sequence(
        self,
        stage: Stage,
        ledger: RunRecord,
        subprocesses: list[dict[str, Any]],
    ) -> None:
        if self._declared() is not None:
            self._run_declared(stage, ledger, subprocesses)
            return
        started = False
        primary_error: DiscoveryError | None = None
        try:
            commands = self._commands(stage, ledger)
            self._invoke_checked(
                "target_start",
                commands[0],
                ledger,
                subprocesses,
                "target start",
            )
            started = True
            self._invoke_checked(
                "target_start",
                commands[1],
                ledger,
                subprocesses,
                "target health verification",
            )
            self._discover_and_capture(stage, ledger, commands, subprocesses)
        except DiscoveryError as error:
            primary_error = error
        finally:
            if started:
                primary_error = self._stop_target(
                    commands[4], ledger, subprocesses, primary_error
                )
        if primary_error is not None:
            raise primary_error

    def _run_declared(
        self,
        stage: Stage,
        ledger: RunRecord,
        subprocesses: list[dict[str, Any]],
    ) -> None:
        """Profile the declared tools list and write the built runtime contract.

        With example state, also write it as the runtime context.
        """

        (command,) = self._commands(stage, ledger)
        self._invoke_checked(
            "discovery", command, ledger, subprocesses, "declared target discovery"
        )
        output_dir = ledger.stage_output_dir(stage.id)
        self._require_file(
            output_dir / _DISCOVERY_DIR / "execution-target-profile.json",
            "discovery",
            subprocesses,
        )
        self._publish_profile(stage, ledger, subprocesses)
        contract = self._declared().runtime_contract
        (output_dir / DECLARED_RUNTIME_CONTRACT).write_text(
            json.dumps(contract, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        if self._declared().state is not None:
            self._write_declared_context(output_dir, subprocesses)

    def _write_declared_context(
        self, output_dir: Path, subprocesses: Sequence[Mapping[str, Any]]
    ) -> None:
        """Write the declared state as a runtime context paired with the profile."""

        profile = json.loads(
            (output_dir / "execution-target-profile.json").read_text(encoding="utf-8")
        )
        digest = profile.get("semantic_digest") if isinstance(profile, dict) else None
        runtime = declared_runtime_context(self._declared().state, digest)
        violation = runtime_context_violation(runtime)
        if violation is not None:
            raise DiscoveryError(
                "declared_state",
                f"the runtime context of {self._declared().state_file} violates "
                f"{_RUNTIME_CONTEXT_VERSION} at {violation}",
                subprocesses=subprocesses,
            )
        (output_dir / "runtime-context.json").write_text(
            json.dumps(runtime, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )

    def _invoke_checked(
        self,
        kind: str,
        argv: Sequence[str],
        ledger: RunRecord,
        subprocesses: list[dict[str, Any]],
        description: str,
    ) -> None:
        code = self._invoke(kind, argv, ledger, subprocesses)
        if code != 0:
            raise DiscoveryError(
                kind,
                f"{description} exited with code {code}",
                subprocesses=subprocesses,
            )

    def _discover_and_capture(
        self,
        stage: Stage,
        ledger: RunRecord,
        commands: Sequence[Sequence[str]],
        subprocesses: list[dict[str, Any]],
    ) -> None:
        self._invoke_checked(
            "discovery", commands[2], ledger, subprocesses, "target discovery"
        )
        self._require_file(
            ledger.stage_output_dir(stage.id)
            / _DISCOVERY_DIR
            / "execution-target-profile.json",
            "discovery",
            subprocesses,
        )
        self._publish_profile(stage, ledger, subprocesses)
        capture_code = self._invoke("capture", commands[3], ledger, subprocesses)
        if capture_code != 0:
            raise DiscoveryError(
                "capture",
                self._capture_failure_detail(
                    ledger.stage_output_dir(stage.id) / _CAPTURE_DIR,
                    capture_code,
                ),
                subprocesses=subprocesses,
            )
        self._publish_capture(stage, ledger, subprocesses)

    def _stop_target(
        self,
        argv: Sequence[str],
        ledger: RunRecord,
        subprocesses: list[dict[str, Any]],
        primary_error: DiscoveryError | None,
    ) -> DiscoveryError | None:
        try:
            stop_code = self._invoke("target_stop", argv, ledger, subprocesses)
            if stop_code != 0 and primary_error is None:
                return DiscoveryError(
                    "target_stop",
                    f"target stop exited with code {stop_code}",
                    subprocesses=subprocesses,
                )
        except Exception as error:  # pragma: no cover - defensive boundary
            if primary_error is None:
                return DiscoveryError(
                    "target_stop",
                    f"{type(error).__name__}: {error}",
                    subprocesses=subprocesses,
                )
        return primary_error

    def _invoke(
        self,
        kind: str,
        argv: Sequence[str],
        ledger: RunRecord,
        subprocesses: list[dict[str, Any]],
    ) -> int:
        producer = self.config.repository("producer")
        orch = self.config.repository("orch")
        log_path = ledger.stage_log_path("discover")
        cwd = orch.path if str(argv[0]) == str(orch.interpreter) else producer.path
        if self.command_runner is None:
            exit_code = run_command(argv, cwd, log_path, self.timeout)
        else:
            exit_code = self.command_runner(
                tuple(argv),
                cwd,
                log_path,
                self.timeout,
            )
        subprocesses.append(
            {
                "kind": kind,
                "argv": list(argv),
                "cwd": str(cwd),
                "exit_code": exit_code,
                "log_path": str(log_path),
            }
        )
        return exit_code

    def _publish_profile(
        self,
        stage: Stage,
        ledger: RunRecord,
        subprocesses: Sequence[Mapping[str, Any]],
    ) -> None:
        """Publish the discovered profile with its carrier resources marked.

        The discovery directory keeps the scanner's profile as evidence. The
        published profile is what capture reads, so its digest binds the
        runtime context.
        """

        output_dir = ledger.stage_output_dir(stage.id)
        try:
            self._write_published_profile(output_dir, subprocesses)
        except (OSError, ValueError) as error:
            raise DiscoveryError(
                "carrier_marking",
                f"{type(error).__name__}: {error}",
                subprocesses=subprocesses,
            ) from error

    def _write_published_profile(
        self, output_dir: Path, subprocesses: Sequence[Mapping[str, Any]]
    ) -> None:
        source = output_dir / _DISCOVERY_DIR / "execution-target-profile.json"
        published = output_dir / "execution-target-profile.json"
        target = self._require_inputs()[0].target
        profile = json.loads(source.read_text(encoding="utf-8"))
        # The target's runtime spec names the tool that carries each seed slot.
        marked, marking = mark_carriers(profile, target.declaration.carrier_operations)
        named = _discover_only_tools(target)
        if named:
            # Every other stage starts the target without discover's
            # arguments, so it does not list these tools.
            missing = sorted(set(named) - listed_tools(marked))
            if missing:
                raise DiscoveryError(
                    "discover_only_tools",
                    f"endpoint.discover_only_tools names {missing}, which the "
                    "scanned profile does not list",
                    subprocesses=subprocesses,
                )
            marked, removed = drop_tools(marked, named)
            self._write_evidence(
                output_dir,
                _DISCOVER_ONLY_EVIDENCE,
                {
                    "target": target.key,
                    "start_arguments": list(_discover_start_arguments(target)),
                    "removed": list(removed),
                },
            )
        published.write_text(
            json.dumps(marked, indent=2, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
        self._write_evidence(
            output_dir,
            MARKING_EVIDENCE,
            {
                "target": target.key,
                "source": "runtime_spec",
                "status": MARKING_APPLIED,
                **marking.to_document(),
            },
        )

    @staticmethod
    def _write_evidence(
        output_dir: Path, name: str, document: Mapping[str, Any]
    ) -> None:
        (output_dir / name).write_text(
            json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )

    def _publish_capture(
        self,
        stage: Stage,
        ledger: RunRecord,
        subprocesses: Sequence[Mapping[str, Any]],
    ) -> None:
        output_dir = ledger.stage_output_dir(stage.id)
        capture_dir = output_dir / _CAPTURE_DIR
        runtime_path = capture_dir / "runtime-context.json"
        if not runtime_path.is_file():
            raise DiscoveryError(
                "capture",
                f"runtime-context capture did not write {runtime_path}",
                subprocesses=subprocesses,
            )
        try:
            runtime = json.loads(runtime_path.read_text(encoding="utf-8"))
            profile = json.loads(
                (output_dir / "execution-target-profile.json").read_text(
                    encoding="utf-8"
                )
            )
        except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
            raise DiscoveryError(
                "capture",
                f"capture outputs are not valid JSON: {type(error).__name__}: {error}",
                subprocesses=subprocesses,
            ) from error

        if not isinstance(runtime, dict) or not isinstance(profile, dict):
            raise DiscoveryError(
                "capture",
                "capture outputs must be JSON objects",
                subprocesses=subprocesses,
            )
        profile_digest = profile.get("semantic_digest")
        context_digest = runtime.get("target_profile_digest")
        if profile_digest and context_digest != profile_digest:
            raise DiscoveryError(
                "capture",
                "runtime-context target_profile_digest does not match "
                "execution-target-profile semantic_digest",
                subprocesses=subprocesses,
            )
        violation = runtime_context_violation(runtime)
        if violation is not None:
            raise DiscoveryError(
                "capture",
                f"{runtime_path} violates {_RUNTIME_CONTEXT_VERSION} at {violation}",
                subprocesses=subprocesses,
            )
        try:
            shutil.copy2(runtime_path, output_dir / "runtime-context.json")
        except OSError as error:
            raise DiscoveryError(
                "capture",
                f"could not publish runtime-context.json: {error}",
                subprocesses=subprocesses,
            ) from error

    @staticmethod
    def _capture_failure_detail(output_dir: Path, exit_code: int) -> str:
        """Include capture diagnostics while preserving its evidence files."""
        detail = f"runtime-context capture exited with code {exit_code}"
        for name in ("observation.json", "runtime-context.json"):
            path = output_dir / name
            try:
                document = json.loads(path.read_text(encoding="utf-8"))
            except (OSError, UnicodeDecodeError, json.JSONDecodeError):
                continue
            diagnostics = document.get("read_observation_diagnostics")
            if not isinstance(diagnostics, list):
                continue
            codes = [
                item.get("code")
                for item in diagnostics
                if isinstance(item, Mapping) and item.get("code")
            ]
            if codes:
                return f"{detail}; diagnostic codes: {', '.join(codes)}"
        return detail

    @staticmethod
    def _require_file(
        path: Path,
        kind: str,
        subprocesses: Sequence[Mapping[str, Any]],
    ) -> None:
        if not path.is_file():
            raise DiscoveryError(
                kind,
                f"producer command did not write {path}",
                subprocesses=subprocesses,
            )

    def _require_inputs(self) -> tuple[UseCase, Any, Any]:
        if self.use_case is None:
            raise ConfigError("discover requires a use case (--use-case or --target)")
        producer = self.config.repository("producer")
        target_repository = self.config.repository("target")
        return self.use_case, producer, target_repository

    def _options(self, stage: Stage) -> dict[str, Any]:
        settings = stage.settings
        legacy_query_profile = _setting(
            settings,
            ("capture_query_profile", "query_profile"),
            self.config.default_profile,
        )
        configured_gateway_profile = _setting(
            settings,
            ("gateway_profile", "target_model_profile"),
            None,
        )
        gateway_profile_explicit = configured_gateway_profile is not None
        options = {
            "discovery_profile": _setting(
                settings,
                ("discovery_profile", "profile"),
                self.config.default_profile,
            ),
            "capture_query_profile": _setting(
                settings,
                ("capture_query_profile", "query_profile"),
                self.config.default_profile,
            ),
            # ``capture_query_profile`` historically selected both the planner
            # and the gateway.  Preserve that behavior for configurations that
            # do not opt into the separate gateway setting.
            "gateway_profile": (
                configured_gateway_profile
                if gateway_profile_explicit
                else legacy_query_profile
            ),
            "profiles_file": _setting(
                settings,
                ("profiles_file", "model_profiles_file"),
                "config/model-profiles.yaml",
            ),
            "discovery_mode": _setting(
                settings,
                ("discovery_mode", "mode"),
                "schema_only",
            ),
            "interpretation_batch_size": _setting(
                settings,
                ("interpretation_batch_size",),
                8,
            ),
        }
        overrides = _parse_stage_options(self.extra_argv)
        for flag, value in overrides.items():
            _apply_option_override(options, flag, value, gateway_profile_explicit)
        for name in ("discovery_profile", "capture_query_profile", "gateway_profile"):
            if not options[name]:
                raise ConfigError(f"discover {name} must not be empty")
        return options

    @staticmethod
    def _profiles_path(producer_root: Path, value: Any) -> Path:
        if not isinstance(value, str) or not value:
            raise ConfigError("discover profiles_file must be a non-empty string")
        path = Path(value)
        return (
            path.resolve() if path.is_absolute() else (producer_root / path).resolve()
        )

    @staticmethod
    def _lifecycle_command(
        command: str,
        *,
        target: Target,
        orch_python: Path,
        target_repository: Any,
        lifecycle_dir: Path,
    ) -> tuple[str, ...]:
        """Return one ``run_recipe`` command for the target's discover start.

        ``run_recipe`` reads the start command from the target config's
        endpoint block, with the arguments it names for this stage: capture
        reads the state through an observer the target may list only on
        request, and execute starts the target without them.
        """

        return (
            str(orch_python),
            "-m",
            "asago_orch.qualification.run_recipe",
            command,
            "--target-config",
            str(target.manifest),
            "--stage",
            _DISCOVER_STAGE,
            "--port",
            str(target.discovery.mcp_port),
            "--state-dir",
            str(lifecycle_dir.resolve()),
            "--target-root",
            str(target_repository.path),
            "--target-python",
            str(target_repository.interpreter),
        )


make_discover_runner = DiscoverRunner


def _discover_start_arguments(target: Target) -> tuple[str, ...]:
    """Return the arguments only discover's start of ``target`` adds, if any."""

    if target.endpoint is None:
        return ()
    return target.endpoint.start_stage.get(_DISCOVER_STAGE, ())


def _discover_only_tools(target: Target) -> tuple[str, ...]:
    """Return the tools ``target`` lists only when discover starts it, if any."""

    if target.endpoint is None:
        return ()
    return target.endpoint.discover_only_tools


def _apply_option_override(
    options: dict[str, Any], flag: str, value: Any, gateway_profile_explicit: bool
) -> None:
    """Apply one ``--flag value`` stage override to the discover options."""

    if flag == "--profile":
        options["discovery_profile"] = value
    elif flag == "--query-profile":
        options["capture_query_profile"] = value
        if not gateway_profile_explicit:
            options["gateway_profile"] = value
    elif flag in {"--gateway-profile", "--target-model-profile"}:
        options["gateway_profile"] = value
    elif flag in {"--profiles-file", "--profiles"}:
        options["profiles_file"] = value
    elif flag == "--mode":
        options["discovery_mode"] = value
    elif flag == "--interpretation-batch-size":
        try:
            options["interpretation_batch_size"] = int(value)
        except ValueError as error:
            raise ConfigError(
                "--interpretation-batch-size must be an integer"
            ) from error


__all__ = [
    "CommandRunner",
    "DiscoverRunner",
    "DiscoveryError",
    "make_discover_runner",
]
