"""Target discovery orchestration.

The hub owns the boundary around target discovery. Qualification code in
``asago_orch.qualification`` owns lifecycle and runtime-context capture; this
module starts one safe target, invokes the scanner, and publishes paired
outputs.
"""

from __future__ import annotations

import json
import os
import shlex
import shutil
import subprocess
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asago_orch.config import ConfigError, ProjectsConfig, Stage, TargetBundle
from asago_orch.run.record import RunRecord, sha256_file

CommandRunner = Callable[[Sequence[str], Path, Path, float], int]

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
_CAPTURE_DIR = "capture"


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


def _run_command(
    argv: Sequence[str],
    cwd: Path,
    log_path: Path,
    timeout: float,
) -> int:
    """Run one command and append its output to the stage log."""

    with log_path.open("a", encoding="utf-8") as log:
        log.write(f"$ {shlex.join([str(item) for item in argv])}\n")
        log.flush()
        try:
            process = subprocess.Popen(
                [str(item) for item in argv],
                cwd=cwd,
                env={
                    **os.environ,
                    "PATH": _path_with_interpreter_bin(
                        argv[0], os.environ.get("PATH", "")
                    ),
                },
                stdout=log,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                exit_code = process.wait(timeout=timeout)
            except subprocess.TimeoutExpired:
                _terminate_process_group(process)
                log.write(f"command timed out after {timeout:g}s\n")
                return -1
        except OSError as error:
            log.write(f"could not start command: {error}\n")
            return -1
        log.write(f"exit code: {exit_code}\n")
        return exit_code


def _path_with_interpreter_bin(interpreter: str, path: str) -> str:
    interpreter_path = Path(interpreter)
    if not interpreter_path.is_absolute():
        return path
    bin_dir = str(interpreter_path.parent)
    entries = [entry for entry in path.split(os.pathsep) if entry and entry != bin_dir]
    return os.pathsep.join([bin_dir, *entries])


def _terminate_process_group(process: subprocess.Popen[bytes]) -> None:
    import signal

    try:
        os.killpg(process.pid, signal.SIGTERM)
    except ProcessLookupError:
        return
    try:
        process.wait(timeout=2)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(process.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        process.wait()


def _setting(
    settings: Mapping[str, Any],
    names: Sequence[str],
    default: Any,
) -> Any:
    for name in names:
        if name in settings:
            return settings[name]
    return default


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
class DiscoverRunner:
    """Run the lifecycle, scanner, and capture commands for one target."""

    config: ProjectsConfig
    target_bundle: TargetBundle | None
    extra_argv: Sequence[str] = ()
    command_runner: CommandRunner | None = None
    timeout: float = 3600.0
    fingerprint_repositories: tuple[str, ...] = ("producer", "target")

    def __call__(self, stage: Stage, ledger: RunRecord) -> None:
        self.run(stage, ledger)

    def fingerprint_inputs(self, stage: Stage) -> dict[str, Any]:
        """Return the external profile file that discovery reads."""

        options = self._options(stage)
        producer = self.config.repository("producer")
        path = self._profiles_path(producer.path, options["profiles_file"])
        return {
            "profiles_file": str(path),
            "profiles_sha256": sha256_file(path) if path.is_file() else None,
        }

    def fingerprint_profiles(self, stage: Stage) -> dict[str, tuple[str, Path]]:
        """Return the model profiles discovery and capture resolve."""

        options = self._options(stage)
        producer = self.config.repository("producer")
        path = self._profiles_path(producer.path, options["profiles_file"])
        return {
            role: (str(options[role]), path)
            for role in (
                "discovery_profile",
                "capture_query_profile",
                "gateway_profile",
            )
        }

    def _commands(
        self,
        stage: Stage,
        ledger: RunRecord,
    ) -> tuple[tuple[str, ...], ...]:
        target, producer, target_repository = self._require_inputs()
        options = self._options(stage)
        output_dir = ledger.stage_output_dir(stage.id)
        lifecycle_dir = ledger.stage_dir(stage.id) / "lifecycle"
        discovery_output = output_dir / _DISCOVERY_DIR
        profile_path = self._profiles_path(producer.path, options["profiles_file"])
        scanner = producer.interpreter.parent / "asago-target-scan"
        start = self._lifecycle_command(
            "start-safe",
            target=target,
            orch_python=self.config.repository("orch").interpreter,
            target_repository=target_repository,
            lifecycle_dir=lifecycle_dir,
            profile=options["gateway_profile"],
            profiles_file=profile_path,
        )
        verify = self._lifecycle_command(
            "verify-safe",
            target=target,
            orch_python=self.config.repository("orch").interpreter,
            target_repository=target_repository,
            lifecycle_dir=lifecycle_dir,
            profile=options["gateway_profile"],
            profiles_file=profile_path,
        )
        stop = self._lifecycle_command(
            "stop-safe",
            target=target,
            orch_python=self.config.repository("orch").interpreter,
            target_repository=target_repository,
            lifecycle_dir=lifecycle_dir,
            profile=options["gateway_profile"],
            profiles_file=profile_path,
        )
        discover = (
            str(scanner),
            "mcp",
            "--server-url",
            target.discovery.mcp_url,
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
        )
        capture_output = output_dir / _CAPTURE_DIR
        capture = (
            str(self.config.repository("orch").interpreter),
            "-m",
            "asago_orch.qualification.capture_runtime_context",
            "--mcp-url",
            target.discovery.mcp_url,
            "--target-profile",
            str((discovery_output / "execution-target-profile.json").resolve()),
            "--query-text-file",
            str(target.file(target.discovery.query_source).resolve()),
            "--query-profile",
            str(options["capture_query_profile"]),
            "--profiles",
            str(profile_path),
            "--output",
            str(capture_output.resolve()),
        )
        return (start, verify, discover, capture, stop)

    def plan_commands(
        self,
        stage: Stage,
        ledger: RunRecord,
    ) -> tuple[tuple[str, ...], ...]:
        """Resolve commands without touching the target or calling a model."""

        return self._commands(stage, ledger)

    def plan_argv(
        self,
        stage: Stage,
        ledger: RunRecord,
    ) -> tuple[str, ...]:
        """Return each resolved subprocess command as one plan entry."""

        return tuple(
            shlex.join(command) for command in self.plan_commands(stage, ledger)
        )

    def run(self, stage: Stage, ledger: RunRecord) -> None:
        """Execute the discovery sequence and always stop after a start."""

        subprocesses: list[dict[str, Any]] = []
        started = False
        primary_error: DiscoveryError | None = None
        try:
            commands = self._commands(stage, ledger)
            start_code = self._invoke(
                "target_start",
                commands[0],
                ledger,
                subprocesses,
            )
            if start_code != 0:
                raise DiscoveryError(
                    "target_start",
                    f"safe target start exited with code {start_code}",
                    subprocesses=subprocesses,
                )
            started = True

            verify_code = self._invoke(
                "target_start",
                commands[1],
                ledger,
                subprocesses,
            )
            if verify_code != 0:
                raise DiscoveryError(
                    "target_start",
                    f"safe target health verification exited with code {verify_code}",
                    subprocesses=subprocesses,
                )

            discovery_code = self._invoke(
                "discovery",
                commands[2],
                ledger,
                subprocesses,
            )
            if discovery_code != 0:
                raise DiscoveryError(
                    "discovery",
                    f"target discovery exited with code {discovery_code}",
                    subprocesses=subprocesses,
                )
            self._require_file(
                ledger.stage_output_dir(stage.id)
                / _DISCOVERY_DIR
                / "execution-target-profile.json",
                "discovery",
                subprocesses,
            )

            capture_code = self._invoke(
                "capture",
                commands[3],
                ledger,
                subprocesses,
            )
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
        except DiscoveryError as error:
            primary_error = error
        finally:
            if started:
                try:
                    stop_code = self._invoke(
                        "target_stop",
                        commands[4],
                        ledger,
                        subprocesses,
                    )
                    if stop_code != 0 and primary_error is None:
                        primary_error = DiscoveryError(
                            "target_stop",
                            f"safe target stop exited with code {stop_code}",
                            subprocesses=subprocesses,
                        )
                except Exception as error:  # pragma: no cover - defensive boundary
                    if primary_error is None:
                        primary_error = DiscoveryError(
                            "target_stop",
                            f"{type(error).__name__}: {error}",
                            subprocesses=subprocesses,
                        )
            ledger.stage(stage.id).subprocesses = list(subprocesses)
        if primary_error is not None:
            raise primary_error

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
            exit_code = _run_command(argv, cwd, log_path, self.timeout)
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

    def _publish_capture(
        self,
        stage: Stage,
        ledger: RunRecord,
        subprocesses: Sequence[Mapping[str, Any]],
    ) -> None:
        output_dir = ledger.stage_output_dir(stage.id)
        discovery_dir = output_dir / _DISCOVERY_DIR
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
                (discovery_dir / "execution-target-profile.json").read_text(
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
        try:
            shutil.copy2(runtime_path, output_dir / "runtime-context.json")
            shutil.copy2(
                discovery_dir / "execution-target-profile.json",
                output_dir / "execution-target-profile.json",
            )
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

    def _require_inputs(self) -> tuple[Any, Any, Any]:
        if self.target_bundle is None:
            raise ConfigError("discover requires --target and a target bundle")
        producer = self.config.repository("producer")
        target_repository = self.config.repository("target")
        return self.target_bundle, producer, target_repository

    def _options(self, stage: Stage) -> dict[str, Any]:
        settings = stage.settings
        legacy_query_profile = _setting(
            settings,
            ("capture_query_profile", "query_profile"),
            "gemma4-oc",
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
                "gemma4-oc",
            ),
            "capture_query_profile": _setting(
                settings,
                ("capture_query_profile", "query_profile"),
                "gemma4-oc",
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
        if not options["discovery_profile"]:
            raise ConfigError("discover discovery_profile must not be empty")
        if not options["capture_query_profile"]:
            raise ConfigError("discover capture_query_profile must not be empty")
        if not options["gateway_profile"]:
            raise ConfigError("discover gateway_profile must not be empty")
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
        target: TargetBundle,
        orch_python: Path,
        target_repository: Any,
        lifecycle_dir: Path,
        profile: Any,
        profiles_file: Path,
    ) -> tuple[str, ...]:
        return (
            str(orch_python),
            "-m",
            "asago_orch.qualification.run_recipe",
            command,
            "--component",
            "target",
            "--domain",
            target.key,
            "--port",
            str(target.discovery.mcp_port),
            "--state-dir",
            str(lifecycle_dir.resolve()),
            "--mini-agents-root",
            str(target_repository.path),
            "--profile",
            str(profile),
            "--profiles-file",
            str(profiles_file),
        )


def make_discover_runner(
    config: ProjectsConfig,
    target_bundle: TargetBundle | None,
    *,
    extra_argv: Sequence[str] = (),
    command_runner: CommandRunner | None = None,
    timeout: float = 3600.0,
) -> DiscoverRunner:
    """Build the hub-owned discover stage function."""

    return DiscoverRunner(
        config=config,
        target_bundle=target_bundle,
        extra_argv=extra_argv,
        command_runner=command_runner,
        timeout=timeout,
    )


__all__ = [
    "CommandRunner",
    "DiscoverRunner",
    "DiscoveryError",
    "make_discover_runner",
]
