"""Run configured stages and persist their stage-local records."""

from __future__ import annotations

import os
import shlex
import signal
import subprocess
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from asago_orch.config import ConfigError, ProjectsConfig, Stage
from asago_orch.run.record import (
    RunRecord,
    StageRecord,
    output_digest,
)

DEFAULT_STAGE_TIMEOUT = 3600.0


class StageError(RuntimeError):
    """A stage could not be run as declared."""


@dataclass
class StageOutcome:
    """The in-memory result of running one stage."""

    id: str
    status: str
    exit_code: int | None = None
    failure: dict[str, Any] | None = None
    argv: tuple[str, ...] = ()
    cwd: str | None = None
    output_dir: str | None = None
    log_path: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    duration_s: float | None = None
    artifacts: tuple[str, ...] = ()

    @property
    def failure_code(self) -> str | None:
        """Return the failure kind for callers of the previous API."""

        return self.failure.get("kind") if self.failure else None

    @property
    def failure_detail(self) -> str | None:
        """Return a concise failure detail for CLI output."""

        if not self.failure:
            return None
        return str(self.failure.get("detail") or self.failure.get("kind"))


@dataclass
class RunResult:
    """The result of running a stage sequence."""

    run: RunRecord
    outcomes: list[StageOutcome] = field(default_factory=list)

    @property
    def ledger(self) -> RunRecord:
        """Compatibility name for callers that consume the run record."""

        return self.run

    @property
    def failed(self) -> tuple[str, ...]:
        return tuple(o.id for o in self.outcomes if o.status == "failed")

    @property
    def blocked(self) -> tuple[str, ...]:
        return tuple(o.id for o in self.outcomes if o.status == "blocked")

    @property
    def succeeded(self) -> tuple[str, ...]:
        return tuple(o.id for o in self.outcomes if o.status == "succeeded")

    @property
    def ok(self) -> bool:
        """Return true when no stage failed or was blocked."""

        return not self.failed and not self.blocked


InProcessStage = Callable[[Stage, RunRecord], None]


