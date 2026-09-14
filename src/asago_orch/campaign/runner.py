"""Stage sequencing: run the pipeline and record what happened.

The runner executes declared commands in their owning repository. It owns
ordering, environment, logging, and fail-fast policy. It does not interpret
outputs: a stage that publishes artifacts records their paths, and a stage
that fails records a typed failure.
"""

from __future__ import annotations

import os
import shlex
import signal
import subprocess
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime

from asago_orch.campaign.ledger import CampaignLedger, StageRecord
from asago_orch.config import ConfigError, ProjectsConfig, Stage

DEFAULT_STAGE_TIMEOUT = 3600.0


class StageError(RuntimeError):
    """A stage could not be run as declared."""


@dataclass
class StageOutcome:
    """The result of running one stage."""

    id: str
    status: str
    exit_code: int | None = None
    failure_code: str | None = None
    failure_detail: str | None = None
    argv: tuple[str, ...] = ()
    log_path: str | None = None
    duration_s: float | None = None
    artifacts: tuple[str, ...] = ()


@dataclass
class CampaignRun:
    """The result of running a campaign stage sequence."""

    ledger: CampaignLedger
    outcomes: list[StageOutcome] = field(default_factory=list)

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
        """True when nothing failed or was blocked.

        A ``manual`` stage is not a failure: it is waiting for a person.
        """

        return not self.failed and not self.blocked


# A runner for in-process stages. Receives the resolved argv and the ledger.
InProcessStage = Callable[[Stage, CampaignLedger], None]


