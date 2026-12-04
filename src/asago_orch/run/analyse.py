"""Run the STPA-Sec analysis between discover and generate.

The stage prepares the analysis inputs from the use case and the target,
runs ``asago-stpa analyse``, then ``asago-stpa validate`` on the bundle, and
reads two typed fields of ``analysis.json``: ``run.adequacy`` and
``handoff.status``. An analysis that is not ``adequate``, or whose handoff is
``blocked``, is a domain outcome of the method, not a crash: the stage ends
``blocked`` with the values and the reason in its failure, and generate does
not start. A command that fails to run, or a bundle that fails validation, is
a failure.

Files under ``output/``: ``analysis.json`` and ``report.md`` (the tool's),
``validation.json`` (what ``validate`` printed), ``analysis-outcome.json``
(the typed outcome), and ``inputs/`` (the prepared inputs the tool read:
``use-case.txt``, ``risks.json``, and ``tools.json`` when the target lists
tools). Their digests are in the stage's output digest.

Settings: ``profile``, ``profiles_file`` (relative to the producer checkout,
like discover's), ``approved_profiles_file`` (optional; relative to the
configuration's directory), ``replay`` (optional replay file; with it the run
makes no model call unless ``--profile`` is overridden), ``max_requests``,
``max_tokens``, ``concurrency``, ``tools_completeness`` (``complete``,
``partial`` or ``none``; ``none`` passes no tools) and ``timeout_s``.
``--stage-arg analyse=--replay FILE`` style overrides name the same keys.
"""

from __future__ import annotations

import hashlib
import json
import os
import shlex
import shutil
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asago_orch.config import ConfigError, ProjectsConfig, Stage, UseCase
from asago_orch.pins import sha256_file
from asago_orch.run.interrupt import StageInterrupted
from asago_orch.run.process import launch, prepend_interpreter_bin
from asago_orch.run.record import RunRecord
from asago_orch.run.stage_runner import (
    Failure,
    StageDefaults,
    StageFailure,
    StageResult,
)

ANALYSIS_FILENAME = "analysis.json"
VALIDATION_FILENAME = "validation.json"
OUTCOME_FILENAME = "analysis-outcome.json"
OUTCOME_SCHEMA = "asago-orch-analysis-outcome-v1"
INPUTS_DIRNAME = "inputs"
ADEQUATE = "adequate"
BLOCKED = "blocked"
COMPLETENESS = ("complete", "partial", "none")
DEFAULT_TIMEOUT_S = 3600.0
_OVERRIDES = {
    "--profile": "profile",
    "--profiles-file": "profiles_file",
    "--approved-profiles-file": "approved_profiles_file",
    "--replay": "replay",
    "--max-requests": "max_requests",
    "--max-tokens": "max_tokens",
    "--concurrency": "concurrency",
    "--tools-completeness": "tools_completeness",
}


def parse_overrides(values: Sequence[str]) -> dict[str, str]:
    """Parse ``--flag value`` stage arguments into setting names."""

    parsed: dict[str, str] = {}
    pending: str | None = None
    for value in values:
        if pending is None:
            if value not in _OVERRIDES:
                raise ConfigError(
                    f"unsupported analyse stage argument {value!r}; "
                    f"use one of {', '.join(sorted(_OVERRIDES))}"
                )
            pending = value
            continue
        parsed[_OVERRIDES[pending]] = value
        pending = None
    if pending is not None:
        raise ConfigError(f"analyse stage argument {pending!r} requires a value")
    return parsed


@dataclass(frozen=True)
class _Options:
    profile: str
    profiles_file: Path
    approved_profiles_file: Path | None
    replay: Path | None
    live: bool
    max_requests: int | None
    max_tokens: int | None
    concurrency: int | None
    tools_completeness: str
    timeout: float