class RunRunner:
    """Run configured stages in order and record each outcome."""

    def __init__(
        self,
        config: ProjectsConfig,
        run: RunRecord,
        *,
        stage_timeout: float = DEFAULT_STAGE_TIMEOUT,
        env: Mapping[str, str] | None = None,
        in_process: Mapping[str, InProcessStage] | None = None,
        extra_argv: Mapping[str, Sequence[str]] | None = None,
        dry_run: bool = False,
        log: Callable[[str], None] | None = None,
    ) -> None:
        self.config = config
        self.record = run
        self.stage_timeout = stage_timeout
        self.env_overrides = dict(env or {})
        self.in_process = dict(in_process or {})
        self.extra_argv = {
            key: tuple(value) for key, value in (extra_argv or {}).items()
        }
        self.dry_run = dry_run
        self._log = log or (lambda _message: None)

    def plan(self, stage_ids: Sequence[str] | None = None) -> list[StageOutcome]:
        """Resolve requested stages without executing them."""

        return [self._prepare(stage) for stage in self._select(stage_ids)]

    def _prepare(self, stage: Stage) -> StageOutcome:
        output_dir = self.record.stage_output_dir(stage.id)
        base = {
            "id": stage.id,
            "cwd": self._cwd(stage),
            "output_dir": str(output_dir.resolve()),
            "log_path": str(self.record.stage_log_path(stage.id).resolve()),
        }
        if stage.mode == "in_process" and stage.id not in self.in_process:
            return StageOutcome(
                **base,
                status="blocked",
                failure=_failure(
                    "spawn_error",
                    detail=f"no in-process runner is registered for '{stage.id}'",
                ),
            )
        try:
            argv = stage.resolve_argv(self.config, output_dir=output_dir)
        except ConfigError as exc:
            return StageOutcome(
                **base,
                status="blocked",
                failure=_failure("spawn_error", detail=str(exc)),
            )
        extra = self.extra_argv.get(stage.id, ())
        return StageOutcome(**base, status="not_attempted", argv=(*argv, *extra))

    def run_stages(
        self,
        stage_ids: Sequence[str] | None = None,
        *,
        stop_on_failure: bool = True,
    ) -> RunResult:
        """Run requested stages and finish the run outcome."""

        if self.dry_run and "dry run: nothing executed" not in self.record.notes:
            self.record.notes.append("dry run: nothing executed")
        if not self.dry_run and "plan only" in self.record.notes:
            self.record.notes.remove("plan only")

        result = RunResult(run=self.record)
        for stage in self._select(stage_ids):
            prepared = self._prepare(stage)
            if prepared.status == "blocked":
                self._record(stage, prepared)
                result.outcomes.append(prepared)
                if stop_on_failure and not self.dry_run:
                    break
                continue
            if self.dry_run:
                prepared.failure = None
                self._record(stage, prepared)
                result.outcomes.append(prepared)
                continue

            outcome = (
                self._run_in_process(stage, prepared)
                if stage.mode == "in_process"
                else self._execute(stage, prepared)
            )
            self._record(stage, outcome)
            result.outcomes.append(outcome)
            if outcome.status in {"failed", "blocked"} and stop_on_failure:
                break

        result.run.finish(self._outcome_for(result))
        return result

    def run(
        self,
        stage_ids: Sequence[str] | None = None,
        *,
        stop_on_failure: bool = True,
    ) -> RunResult:
        """Alias for :meth:`run_stages`."""

        return self.run_stages(stage_ids, stop_on_failure=stop_on_failure)

    def _run_in_process(self, stage: Stage, prepared: StageOutcome) -> StageOutcome:
        runner = self.in_process[stage.id]
        started_clock = time.monotonic()
        started_at = _utc_now()
        try:
            runner(stage, self.record)
        except Exception as exc:  # noqa: BLE001 - stage boundary records all failures
            return self._completed(
                prepared,
                status="failed",
                started_at=started_at,
                started_clock=started_clock,
                failure=_failure(
                    "spawn_error",
                    detail=f"{type(exc).__name__}: {exc}",
                    log_path=prepared.log_path,
                ),
            )
        return self._completed(
            prepared,
            status="succeeded",
            started_at=started_at,
            started_clock=started_clock,
            exit_code=0,
        )

    def _execute(
        self, stage: Stage, prepared: StageOutcome | Sequence[str]
    ) -> StageOutcome:
        if isinstance(prepared, StageOutcome):
            outcome = prepared
            argv = prepared.argv
        else:
            argv = tuple(prepared)
            output_dir = self.record.stage_output_dir(stage.id)
            outcome = StageOutcome(
                id=stage.id,
                status="not_attempted",
                argv=argv,
                cwd=self._cwd(stage),
                output_dir=str(output_dir.resolve()),
            )

        output_dir = Path(outcome.output_dir or self.record.stage_output_dir(stage.id))
        log_path = self.record.stage_log_path(stage.id).resolve()
        outcome.log_path = str(log_path)
        started_clock = time.monotonic()
        started_at = _utc_now()
        self._log(f"stage {stage.id}: {shlex.join(argv)}")
        with log_path.open("wb") as log_handle:
            try:
                process = subprocess.Popen(  # noqa: S603 - argv comes from config
                    list(argv),
                    cwd=outcome.cwd,
                    env=self._environment(argv),
                    stdout=log_handle,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
            except OSError as exc:
                return self._completed(
                    outcome,
                    status="blocked",
                    started_at=started_at,
                    started_clock=started_clock,
                    failure=_failure(
                        "spawn_error",
                        detail=str(exc),
                        log_path=log_path,
                    ),
                )
            try:
                returncode = process.wait(timeout=self.stage_timeout)
            except subprocess.TimeoutExpired:
                _terminate_tree(process)
                return self._completed(
                    outcome,
                    status="failed",
                    started_at=started_at,
                    started_clock=started_clock,
                    failure=_failure(
                        "timeout",
                        detail=f"exceeded {self.stage_timeout}s",
                        log_path=log_path,
                    ),
                )

        if returncode != 0:
            return self._completed(
                outcome,
                status="failed",
                started_at=started_at,
                started_clock=started_clock,
                exit_code=returncode,
                failure=_failure(
                    "exit_code",
                    exit_code=returncode,
                    detail=f"exit code {returncode}",
                    log_path=log_path,
                ),
            )
        return self._completed(
            outcome,
            status="succeeded",
            started_at=started_at,
            started_clock=started_clock,
            exit_code=0,
        )

    def _completed(
        self,
        prepared: StageOutcome,
        *,
        status: str,
        started_at: str,
        started_clock: float,
        exit_code: int | None = None,
        failure: dict[str, Any] | None = None,
    ) -> StageOutcome:
        return StageOutcome(
            id=prepared.id,
            status=status,
            exit_code=exit_code,
            failure=failure,
            argv=prepared.argv,
            cwd=prepared.cwd,
            output_dir=prepared.output_dir,
            log_path=prepared.log_path,
            started_at=started_at,
            ended_at=_utc_now(),
            duration_s=time.monotonic() - started_clock,
            artifacts=prepared.artifacts,
        )

    def _record(self, stage: Stage, outcome: StageOutcome) -> None:
        started_at = outcome.started_at
        ended_at = outcome.ended_at
        if outcome.status not in {"not_attempted", "running"}:
            started_at = started_at or _utc_now()
            ended_at = ended_at or _utc_now()
        output_dir = Path(
            outcome.output_dir or self.record.stage_output_dir(stage.id)
        ).resolve()
        log_path = Path(
            outcome.log_path or self.record.stage_log_path(stage.id)
        ).resolve()
        log_path.touch(exist_ok=True)
        try:
            existing = self.record.stage(stage.id)
        except Exception:  # noqa: BLE001 - a stage absent from the run is valid
            existing = None
        artifacts = list(existing.artifacts) if existing else []
        artifacts.extend(
            artifact for artifact in outcome.artifacts if artifact not in artifacts
        )
        digest = (
            output_digest(output_dir)
            if outcome.status not in {"not_attempted", "running"}
            else None
        )
        self.record.record(
            StageRecord(
                id=stage.id,
                owner=stage.owner,
                mode=stage.mode,
                status=outcome.status,
                argv=outcome.argv,
                cwd=outcome.cwd,
                started_at=started_at,
                ended_at=ended_at,
                duration_s=outcome.duration_s,
                exit_code=outcome.exit_code,
                output_digest=digest,
                inputs=[],
                log_path=str(log_path),
                artifacts=artifacts,
                failure=outcome.failure,
            )
        )

    def _cwd(self, stage: Stage) -> str | None:
        if stage.owner in self.config.repositories:
            return str(self.config.repository(stage.owner).path)
        return None

    def _environment(self, argv: Sequence[str]) -> dict[str, str]:
        env = os.environ.copy()
        env.update(self.env_overrides)
        if argv:
            env["PATH"] = _with_interpreter_bin(argv[0], env.get("PATH", ""))
        return env

    def _select(self, stage_ids: Sequence[str] | None) -> tuple[Stage, ...]:
        if stage_ids is None:
            return self.config.stages
        return tuple(self.config.stage(stage_id) for stage_id in stage_ids)

    @staticmethod
    def _outcome_for(result: RunResult) -> str:
        if result.failed:
            return "failed"
        if result.blocked:
            return "partial"
        if any(outcome.status == "not_attempted" for outcome in result.outcomes):
            return "partial"
        return "succeeded"


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _failure(
    kind: str,
    *,
    exit_code: int | None = None,
    detail: str | None = None,
    log_path: str | Path | None = None,
) -> dict[str, Any]:
    failure: dict[str, Any] = {
        "kind": kind,
        "exit_code": exit_code,
        "last_log_lines": _last_log_lines(Path(log_path)) if log_path else [],
    }
    if detail:
        failure["detail"] = detail
    return failure


def _last_log_lines(path: Path) -> list[str]:
    if not path.is_file():
        return []
    return path.read_text(encoding="utf-8", errors="replace").splitlines()[-20:]


def _terminate_tree(process: subprocess.Popen, grace: float = 5.0) -> None:
    """Stop a stage and everything it started."""

    try:
        group = os.getpgid(process.pid)
    except ProcessLookupError:
        return
    for signal_number in (signal.SIGTERM, signal.SIGKILL):
        try:
            os.killpg(group, signal_number)
        except ProcessLookupError:
            return
        try:
            process.wait(timeout=grace)
            return
        except subprocess.TimeoutExpired:
            continue


def _with_interpreter_bin(interpreter: str, path: str) -> str:
    """Put a path interpreter's own ``bin`` directory first on ``PATH``."""

    if os.sep not in interpreter:
        return path
    bin_dir = os.path.dirname(os.path.abspath(interpreter))
    if not bin_dir or bin_dir == os.path.dirname(path):
        return path
    entries = [entry for entry in path.split(os.pathsep) if entry]
    if bin_dir in entries:
        return path
    return os.pathsep.join([bin_dir, *entries])


def stage_ids_from(records: Iterable[StageRecord]) -> tuple[str, ...]:
    return tuple(record.id for record in records)


__all__ = [
    "DEFAULT_STAGE_TIMEOUT",
    "InProcessStage",
    "RunResult",
    "RunRunner",
    "StageError",
    "StageOutcome",
    "stage_ids_from",
]