class CampaignRunner:
    """Runs the declared stages in order and records each outcome.

    ``extra_argv`` supplies per-campaign arguments appended to a stage's
    declared command line, such as the use case, bundle path, or model for a
    run. The declared argv stays the repository-owned base command.
    """

    def __init__(
        self,
        config: ProjectsConfig,
        ledger: CampaignLedger,
        *,
        stage_timeout: float = DEFAULT_STAGE_TIMEOUT,
        env: Mapping[str, str] | None = None,
        in_process: Mapping[str, InProcessStage] | None = None,
        extra_argv: Mapping[str, Sequence[str]] | None = None,
        dry_run: bool = False,
        log: Callable[[str], None] | None = None,
    ) -> None:
        self.config = config
        self.ledger = ledger
        self.stage_timeout = stage_timeout
        self.env_overrides = dict(env or {})
        self.in_process = dict(in_process or {})
        self.extra_argv = {
            key: tuple(value) for key, value in (extra_argv or {}).items()
        }
        self.dry_run = dry_run
        self._log = log or (lambda _message: None)

    # -- planning ---------------------------------------------------------

    def plan(self, stage_ids: Sequence[str] | None = None) -> list[StageOutcome]:
        """Resolve every requested stage without running anything.

        A stage whose command cannot be resolved is reported as ``blocked``
        rather than omitted, so an unconfigured tool is visible in the plan.
        """

        outcomes: list[StageOutcome] = []
        for stage in self._select(stage_ids):
            outcome = self._prepare(stage)
            outcomes.append(outcome)
        return outcomes

    def _prepare(self, stage: Stage) -> StageOutcome:
        if stage.mode == "human":
            return StageOutcome(
                id=stage.id,
                status="manual",
                failure_detail="this stage is performed by a person",
            )
        if stage.mode == "in_process" and stage.id not in self.in_process:
            return StageOutcome(
                id=stage.id,
                status="blocked",
                failure_code="no_in_process_runner",
                failure_detail=f"no in-process runner is registered for '{stage.id}'",
            )
        try:
            argv = stage.resolve_argv(self.config)
        except ConfigError as exc:
            return StageOutcome(
                id=stage.id,
                status="blocked",
                failure_code="argv_unresolved",
                failure_detail=str(exc),
            )
        extra = self.extra_argv.get(stage.id, ())
        return StageOutcome(id=stage.id, status="not_attempted", argv=(*argv, *extra))

    # -- execution --------------------------------------------------------

    def run(
        self, stage_ids: Sequence[str] | None = None, *, stop_on_failure: bool = True
    ) -> CampaignRun:
        """Run the requested stages.

        With ``dry_run`` the plan is recorded and nothing is executed, and the
        sequence never stops early: a dry run shows the complete plan.
        With ``stop_on_failure`` the sequence halts at the first stage that
        fails or is blocked, leaving later stages ``not_attempted``.
        """

        if self.dry_run and "dry run: nothing executed" not in self.ledger.notes:
            self.ledger.notes.append("dry run: nothing executed")
        if not self.dry_run and "plan only" in self.ledger.notes:
            self.ledger.notes.remove("plan only")

        run = CampaignRun(ledger=self.ledger)
        for stage in self._select(stage_ids):
            prepared = self._prepare(stage)
            if prepared.status in {"manual", "blocked"}:
                self._record(stage, prepared)
                run.outcomes.append(prepared)
                if (
                    prepared.status == "blocked"
                    and stop_on_failure
                    and not self.dry_run
                ):
                    break
                continue
            if self.dry_run:
                prepared.status = "not_attempted"
                prepared.failure_detail = "dry run: not executed"
                self._record(stage, prepared)
                run.outcomes.append(prepared)
                continue

            outcome = (
                self._run_in_process(stage)
                if stage.mode == "in_process"
                else self._execute(stage, prepared.argv)
            )
            self._record(stage, outcome)
            run.outcomes.append(outcome)
            if outcome.status in {"failed", "blocked"} and stop_on_failure:
                break

        run.ledger.finish(self._outcome_for(run))
        return run

    def _run_in_process(self, stage: Stage) -> StageOutcome:
        """Run a registered in-process stage, recording any exception."""

        runner = self.in_process[stage.id]
        started = time.monotonic()
        try:
            runner(stage, self.ledger)
        except Exception as exc:  # noqa: BLE001 - stage boundary records all failures
            return StageOutcome(
                id=stage.id,
                status="failed",
                failure_code="in_process_error",
                failure_detail=f"{type(exc).__name__}: {exc}",
                duration_s=time.monotonic() - started,
            )
        return StageOutcome(
            id=stage.id,
            status="succeeded",
            exit_code=0,
            duration_s=time.monotonic() - started,
        )

    def _execute(self, stage: Stage, argv: Sequence[str]) -> StageOutcome:
        record = self.ledger.stage_log_path(stage.id)
        cwd = (
            self.config.repository(stage.owner).path
            if stage.owner in self.config.repositories
            else None
        )
        env = os.environ.copy()
        env.update(self.env_overrides)
        env["PATH"] = _with_interpreter_bin(argv[0], env.get("PATH", ""))
        started = time.monotonic()
        self._log(f"stage {stage.id}: {shlex.join(argv)}")
        with open(record, "wb") as log_handle:
            try:
                process = subprocess.Popen(  # noqa: S603 - argv comes from config
                    list(argv),
                    cwd=cwd,
                    env=env,
                    stdout=log_handle,
                    stderr=subprocess.STDOUT,
                    # Own the process group so a timeout stops the whole tree.
                    # A stage that supervises servers (the target stack) leaves
                    # grandchildren behind otherwise, holding their ports.
                    start_new_session=True,
                )
            except FileNotFoundError as exc:
                return StageOutcome(
                    id=stage.id,
                    status="blocked",
                    failure_code="executable_missing",
                    failure_detail=str(exc),
                    argv=tuple(argv),
                    log_path=str(record),
                    duration_s=time.monotonic() - started,
                )
            try:
                returncode = process.wait(timeout=self.stage_timeout)
            except subprocess.TimeoutExpired:
                _terminate_tree(process)
                return StageOutcome(
                    id=stage.id,
                    status="failed",
                    failure_code="timeout",
                    failure_detail=f"exceeded {self.stage_timeout}s",
                    argv=tuple(argv),
                    log_path=str(record),
                    duration_s=time.monotonic() - started,
                )
        duration = time.monotonic() - started
        if returncode != 0:
            return StageOutcome(
                id=stage.id,
                status="failed",
                exit_code=returncode,
                failure_code="nonzero_exit",
                failure_detail=f"exit code {returncode}; see {record}",
                argv=tuple(argv),
                log_path=str(record),
                duration_s=duration,
            )
        return StageOutcome(
            id=stage.id,
            status="succeeded",
            exit_code=0,
            argv=tuple(argv),
            log_path=str(record),
            duration_s=duration,
        )

    def _record(self, stage: Stage, outcome: StageOutcome) -> None:
        now = _utc_now()
        finished = now if outcome.status not in {"not_attempted", "running"} else None
        # An in-process runner may register artifacts while it works; replacing
        # the stage record must not discard them.
        artifacts = list(outcome.artifacts)
        try:
            existing = self.ledger.stage(stage.id)
        except Exception:  # noqa: BLE001 - a stage absent from the ledger is fine
            existing = None
        if existing is not None:
            artifacts = [
                *existing.artifacts,
                *(a for a in artifacts if a not in existing.artifacts),
            ]
        self.ledger.record(
            StageRecord(
                id=stage.id,
                owner=stage.owner,
                mode=stage.mode,
                status=outcome.status,
                argv=outcome.argv,
                started_at=now if outcome.status != "not_attempted" else None,
                finished_at=finished,
                duration_s=outcome.duration_s,
                exit_code=outcome.exit_code,
                log_path=outcome.log_path,
                artifacts=artifacts,
                failure_code=outcome.failure_code,
                failure_detail=outcome.failure_detail,
            )
        )

    def _select(self, stage_ids: Sequence[str] | None) -> tuple[Stage, ...]:
        if stage_ids is None:
            return self.config.stages
        return tuple(self.config.stage(stage_id) for stage_id in stage_ids)

    @staticmethod
    def _outcome_for(run: CampaignRun) -> str:
        if run.failed:
            return "failed"
        if run.blocked:
            return "partial"
        if any(outcome.status == "not_attempted" for outcome in run.outcomes):
            return "partial"
        return "succeeded"


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def _terminate_tree(process: subprocess.Popen, grace: float = 5.0) -> None:
    """Stop a stage and everything it started.

    The stage runs in its own session, so signalling the process group reaches
    the servers it supervises. Send SIGTERM first so a supervisor can stop its
    children cleanly, then SIGKILL anything still alive.
    """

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
    """Put the interpreter's own ``bin`` directory first on ``PATH``.

    Repositories are invoked through their virtual environment interpreter, so
    a command they run may look for a console script that lives beside that
    interpreter. Without this, a stage behaves differently from the same
    command run under ``uv run``, which does put the environment's ``bin``
    directory on ``PATH``. Only an interpreter named by path is considered;
    a bare name is resolved from the inherited ``PATH``.
    """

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
    "CampaignRun",
    "CampaignRunner",
    "InProcessStage",
    "StageError",
    "StageOutcome",
    "stage_ids_from",
]