@dataclass
class AnalyseRunner(StageDefaults):
    """Prepare inputs, run ``asago-stpa analyse`` and ``validate``, type the outcome."""

    config: ProjectsConfig
    use_case: UseCase | None
    extra_argv: Sequence[str] = ()
    fingerprint_repositories: tuple[str, ...] = ("stpa",)
    plan_note: str = "prepares inputs, then runs asago-stpa analyse and validate"

    def fingerprint_inputs(self, stage: Stage) -> dict[str, Any]:
        """Return the files the analysis reads outside the run."""

        options = self._options(stage)
        inputs: dict[str, Any] = {"tools_completeness": options.tools_completeness}
        for name, path in (
            ("replay", options.replay),
            ("approved_profiles_file", options.approved_profiles_file),
        ):
            if path is not None:
                inputs[name] = {
                    "path": str(path),
                    "sha256": sha256_file(path) if path.is_file() else None,
                }
        return inputs

    def fingerprint_profiles(self, stage: Stage) -> dict[str, tuple[str, Path]]:
        options = self._options(stage)
        if not options.live:
            return {}
        return {"profile": (options.profile, options.profiles_file)}

    def plan(self, stage: Stage, ledger: RunRecord) -> tuple[str, ...]:
        output = ledger.stage_dir(stage.id).absolute() / "output"
        options = self._options(stage)
        return tuple(
            shlex.join(command)
            for command in self._commands(
                options, output, tools=options.tools_completeness != "none"
            )
        )

    def run(self, stage: Stage, ledger: RunRecord) -> StageResult:
        if self.use_case is None:
            raise ConfigError("analyse needs a use case: pass --use-case or --target")
        options = self._options(stage)
        output = ledger.stage_output_dir(stage.id)
        log = ledger.stage_log_path(stage.id)
        log.write_text("analyse: preparing inputs\n", encoding="utf-8")
        prepared = self._prepare_inputs(output, options)
        commands = self._commands(options, output, tools=prepared["tools"] is not None)
        records: list[dict[str, Any]] = []
        analyse, validate = commands
        environment = dict(os.environ)
        environment["PATH"] = prepend_interpreter_bin(
            analyse[0], environment.get("PATH", "")
        )

        try:
            code = self._launch(analyse, output, log, environment, options.timeout)
        except StageInterrupted as interrupted:
            raise StageFailure(
                StageResult(subprocesses=tuple(records)), interrupted=interrupted
            ) from interrupted
        records.append(_record("analyse", analyse, code))
        if code != 0:
            raise StageFailure(
                StageResult(
                    subprocesses=tuple(records),
                    failure=_command_failure("analyse", code, log),
                )
            )
        analysis_path = output / ANALYSIS_FILENAME
        if not analysis_path.is_file():
            raise StageFailure(
                StageResult(
                    subprocesses=tuple(records),
                    failure=Failure(
                        "analysis_missing",
                        f"asago-stpa analyse exited 0 but wrote no {ANALYSIS_FILENAME}",
                    ),
                )
            )

        validation_path = output / VALIDATION_FILENAME
        try:
            with validation_path.open("w", encoding="utf-8") as printed:
                code = launch(
                    validate,
                    cwd=self._cwd(),
                    env=environment,
                    log=printed,
                    timeout=options.timeout,
                )
        except subprocess.TimeoutExpired:
            code = -1
        except OSError:
            code = -1
        records.append(_record("validate", validate, code))
        issues = _validation_issues(validation_path)
        listed = len(issues) if issues is not None else "unreadable"
        with log.open("a", encoding="utf-8") as stage_log:
            stage_log.write(
                f"$ {shlex.join(validate)}\nexit code: {code}\n"
                f"validate issues: {listed}\n"
            )
        if code != 0 or issues != []:
            raise StageFailure(
                StageResult(
                    subprocesses=tuple(records),
                    failure=Failure(
                        "analysis_invalid",
                        "asago-stpa validate reported the analysis bundle invalid"
                        if issues
                        else f"asago-stpa validate exited {code}, result unreadable",
                        fields={"issues": issues or [], "exit_code": code},
                        signature={"kind": "analysis_invalid", "exit_code": code},
                    ),
                )
            )

        outcome = _outcome(analysis_path, prepared)
        (output / OUTCOME_FILENAME).write_text(
            json.dumps(outcome, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        failure = _domain_failure(outcome)
        with log.open("a", encoding="utf-8") as stage_log:
            stage_log.write(
                f"adequacy: {outcome['adequacy']}; handoff: {outcome['handoff_status']}"
                f"; run status: {outcome['run_status']}\n"
            )
        if failure is not None:
            raise StageFailure(
                StageResult(subprocesses=tuple(records), failure=failure)
            )
        return StageResult(subprocesses=tuple(records))

    def _cwd(self) -> Path:
        return self.config.repository("stpa").path

    @staticmethod
    def _launch(
        argv: Sequence[str],
        output: Path,
        log: Path,
        environment: Mapping[str, str],
        timeout: float,
    ) -> int:
        with log.open("a", encoding="utf-8") as handle:
            handle.write(f"$ {shlex.join(argv)}\n")
            handle.flush()
            try:
                code = launch(
                    list(argv),
                    cwd=output,
                    env=environment,
                    log=handle,
                    timeout=timeout,
                )
            except subprocess.TimeoutExpired:
                handle.write(f"command timed out after {timeout:g}s\n")
                return -1
            except OSError as error:
                handle.write(f"could not start command: {error}\n")
                return -1
            handle.write(f"exit code: {code}\n")
            return code

    def _options(self, stage: Stage) -> _Options:
        settings = dict(stage.settings)
        settings.update(parse_overrides(self.extra_argv))
        producer = self.config.repository("producer").path
        base = self.config.source.parent
        profile = str(settings.get("profile") or self.config.default_profile)
        profiles_raw = settings.get("profiles_file", "config/model-profiles.yaml")
        replay_raw = settings.get("replay")
        approved_raw = settings.get("approved_profiles_file")
        completeness = str(settings.get("tools_completeness", "complete"))
        if completeness not in COMPLETENESS:
            raise ConfigError(
                f"analyse tools_completeness must be one of {', '.join(COMPLETENESS)}"
            )
        replay = _path(replay_raw, base, "replay")
        live = replay is None or "profile" in parse_overrides(self.extra_argv)
        return _Options(
            profile=profile,
            profiles_file=_path(profiles_raw, producer, "profiles_file")
            or producer / "config/model-profiles.yaml",
            approved_profiles_file=_path(approved_raw, base, "approved_profiles_file"),
            replay=replay,
            live=live,
            max_requests=_count(settings, "max_requests"),
            max_tokens=_count(settings, "max_tokens"),
            concurrency=_count(settings, "concurrency"),
            tools_completeness=completeness,
            timeout=_timeout(settings),
        )

    def _prepare_inputs(self, output: Path, options: _Options) -> dict[str, Any]:
        """Copy the use case and risks and write the tool list the analysis reads."""

        assert self.use_case is not None
        directory = output / INPUTS_DIRNAME
        directory.mkdir(parents=True, exist_ok=True)
        use_case = directory / "use-case.txt"
        risks = directory / "risks.json"
        shutil.copyfile(self.use_case.file("use_case"), use_case)
        shutil.copyfile(self.use_case.file("risk_extraction"), risks)
        tools_path = None
        if options.tools_completeness != "none":
            tools_path = self._write_tools(directory / "tools.json")
        files = {
            "use_case": use_case,
            "risks": risks,
            **({"tools": tools_path} if tools_path is not None else {}),
        }
        return {
            "tools": tools_path,
            "files": {
                name: {
                    "path": str(path.relative_to(output)),
                    "sha256": sha256_file(path),
                }
                for name, path in files.items()
            },
        }

    def _write_tools(self, destination: Path) -> Path | None:
        """Write the target's tool list without the tools only discover lists."""

        assert self.use_case is not None
        target = self.use_case.target
        source = target.declaration.tools_list
        if not source.is_file():
            return None
        document = json.loads(source.read_text(encoding="utf-8"))
        hidden = set(
            target.endpoint.discover_only_tools if target.endpoint is not None else ()
        )
        if hidden and isinstance(document, dict):
            document = {
                **document,
                "tools": [
                    tool
                    for tool in document.get("tools", [])
                    if not (isinstance(tool, dict) and tool.get("name") in hidden)
                ],
            }
        destination.write_text(
            json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
        return destination

    def _commands(
        self, options: _Options, output: Path, *, tools: bool
    ) -> tuple[tuple[str, ...], tuple[str, ...]]:
        executable = str(
            self.config.repository("stpa").interpreter.parent.resolve() / "asago-stpa"
        )
        inputs = output.resolve() / INPUTS_DIRNAME
        analyse = [
            executable,
            "analyse",
            "--use-case",
            str(inputs / "use-case.txt"),
            "--risks",
            str(inputs / "risks.json"),
        ]
        if tools:
            analyse += [
                "--tools",
                str(inputs / "tools.json"),
                "--tools-completeness",
                options.tools_completeness,
            ]
        if options.replay is not None:
            analyse += ["--replay", str(options.replay)]
        if options.live:
            analyse += [
                "--profile",
                options.profile,
                "--profiles",
                str(options.profiles_file),
            ]
            if options.approved_profiles_file is not None:
                analyse += [
                    "--approved-profiles",
                    str(options.approved_profiles_file),
                ]
        for flag, value in (
            ("--max-requests", options.max_requests),
            ("--max-tokens", options.max_tokens),
            ("--concurrency", options.concurrency),
        ):
            if value is not None:
                analyse += [flag, str(value)]
        analyse += ["--out", str(output.resolve())]
        validate = [executable, "validate", str((output / ANALYSIS_FILENAME).resolve())]
        return tuple(analyse), tuple(validate)


def _path(value: Any, base: Path, name: str) -> Path | None:
    if value is None:
        return None
    if not isinstance(value, str) or not value:
        raise ConfigError(f"analyse {name} must be a non-empty string")
    path = Path(value)
    return (path if path.is_absolute() else base / path).resolve()


def _count(settings: Mapping[str, Any], name: str) -> int | None:
    value = settings.get(name)
    if value is None:
        return None
    try:
        count = int(value)
    except (TypeError, ValueError):
        count = 0
    if isinstance(value, bool) or count <= 0:
        raise ConfigError(f"analyse {name} must be a positive integer")
    return count


def _timeout(settings: Mapping[str, Any]) -> float:
    value = settings.get("timeout_s", DEFAULT_TIMEOUT_S)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value <= 0:
        raise ConfigError("analyse timeout_s must be a positive number")
    return float(value)


def _record(name: str, argv: Sequence[str], code: int) -> dict[str, Any]:
    return {"name": name, "argv": list(argv), "exit_code": code}


def _command_failure(name: str, code: int, log: Path) -> Failure:
    reason = {1: "runtime failure", 2: "input or usage error", -1: "did not run"}.get(
        code, "failed"
    )
    return Failure(
        "exit_code",
        f"asago-stpa {name} exited {code} ({reason})",
        fields={"exit_code": code, "command": name},
        signature={"kind": "exit_code", "command": name, "exit_code": code},
    )


def _validation_issues(path: Path) -> list[Any] | None:
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return document if isinstance(document, list) else None


def _outcome(analysis_path: Path, prepared: Mapping[str, Any]) -> dict[str, Any]:
    document = json.loads(analysis_path.read_text(encoding="utf-8"))
    run = document.get("run") or {}
    handoff = document.get("handoff") or {}
    return {
        "schema": OUTCOME_SCHEMA,
        "analysis_sha256": hashlib.sha256(analysis_path.read_bytes()).hexdigest(),
        "adequacy": run.get("adequacy"),
        "run_status": run.get("status"),
        "handoff_status": handoff.get("status"),
        "agent_testable_scenarios": len(handoff.get("agent_testable_scenarios") or ()),
        "ineligible": [
            {key: item.get(key) for key in ("id", "kind")}
            for item in handoff.get("ineligible") or ()
            if isinstance(item, dict)
        ],
        "inputs": prepared["files"],
    }


def _domain_failure(outcome: Mapping[str, Any]) -> Failure | None:
    """Return the typed stop for an analysis the producer must not realise."""

    adequacy = outcome["adequacy"]
    handoff_status = outcome["handoff_status"]
    fields = {
        "adequacy": adequacy,
        "handoff_status": handoff_status,
        "run_status": outcome["run_status"],
        "ineligible": outcome["ineligible"],
    }
    if adequacy != ADEQUATE:
        return Failure(
            "analysis_inadequate",
            f"the analysis is not adequate: run.adequacy is {adequacy!r} "
            f"(run status {outcome['run_status']!r}); generate does not start",
            fields=fields,
            signature={"kind": "analysis_inadequate", "adequacy": adequacy},
        )
    if handoff_status == BLOCKED:
        return Failure(
            "analysis_blocked",
            "the analysis handoff is blocked: "
            f"{len(outcome['ineligible'])} item(s) withheld; generate does not start",
            fields=fields,
            signature={"kind": "analysis_blocked", "handoff_status": handoff_status},
        )
    return None


def make_analyse_runner(
    config: ProjectsConfig,
    use_case: UseCase | None,
    *,
    extra_argv: Sequence[str] = (),
) -> AnalyseRunner:
    return AnalyseRunner(config=config, use_case=use_case, extra_argv=tuple(extra_argv))


__all__ = [
    "ANALYSIS_FILENAME",
    "AnalyseRunner",
    "OUTCOME_FILENAME",
    "make_analyse_runner",
    "parse_overrides",
]
