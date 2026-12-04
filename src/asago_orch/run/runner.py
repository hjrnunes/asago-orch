"""Execution of the configured, dependency-aware stage pipeline."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from glob import glob
from pathlib import Path, PurePosixPath
from typing import Any

from asago_orch.config import (
    DECLARED_TARGET,
    ConfigError,
    ProjectsConfig,
    Stage,
    UseCase,
)
from asago_orch.gold_guard import GoldGuard, GoldGuardError, GoldLeakError
from asago_orch.gold_policy import value_reaches_gold
from asago_orch.pins import git_diff_sha256
from asago_orch.run.handoff import (
    DEFAULT_ITEM_FILTERS,
    DEFAULT_REUSE_CHECKS,
    ItemFilter,
    ItemSkip,
    ReuseCheck,
    no_skip,
)
from asago_orch.run.inputs import (
    INPUT_CHANGED,
    changed_inputs,
    copied_sources,
    pin_run_inputs,
    pinned_copies,
    stage_copies,
)
from asago_orch.run.interrupt import StageInterrupted
from asago_orch.run.output_records import output_records
from asago_orch.run.process import launch, prepend_interpreter_bin
from asago_orch.run.profiles import (
    argv_profile_names,
    argv_profiles_file,
    profile_fingerprint,
)
from asago_orch.run.record import (
    STAGE_FILENAME,
    ObservationSet,
    RunRecord,
    RunRecordError,
    StageRecord,
    output_digest,
    read_run,
    sha256_file,
)
from asago_orch.run.stage_runner import (
    Failure,
    StageFailure,
    StageResult,
    StageRunner,
    failure_from_exception,
)
from asago_orch.run.status import (
    LOOP_GUARD_STATUSES,
    READABLE_STATUSES,
    STOPPING_STATUSES,
    attempt_status,
    blocked_kind,
    is_reusable_stage,
    loop_guard_signature,
    run_outcome,
)
from asago_orch.stage_coverage.capture import COVERAGE_DIRNAME, StageCoverage

DEFAULT_STAGE_TIMEOUT = 3600.0
REUSED_OUTPUT_KIND = "reused_output"
REUSED_OUTPUT_DIRNAME = "reused-output"
FINALIZE_LOG = "finalize.log"
NO_GOLD_SET = "no_gold_set"
_EXECUTE = "execute"
_SCORE = "score"


def _tail(path: Path, limit: int = 20) -> list[str]:
    if not path.is_file():
        return []
    return path.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]


def _stage_output_path(ledger: RunRecord, stage_id: str) -> Path:
    return ledger.stage_dir(stage_id) / "output"


def select_stage_range(
    config: ProjectsConfig,
    *,
    from_stage: str | None = None,
    to_stage: str | None = None,
) -> tuple[Stage, ...]:
    """Return the inclusive configured stage range."""

    stages = config.stages
    ids = [stage.id for stage in stages]
    for name in (from_stage, to_stage):
        if name is not None and name not in ids:
            raise ConfigError(f"unknown stage '{name}'")
    start = ids.index(from_stage) if from_stage is not None else 0
    end = ids.index(to_stage) if to_stage is not None else len(ids) - 1
    if start > end:
        raise ConfigError(
            f"stage range is reversed: {from_stage or ids[0]} comes after "
            f"{to_stage or ids[-1]}"
        )
    return stages[start : end + 1]


def select_run_range(
    config: ProjectsConfig,
    use_case: UseCase | None,
    *,
    from_stage: str | None = None,
    to_stage: str | None = None,
) -> tuple[Stage, ...]:
    """Return the inclusive configured stage range, less unplanned stages.

    A range that names a stage the use case does not support, or that
    reaches score without a gold set, is refused. The default range ends
    before an unplanned score, and execute, when unplanned, is left out of
    any range that spans it. No run record is read, so a run can check its
    range before it creates one.
    """

    unplanned = not_planned_stages(config, use_case)
    if not unplanned:
        return select_stage_range(config, from_stage=from_stage, to_stage=to_stage)

    for name in (from_stage, to_stage):
        if name in unplanned:
            raise ConfigError(_not_planned_detail(use_case, name, unplanned[name]))

    selected_to = to_stage
    if selected_to is None and _SCORE in unplanned:
        score_index = next(
            index for index, stage in enumerate(config.stages) if stage.id == _SCORE
        )
        selected_to = config.stages[score_index - 1].id

    stages = select_stage_range(config, from_stage=from_stage, to_stage=selected_to)
    if _SCORE in unplanned and any(stage.id == _SCORE for stage in stages):
        raise ConfigError(_not_planned_detail(use_case, _SCORE, unplanned[_SCORE]))
    return tuple(stage for stage in stages if stage.id not in unplanned)


def not_planned_stages(
    config: ProjectsConfig, use_case: UseCase | None
) -> dict[str, str]:
    """Return each configured stage the use case does not support, and why.

    Score is opt-in: only a gold-set mapping entry for the use case
    enables it. A declared target is never started, so neither execute
    nor score runs for it.
    """

    if use_case is None:
        return {}
    declared = use_case.target.is_declared
    reasons: dict[str, str] = {}
    if declared and config.has_stage(_EXECUTE):
        reasons[_EXECUTE] = DECLARED_TARGET
    if config.has_stage(_SCORE):
        if not config.has_gold_set(use_case.key):
            reasons[_SCORE] = NO_GOLD_SET
        elif declared:
            reasons[_SCORE] = DECLARED_TARGET
    return reasons


def _not_planned_detail(use_case: UseCase | None, stage_id: str, reason: str) -> str:
    assert use_case is not None
    if reason == NO_GOLD_SET:
        return (
            f"use case '{use_case.key}' has no gold set; "
            f"the {stage_id} stage cannot be selected"
        )
    return (
        f"use case '{use_case.key}' has declared target "
        f"'{use_case.target.key}', which is never started; "
        f"the {stage_id} stage cannot be selected ({reason})"
    )


@dataclass(frozen=True)
class StageOutcome:
    """The in-memory result of planning or executing one stage."""

    stage_id: str
    status: str
    argv: tuple[str, ...] = ()
    log_path: str | None = None
    failure: dict[str, Any] | None = None
    output_digest: dict[str, Any] | None = None


@dataclass
class RunResult:
    """The outcome of one selected pipeline range."""

    ledger: RunRecord
    selected: tuple[str, ...]
    outcomes: tuple[StageOutcome, ...] = ()
    succeeded: tuple[str, ...] = ()
    failed: tuple[str, ...] = ()
    blocked: tuple[str, ...] = ()
    reused: tuple[str, ...] = ()
    partial: tuple[str, ...] = ()


@dataclass
class _RangeProgress:
    """The outcomes collected while one stage range executes."""

    outcomes: list[StageOutcome] = field(default_factory=list)
    succeeded: list[str] = field(default_factory=list)
    failed: list[str] = field(default_factory=list)
    blocked: list[str] = field(default_factory=list)
    partial: list[str] = field(default_factory=list)
    reused: list[str] = field(default_factory=list)
    stopped: bool = False

    def block(self, outcome: StageOutcome, stop_on_failure: bool) -> None:
        self.outcomes.append(outcome)
        self.blocked.append(outcome.stage_id)
        if stop_on_failure:
            self.stopped = True

    def attempted(self, outcome: StageOutcome, stop_on_failure: bool) -> None:
        self.outcomes.append(outcome)
        if outcome.status == "succeeded":
            self.succeeded.append(outcome.stage_id)
        elif outcome.status == "partial":
            self.partial.append(outcome.stage_id)
        elif outcome.status == "blocked":
            self.blocked.append(outcome.stage_id)
        else:
            self.failed.append(outcome.stage_id)
        if outcome.status in STOPPING_STATUSES and stop_on_failure:
            self.stopped = True

    def result(self, ledger: RunRecord, stages: Sequence[Stage]) -> RunResult:
        return RunResult(
            ledger=ledger,
            selected=tuple(stage.id for stage in stages),
            outcomes=tuple(self.outcomes),
            succeeded=tuple(self.succeeded),
            failed=tuple(self.failed),
            blocked=tuple(self.blocked),
            reused=tuple(self.reused),
            partial=tuple(self.partial),
        )


@dataclass
class _StageAttempt:
    """How one stage body ended, before the runner assigns a status."""

    exit_code: int | None = None
    failure: dict[str, Any] | None = None
    subprocesses: list[dict[str, Any]] = field(default_factory=list)
    items: list[dict[str, Any]] = field(default_factory=list)
    failure_signature: dict[str, Any] | None = None
    interrupted: StageInterrupted | None = None
    observations: ObservationSet | None = None
    warnings: list[str] = field(default_factory=list)

    def status(self) -> str:
        return attempt_status(
            self.failure, self.exit_code, self.items, self.interrupted is not None
        )


def _loop_guard_detail(
    stage_id: str, run_ids: Sequence[str], signature: Mapping[str, Any]
) -> str:
    return (
        f"loop guard blocked stage '{stage_id}': earlier runs "
        f"{', '.join(run_ids)} have identical failed or partial attempts "
        "with failure signature "
        f"{json.dumps(signature, sort_keys=True)}"
    )


def _reusable_source_stage(stage_id: str, source_stage_dir: Path) -> dict[str, Any]:
    """Read a source ``stage.json`` and require that it may be reused."""

    source_stage_file = source_stage_dir / STAGE_FILENAME
    if not source_stage_file.is_file():
        raise RunRecordError(
            f"cannot reuse stage '{stage_id}': source record is missing"
        )
    try:
        source_stage = json.loads(source_stage_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RunRecordError(
            f"cannot reuse stage '{stage_id}': source record is invalid"
        ) from exc
    if not isinstance(source_stage, dict) or not is_reusable_stage(source_stage):
        status = source_stage.get("status") if isinstance(source_stage, dict) else None
        raise RunRecordError(
            f"cannot reuse stage '{stage_id}': source status is "
            f"{status!r} without a successful item"
        )
    return source_stage


def _verified_source_output(
    stage_id: str, source_stage_dir: Path, source_stage: Mapping[str, Any]
) -> tuple[Path, dict[str, Any]]:
    """Return a source stage's output directory and its recorded digest."""

    expected = source_stage.get("output_digest")
    source_output = source_stage_dir / "output"
    if not source_output.is_dir():
        raise RunRecordError(
            f"cannot reuse stage '{stage_id}': source output is missing"
        )
    if not isinstance(expected, dict) or expected != output_digest(source_output):
        raise RunRecordError(
            f"cannot reuse stage '{stage_id}': output digest verification failed"
        )
    return source_output, expected


def _replace_tree(source: Path, destination: Path) -> None:
    if destination.exists():
        shutil.rmtree(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    shutil.copytree(source, destination)


def _reused_items(
    source_stage: Mapping[str, Any], destination_items_dir: Path
) -> list[dict[str, Any]]:
    """Copy source item records, pointing logs at the copied item logs."""

    reused_items = []
    for source_item in source_stage.get("items") or []:
        item = dict(source_item)
        source_item_log = source_item.get("log_path")
        if source_item_log:
            destination_item_log = (
                destination_items_dir / Path(str(source_item_log)).name
            )
            if destination_item_log.is_file():
                item["log_path"] = str(destination_item_log)
        reused_items.append(item)
    return reused_items


def _recorded_output_files(source_stage_dir: Path) -> dict[str, str] | None:
    """Return the file digests a source stage recorded, or None if it has none."""

    try:
        document = json.loads(
            (source_stage_dir / STAGE_FILENAME).read_text(encoding="utf-8")
        )
    except (OSError, UnicodeError, json.JSONDecodeError):
        return None
    digest = document.get("output_digest") if isinstance(document, dict) else None
    files = digest.get("files") if isinstance(digest, dict) else None
    return dict(files) if isinstance(files, dict) else None


def _is_reused_file(relative: str, directory: str, pattern: str) -> bool:
    """Tell whether a recorded output path is one ``directory/pattern`` selects."""

    prefix = f"{directory}/"
    if not relative.startswith(prefix):
        return False
    rest = PurePosixPath(relative[len(prefix) :])
    return len(rest.parts) == len(PurePosixPath(pattern).parts) and rest.match(pattern)


def _copy_saved_files(
    saved: Mapping[str, Path], destination: Path, directory: str
) -> dict[str, Any]:
    """Replace ``destination`` with copies of ``saved`` and return its digest."""

    if destination.exists():
        shutil.rmtree(destination)
    (destination / directory).mkdir(parents=True)
    for relative, path in saved.items():
        (destination / relative).parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, destination / relative)
    return output_digest(destination)


def _reused_output_record(
    ledger: RunRecord, stage_id: str, source_run: str, directory: str, pattern: str
) -> dict[str, Any] | None:
    """Copy a source stage's saved files into this run and return the input record.

    The saved files must be exactly the ones the source stage's recorded output
    digest lists for ``directory/pattern``; a source that recorded no digest, or
    that saved no ``directory``, supplies nothing.
    """

    source_stage_dir = ledger.path.parent / source_run / "stages" / stage_id
    source_dir = source_stage_dir / "output" / directory
    recorded = _recorded_output_files(source_stage_dir) if source_dir.is_dir() else None
    if recorded is None:
        return None
    expected = {
        relative: digest
        for relative, digest in recorded.items()
        if _is_reused_file(relative, directory, pattern)
    }
    saved = {
        f"{directory}/{path.relative_to(source_dir).as_posix()}": path
        for path in sorted(source_dir.glob(pattern))
        if path.is_file()
    }
    if {relative: sha256_file(path) for relative, path in saved.items()} != expected:
        raise RunRecordError(
            f"cannot reuse saved files of stage '{stage_id}' from run "
            f"'{source_run}': they do not match its output digest"
        )
    destination = ledger.stage_dir(stage_id) / REUSED_OUTPUT_DIRNAME
    copied = _copy_saved_files(saved, destination, directory)
    if copied["files"] != expected:
        raise RunRecordError(
            f"cannot reuse saved files of stage '{stage_id}' from run "
            f"'{source_run}': copied files digest verification failed"
        )
    return {
        "kind": REUSED_OUTPUT_KIND,
        "source_run": source_run,
        "source_stage": stage_id,
        "directory": directory,
        "output_dir": str(destination),
        "output_digest": copied,
    }


def _input_digests(
    inputs: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return the read-stage tree digests and use-case and target file digests."""

    read_digests = {
        str(item["stage"]): (item.get("output_digest") or {}).get("tree_sha256")
        for item in inputs
        if "stage" in item
    }
    bundle_digests = {
        str(item["path"]): item.get("sha256")
        for item in inputs
        if item.get("kind") == "target_bundle"
    }
    read_digests.update(
        {f"target_bundle:{path}": digest for path, digest in bundle_digests.items()}
    )
    return read_digests, bundle_digests


def _skipped_item(item: Path, skip: ItemSkip) -> tuple[dict[str, Any], str]:
    """Return the skipped item record and its stage log line."""

    record = {
        "id": item.stem,
        "status": "skipped",
        "skipped": True,
        "skip_reason": skip.reason,
        "source_path": str(item),
        "exit_code": None,
        "log_path": None,
    }
    return record, f"{item.stem}: skipped {skip.label}\n"


def _target_bundle_record(
    use_case: UseCase, path: Path, copy: Path | None
) -> dict[str, Any]:
    """Return a stage's record of one use-case or target file it reads.

    ``path`` names the file in the checkout; a file the run pinned by copy is
    digested from the copy, which is what the stage reads, and the record
    adds where that lies.
    """

    read = copy if copy is not None else path
    try:
        digest, size = sha256_file(read), read.stat().st_size
    except OSError as exc:
        raise RunRecordError(f"cannot read input {read}: {exc}") from exc
    record: dict[str, Any] = {
        "kind": "target_bundle",
        "use_case": use_case.key,
        "target": use_case.target.key,
        "path": str(path),
        "sha256": digest,
        "size": size,
    }
    if copy is not None:
        record["copy"] = str(copy)
    return record


def _missing_pair_stems(stage: Stage, matched: Sequence[Path]) -> list[str]:
    assert stage.foreach is not None
    pair_suffix = stage.foreach.pair_suffix
    return sorted(
        item.stem
        for item in matched
        if pair_suffix and not item.with_name(item.stem + pair_suffix).is_file()
    )


@dataclass
class RunRunner:
    """Plan and execute stages without embedding stage-specific behavior."""

    config: ProjectsConfig
    ledger: RunRecord
    # Maps each in-process stage id to the runner that executes it.
    in_process: Mapping[str, StageRunner] = field(default_factory=dict)
    extra_argv: Mapping[str, Sequence[str]] = field(default_factory=dict)
    env: Mapping[str, str] = field(default_factory=dict)
    # None reads os.environ each time a stage is checked or started.
    inherited_env: Mapping[str, str] | None = field(default=None, repr=False)
    stage_timeout: float = DEFAULT_STAGE_TIMEOUT
    dry_run: bool = False
    retry: bool = False
    use_case: UseCase | None = None
    gold_guard: GoldGuard | None = None
    coverage: StageCoverage | None = None
    item_filters: Mapping[str, ItemFilter] = field(
        default_factory=lambda: dict(DEFAULT_ITEM_FILTERS)
    )
    # Maps a stage id to a check that refuses its saved output before reuse.
    reuse_checks: Mapping[str, ReuseCheck] = field(
        default_factory=lambda: dict(DEFAULT_REUSE_CHECKS)
    )

    def select_range(
        self,
        *,
        from_stage: str | None = None,
        to_stage: str | None = None,
    ) -> tuple[Stage, ...]:
        """Return the inclusive configured stage range, less unplanned stages.

        See :func:`select_run_range`.
        """

        return select_run_range(
            self.config, self.use_case, from_stage=from_stage, to_stage=to_stage
        )

    def not_planned_stages(self) -> dict[str, str]:
        """Return each configured stage the use case does not support, and why.

        See :func:`not_planned_stages`.
        """

        return not_planned_stages(self.config, self.use_case)

    def _record_not_planned(self) -> None:
        """Keep the unsupported stages and the recovery observation explicit."""

        for stage_id, reason in self.not_planned_stages().items():
            if stage_id == _SCORE:
                self.ledger.observations.authored_test_recovery = {"status": reason}
            self.ledger.mark_not_planned(stage_id, reason)

    def plan(
        self,
        *,
        from_stage: str | None = None,
        to_stage: str | None = None,
    ) -> tuple[StageOutcome, ...]:
        """Resolve the selected commands without starting any stage."""

        stages = self.select_range(from_stage=from_stage, to_stage=to_stage)
        self._record_not_planned()
        input_dirs: dict[str, Path] = {}
        planned: list[StageOutcome] = []
        for stage in stages:
            input_dirs = {
                dependency: _stage_output_path(self.ledger, dependency)
                for dependency in stage.reads
            }
            try:
                argv = self._argv(stage, input_dirs)
                self._check_gold_commands(stage, argv, input_dirs)
                self._check_gold_environment(stage)
            except (ConfigError, RunRecordError) as exc:
                planned.append(
                    StageOutcome(
                        stage_id=stage.id,
                        status="blocked",
                        failure={"kind": blocked_kind(exc), "detail": str(exc)},
                    )
                )
            else:
                if stage.mode == "in_process" and stage.id not in self.in_process:
                    planned.append(
                        StageOutcome(
                            stage_id=stage.id,
                            status="blocked",
                            failure={
                                "kind": "missing_runner",
                                "detail": self._missing_runner_detail(stage),
                            },
                        )
                    )
                else:
                    planned.append(
                        StageOutcome(
                            stage_id=stage.id, status="not_attempted", argv=argv
                        )
                    )
            input_dirs[stage.id] = _stage_output_path(self.ledger, stage.id)
        return tuple(planned)

    def execute(
        self,
        *,
        from_stage: str | None = None,
        to_stage: str | None = None,
        reuse: Path | None = None,
        stop_on_failure: bool = True,
    ) -> RunResult:
        """Execute the selected inclusive pipeline range."""

        stages = self.select_range(from_stage=from_stage, to_stage=to_stage)
        self._record_not_planned()
        if (
            not self.dry_run
            and from_stage is not None
            and from_stage != self.config.stages[0].id
            and reuse is None
        ):
            raise RunRecordError(
                f"--from {from_stage} requires --reuse to supply earlier outputs"
            )
        if not self.dry_run and self.ledger.persist:
            try:
                self._check_profiles_files(stages)
            except ConfigError as exc:
                self.ledger.notes.append(f"model profiles missing: {exc}")
                self.ledger.finish("failed")
                raise
            # Before the first stage, so no checkout change can reach a stage.
            try:
                pin_run_inputs(
                    self.config,
                    self.ledger,
                    stages,
                    use_case=self.use_case,
                    extra_argv=self.extra_argv,
                )
            except Exception as exc:  # noqa: BLE001 - the run must end recorded
                error = (
                    exc
                    if isinstance(exc, ConfigError | RunRecordError)
                    else RunRecordError(
                        f"cannot pin inputs: {type(exc).__name__}: {exc}"
                    )
                )
                self.ledger.notes.append(f"inputs not pinned: {error}")
                self.ledger.finish("failed")
                if error is exc:
                    raise
                raise error from exc
        try:
            return self._execute_range(stages, from_stage, reuse, stop_on_failure)
        except StageInterrupted:
            self.ledger.finish("interrupted")
            raise

    def _execute_range(
        self,
        stages: tuple[Stage, ...],
        from_stage: str | None,
        reuse: Path | None,
        stop_on_failure: bool,
    ) -> RunResult:
        try:
            reused = self._reuse_range(stages, from_stage, reuse)
        except Exception as exc:  # noqa: BLE001 - the run must end recorded
            # A refusal here comes after the record exists; keep it failed.
            if isinstance(exc, ConfigError | RunRecordError):
                self.ledger.notes.append(f"reuse refused: {exc}")
            else:
                self.ledger.notes.append(f"reuse failed: {type(exc).__name__}: {exc}")
            self.ledger.finish("failed")
            raise
        progress = _RangeProgress(reused=list(reused))
        for stage in stages:
            if progress.stopped:
                continue
            self._execute_range_stage(stage, progress, stop_on_failure)
        return self._finish_range(progress, stages)

    def _reuse_range(
        self, stages: tuple[Stage, ...], from_stage: str | None, reuse: Path | None
    ) -> tuple[str, ...]:
        if reuse is None:
            return ()
        if from_stage is None:
            raise RunRecordError("--reuse requires --from")
        return self.reuse_stage_outputs(
            reuse, stages[0].id, running=[stage.id for stage in stages]
        )

    def check_reuse(
        self,
        *,
        from_stage: str | None = None,
        to_stage: str | None = None,
        reuse: Path | None = None,
    ) -> None:
        """Raise the refusal :meth:`execute` would raise for ``reuse``, copying nothing.

        The source checks run in the order :meth:`reuse_stage_outputs` runs
        them, so a refusal keeps its message; the run checks the source again
        when it copies it.
        """

        if reuse is None:
            return
        stages = self.select_range(from_stage=from_stage, to_stage=to_stage)
        if from_stage is None:
            raise RunRecordError("--reuse requires --from")
        self.check_reuse_sources(
            reuse, stages[0].id, running=[stage.id for stage in stages]
        )

    def _finish_range(
        self, progress: _RangeProgress, stages: tuple[Stage, ...]
    ) -> RunResult:
        if self.dry_run and not (
            progress.failed or progress.blocked or progress.partial
        ):
            self.ledger.notes.append("dry run: nothing executed")
        # Evaluate replaces the observation set with its gold-free result.
        # Restore the recovery status owned by an unsupported score stage.
        self._record_not_planned()
        self.ledger.finish(
            run_outcome(
                failed=bool(progress.failed),
                blocked=bool(progress.blocked),
                partial=bool(progress.partial),
                dry_run=self.dry_run,
            )
        )
        return progress.result(self.ledger, stages)

    def _execute_range_stage(
        self,
        stage: Stage,
        progress: _RangeProgress,
        stop_on_failure: bool,
    ) -> None:
        current = self.ledger.stage(stage.id)
        if current.status == "reused":
            progress.reused.append(stage.id)
            progress.outcomes.append(
                StageOutcome(
                    stage_id=stage.id,
                    status="reused",
                    argv=current.argv,
                    log_path=current.log_path,
                    output_digest=current.output_digest,
                )
            )
            return

        inputs: list[dict[str, Any]] = []
        argv: tuple[str, ...] = ()
        try:
            input_dirs = self._attempt_input_dirs(stage)
            inputs = self._input_records(stage, input_dirs)
            argv = self._argv(stage, input_dirs)
            self._check_gold_commands(stage, argv, input_dirs)
            self._check_gold_environment(stage)
            self._check_gold_inputs(stage, input_dirs)
            inputs.extend(self._reused_output_inputs(stage))
        except (ConfigError, RunRecordError) as exc:
            outcome = self._record_blocked(
                stage,
                str(exc),
                kind=blocked_kind(exc),
                argv=argv,
                inputs=inputs,
            )
            progress.block(outcome, stop_on_failure)
            return

        if self.dry_run:
            progress.outcomes.append(self._record_dry_run(stage, argv, inputs))
            return

        if stage.mode == "in_process" and stage.id not in self.in_process:
            outcome = self._record_blocked(
                stage,
                self._missing_runner_detail(stage),
                kind="missing_runner",
            )
            progress.block(outcome, stop_on_failure)
            return

        fingerprint = self._stage_fingerprint(stage, inputs)
        loop_guard_match = self._loop_guard_match(stage, fingerprint)
        if loop_guard_match is not None and not self.retry:
            outcome = self._record_blocked(
                stage,
                _loop_guard_detail(stage.id, *loop_guard_match),
                kind="loop_guard",
            )
            progress.block(outcome, stop_on_failure)
            return

        outcome = self._execute_stage(
            stage,
            argv,
            inputs,
            fingerprint=fingerprint,
            loop_guard_override=loop_guard_match is not None and self.retry,
        )
        progress.attempted(outcome, stop_on_failure)

    def _reused_output_inputs(self, stage: Stage) -> list[dict[str, Any]]:
        """Return the verified copy of the files a stage reuses from the source run.

        An in-process stage declares what it reuses with ``reuse_output``; the
        source run must live in the same runs directory as this run.
        """

        source_run = self.ledger.reused_from
        stage_runner = self.in_process.get(stage.id)
        if (
            stage_runner is None
            or not source_run
            or source_run == self.ledger.run_id
            or not self.ledger.persist
        ):
            return []
        selection = stage_runner.reuse_output(stage)
        if selection is None:
            return []
        record = _reused_output_record(self.ledger, stage.id, source_run, *selection)
        return [] if record is None else [record]

    def _attempt_input_dirs(self, stage: Stage) -> dict[str, Path]:
        if self.dry_run:
            return {
                dependency: _stage_output_path(self.ledger, dependency)
                for dependency in stage.reads
            }
        return self._available_input_dirs(stage)

    def _record_dry_run(
        self,
        stage: Stage,
        argv: tuple[str, ...],
        inputs: list[dict[str, Any]],
    ) -> StageOutcome:
        log_path = self.ledger.stage_log_path(stage.id)
        log_path.write_text("dry run: nothing executed\n", encoding="utf-8")
        record = StageRecord(
            id=stage.id,
            owner=stage.owner,
            mode=stage.mode,
            status="not_attempted",
            argv=argv,
            cwd=str(self._cwd(stage)),
            inputs=inputs,
            log_path=str(log_path),
        )
        self.ledger.record(record)
        return StageOutcome(stage_id=stage.id, status="not_attempted", argv=argv)

    def reuse_stage_outputs(
        self,
        source_run: Path,
        from_stage: str,
        *,
        running: Iterable[str],
    ) -> tuple[str, ...]:
        """Copy and verify source outputs for stages before ``from_stage``.

        ``running`` names the stages the new run executes; a reuse check applies
        only when its reader is one of them.
        """

        source_run = Path(source_run)
        source_document = read_run(source_run)
        source_root = (
            source_run if source_run.is_dir() else source_run.parent
        ).resolve()

        stages = self.config.stages
        try:
            boundary = next(
                index for index, stage in enumerate(stages) if stage.id == from_stage
            )
        except StopIteration as exc:
            raise ConfigError(f"unknown stage '{from_stage}'") from exc

        running_ids = frozenset(running)
        input_dirs: dict[str, Path] = {}
        absent: set[str] = set()
        copied: list[str] = []
        for stage in stages[:boundary]:
            if self.ledger.stage(stage.id).status == "not_planned":
                # This run does not plan the stage, so nothing reads its output.
                absent.add(stage.id)
                continue
            if stage.id not in source_document.get("stages", {}):
                self._skip_stage_missing_from_source(
                    stage, source_run, source_document, running_ids
                )
                absent.add(stage.id)
                continue
            input_dirs[stage.id] = self._reuse_stage(
                stage, source_root, source_document, input_dirs, running_ids, absent
            )
            copied.append(stage.id)
        return tuple(copied)

    def check_reuse_sources(
        self,
        source_run: Path,
        from_stage: str,
        *,
        running: Iterable[str],
    ) -> None:
        """Refuse what :meth:`reuse_stage_outputs` refuses before it copies.

        Each stage gets the source checks in the copy's order; nothing is
        written, so this runs before the run record exists.
        """

        source_run = Path(source_run)
        source_document = read_run(source_run)
        source_root = (
            source_run if source_run.is_dir() else source_run.parent
        ).resolve()
        stages = self.config.stages
        try:
            boundary = next(
                index for index, stage in enumerate(stages) if stage.id == from_stage
            )
        except StopIteration as exc:
            raise ConfigError(f"unknown stage '{from_stage}'") from exc

        running_ids = frozenset(running)
        not_planned = self.not_planned_stages()
        for stage in stages[:boundary]:
            if stage.id in not_planned:
                continue
            if stage.id not in source_document.get("stages", {}):
                self._check_stage_missing_from_source(stage, source_run, running_ids)
                continue
            self._check_source_stage(stage, source_root, source_document, running_ids)
            self._check_gold_argv(stage)

    def _check_source_stage(
        self,
        stage: Stage,
        source_root: Path,
        source_document: Mapping[str, Any],
        running: frozenset[str],
    ) -> tuple[Path, dict[str, Any], Path, dict[str, Any]]:
        """Refuse a source stage that may not be reused, or return its record.

        Return the source stage directory, its ``stage.json``, its output
        directory, and the output digest it recorded.
        """

        source_stage_dir = source_root / "stages" / stage.id
        source_stage = _reusable_source_stage(stage.id, source_stage_dir)
        source_output, expected = _verified_source_output(
            stage.id, source_stage_dir, source_stage
        )
        self._check_reusable_output(stage.id, source_output, source_document, running)
        return source_stage_dir, source_stage, source_output, expected

    def _check_stage_missing_from_source(
        self, stage: Stage, source_run: Path, running: frozenset[str]
    ) -> None:
        """Refuse a stage the source run predates when a running stage reads it.

        A stage that runs and reads the missing stage has no output to read;
        resuming from the missing stage itself supplies it.
        """

        readers = [
            reader.id
            for reader in self.config.stages
            if reader.id in running and stage.id in reader.reads
        ]
        if readers:
            raise RunRecordError(
                f"cannot reuse stage '{stage.id}': the source run predates it and "
                f"'{readers[0]}' reads it; use --from {stage.id} --reuse {source_run}"
            )

    def _skip_stage_missing_from_source(
        self,
        stage: Stage,
        source_run: Path,
        source_document: Mapping[str, Any],
        running: frozenset[str],
    ) -> None:
        """Leave a stage the source run predates not attempted, or refuse.

        See :meth:`_check_stage_missing_from_source`.
        """

        self._check_stage_missing_from_source(stage, source_run, running)
        self.ledger.notes.append(
            f"stage '{stage.id}' not attempted: source run predates {stage.id}"
        )

    def _reuse_stage(
        self,
        stage: Stage,
        source_root: Path,
        source_document: Mapping[str, Any],
        input_dirs: Mapping[str, Path],
        running: frozenset[str],
        absent: frozenset[str] | set[str] = frozenset(),
    ) -> Path:
        """Copy, verify, and record one source stage; return its new output."""

        source_stage_dir, source_stage, source_output, expected = (
            self._check_source_stage(stage, source_root, source_document, running)
        )

        destination_output = _stage_output_path(self.ledger, stage.id)
        _replace_tree(source_output, destination_output)
        if output_digest(destination_output) != expected:
            raise RunRecordError(
                f"cannot reuse stage '{stage.id}': copied output digest "
                "verification failed"
            )
        source_log = source_stage_dir / "log.txt"
        destination_log = self.ledger.stage_log_path(stage.id)
        if source_log.is_file():
            shutil.copy2(source_log, destination_log)
        source_items_dir = source_stage_dir / "items"
        destination_items_dir = destination_output.parent / "items"
        if source_items_dir.is_dir():
            _replace_tree(source_items_dir, destination_items_dir)
        reused_items = _reused_items(source_stage, destination_items_dir)

        destination_inputs = self._input_records(stage, input_dirs, absent)
        self._check_gold_argv(stage)
        source_owner_pin = self._source_owner_pin(source_document, stage.owner)
        source_reference = {
            "run_id": source_document.get("run_id"),
            "stage": stage.id,
            "source_status": source_stage.get("status"),
            "tree_sha256": expected["tree_sha256"],
            "owner_pin": source_owner_pin,
            "config_digest": source_document.get("config_digest"),
        }
        record = StageRecord(
            id=stage.id,
            owner=stage.owner,
            mode=stage.mode,
            status="reused",
            argv=tuple(source_stage.get("argv") or ()),
            cwd=str(source_stage.get("cwd") or self._cwd(stage)),
            output_digest=expected,
            inputs=destination_inputs,
            log_path=str(destination_log) if destination_log.exists() else None,
            reused_from=source_reference,
            subprocesses=list(source_stage.get("subprocesses") or []),
            items=reused_items,
        )
        self.ledger.record(record)
        return destination_output

    def _check_reusable_output(
        self,
        stage_id: str,
        output: Path,
        source_document: Mapping[str, Any],
        running: frozenset[str],
    ) -> None:
        """Raise when the check for ``stage_id`` refuses ``output``.

        A check applies only when its reader is among the ``running`` stages.
        """

        check = self.reuse_checks.get(stage_id)
        if check is None or check.reader not in running:
            return
        refusal = check.refuse(output)
        if refusal is not None:
            raise RunRecordError(
                f"cannot reuse stage '{stage_id}' from run "
                f"'{source_document.get('run_id')}': {refusal}"
            )

    @staticmethod
    def _source_owner_pin(
        source_document: Mapping[str, Any],
        owner: str,
    ) -> dict[str, Any] | None:
        """Return the source commit and dirty state for one stage owner."""

        pins = source_document.get("pins")
        if not isinstance(pins, Mapping):
            return None
        repositories = pins.get("repositories")
        if not isinstance(repositories, Mapping):
            return None
        source_pin = repositories.get(owner)
        if not isinstance(source_pin, Mapping):
            return None
        return {
            "commit": source_pin.get("commit"),
            "dirty": source_pin.get("dirty"),
        }

    def _execute_stage(
        self,
        stage: Stage,
        argv: tuple[str, ...],
        inputs: list[dict[str, Any]],
        *,
        fingerprint: str,
        loop_guard_override: bool,
    ) -> StageOutcome:
        output_dir = self.ledger.stage_output_dir(stage.id)
        log_path = self.ledger.stage_log_path(stage.id)
        coverage = self._coverage_document(stage)
        record = StageRecord(
            id=stage.id,
            owner=stage.owner,
            mode=stage.mode,
            status="running",
            argv=argv,
            cwd=str(self._cwd(stage)),
            inputs=inputs,
            log_path=str(log_path),
            fingerprint=fingerprint,
            loop_guard_override=loop_guard_override,
            runner_pid=os.getpid(),
            coverage=coverage,
        )
        self.ledger.record(record)
        started = time.monotonic()
        started_at = time.time()
        attempt = self._attempt_stage(stage, argv, inputs, log_path)
        self._check_pinned_inputs(stage, attempt, log_path)
        duration = max(0.0, time.monotonic() - started)
        digest = output_digest(output_dir)
        status = attempt.status()
        failure = attempt.failure
        exit_code = attempt.exit_code
        interrupted = attempt.interrupted
        signature = loop_guard_signature(
            status, failure, exit_code, attempt.failure_signature
        )
        subprocesses = attempt.subprocesses
        items = attempt.items
        if attempt.observations is not None:
            self.ledger.observations = attempt.observations
        record = StageRecord(
            id=stage.id,
            owner=stage.owner,
            mode=stage.mode,
            status=status,
            argv=argv,
            cwd=str(self._cwd(stage)),
            started_at=str(started_at),
            ended_at=str(time.time()),
            duration_s=duration,
            exit_code=exit_code,
            output_digest=digest,
            inputs=inputs,
            log_path=str(log_path),
            failure=failure,
            fingerprint=fingerprint,
            failure_signature=signature,
            loop_guard_override=loop_guard_override,
            subprocesses=subprocesses,
            items=items,
            coverage=coverage,
            warnings=attempt.warnings,
        )
        self.ledger.record(record)
        if interrupted is not None:
            raise interrupted
        return StageOutcome(
            stage_id=stage.id,
            status=status,
            argv=argv,
            log_path=str(log_path),
            failure=failure,
            output_digest=digest,
        )

    def _attempt_stage(
        self,
        stage: Stage,
        argv: tuple[str, ...],
        inputs: list[dict[str, Any]],
        log_path: Path,
    ) -> _StageAttempt:
        """Run one stage body and capture how it ended."""

        attempt = _StageAttempt()
        try:
            if stage.mode == "in_process":
                result = self._run_in_process(stage)
                self._apply_result(attempt, result, log_path)
            elif stage.foreach is not None:
                (
                    attempt.failure,
                    attempt.items,
                    attempt.failure_signature,
                    attempt.subprocesses,
                ) = self._run_foreach(stage, argv, inputs, log_path)
            else:
                attempt.exit_code, attempt.failure = self._run_subprocess(
                    stage,
                    argv,
                    log_path,
                )
                records = output_records(
                    stage.output_records, self.ledger.stage_output_dir(stage.id)
                )
                if records:
                    attempt.subprocesses = [{"output_records": records}]
                    if attempt.failure is not None:
                        attempt.failure["output_records"] = records
        except StageFailure as error:
            self._apply_result(attempt, error.result, log_path)
            if error.interrupted is not None:
                self._apply_interrupted(attempt, error.interrupted, log_path)
        except StageInterrupted as exc:
            self._apply_interrupted(attempt, exc, log_path)
        except Exception as exc:  # noqa: BLE001 - stage boundary
            failure = failure_from_exception(exc)
            self._apply_result(attempt, StageResult(failure=failure), log_path)
        return attempt

    def _check_pinned_inputs(
        self, stage: Stage, attempt: _StageAttempt, log_path: Path
    ) -> None:
        """Fail an attempt when a pinned input it names changed while it ran.

        A failure the stage reached on its own is kept under ``stage_failure``.
        """

        try:
            changed = changed_inputs(self.ledger, stage.id)
        except Exception as exc:  # noqa: BLE001 - the stage must end recorded
            changed = [{"reference": None, "error": f"{type(exc).__name__}: {exc}"}]
        if not changed:
            return
        detail = f"stage '{stage.id}' inputs changed while it ran: " + ", ".join(
            f"{item['reference']} ({item.get('path') or item['error']})"
            for item in changed
        )
        with log_path.open("a", encoding="utf-8") as log:
            log.write(detail + "\n")
        failure = self._failure(INPUT_CHANGED, detail, log_path)
        failure["changed_inputs"] = changed
        if attempt.failure is not None:
            failure["stage_failure"] = attempt.failure
        attempt.failure = failure
        attempt.failure_signature = {
            "kind": INPUT_CHANGED,
            "changed_inputs": [
                {
                    "reference": item["reference"],
                    "recorded_sha256": item.get("recorded_sha256"),
                    "current_sha256": item.get("current_sha256"),
                    "resolved": item.get("resolved"),
                }
                for item in changed
            ],
        }

    def _run_in_process(self, stage: Stage) -> StageResult:
        stage_runner = self.in_process.get(stage.id)
        if stage_runner is None:
            failure = Failure("missing_runner", self._missing_runner_detail(stage))
            return StageResult(failure=failure)
        return stage_runner.run(stage, self.ledger)

    def _apply_result(
        self, attempt: _StageAttempt, result: StageResult, log_path: Path
    ) -> None:
        attempt.subprocesses = [dict(item) for item in result.subprocesses]
        attempt.items = [dict(item) for item in result.items]
        attempt.observations = result.observations
        attempt.warnings = list(result.warnings)
        failure = result.failure
        if failure is None:
            return
        attempt.failure = {
            **self._failure(failure.kind, failure.detail, log_path),
            **failure.fields,
        }
        if failure.signature is not None:
            attempt.failure_signature = dict(failure.signature)

    def _apply_interrupted(
        self, attempt: _StageAttempt, exc: StageInterrupted, log_path: Path
    ) -> None:
        attempt.interrupted = exc
        failure = self._failure(
            "interrupted",
            f"orch received {exc.signal_name}; the stage child was stopped",
            log_path,
        )
        failure["signal"] = exc.signal_name
        attempt.failure = failure
        attempt.failure_signature = {
            "kind": "interrupted",
            "signal": exc.signal_name,
        }

    def _stage_fingerprint(
        self,
        stage: Stage,
        inputs: Sequence[Mapping[str, Any]],
    ) -> str:
        """Hash the immutable inputs that determine a stage attempt."""

        read_digests, bundle_digests = _input_digests(inputs)
        document = {
            "stage_id": stage.id,
            "argv_template": self._argv_template(stage),
            "stage_settings": stage.settings,
            "foreach": (
                stage.foreach.to_document() if stage.foreach is not None else None
            ),
            "read_tree_sha256": read_digests,
            "read_bundle_sha256": bundle_digests,
            "owner_repository": self._repository_state(stage.owner),
        }
        if stage.mode == "in_process":
            document.update(self._in_process_fingerprint(stage))
        reused = {
            str(item["directory"]): item["output_digest"]["tree_sha256"]
            for item in inputs
            if item.get("kind") == REUSED_OUTPUT_KIND
        }
        if reused:
            document["reused_output_sha256"] = reused
        # Stages without a model profile keep their earlier fingerprint form.
        profiles = self._profile_fingerprint(stage)
        if profiles:
            document["profiles"] = profiles
        canonical = json.dumps(
            document,
            ensure_ascii=True,
            sort_keys=True,
            separators=(",", ":"),
        ).encode("utf-8")
        return hashlib.sha256(canonical).hexdigest()

    def _in_process_fingerprint(self, stage: Stage) -> dict[str, Any]:
        """Return the fingerprint parts an in-process stage runner declares."""

        stage_runner = self.in_process.get(stage.id)
        if stage_runner is None:
            return {}
        return {
            **self._code_repository_fingerprint(stage_runner),
            **self._extra_inputs_fingerprint(stage_runner, stage),
        }

    def _code_repository_fingerprint(self, stage_runner: StageRunner) -> dict[str, Any]:
        # Only stages that run another repository's code declare this, so
        # fingerprints of every other stage keep their earlier form.
        code_repositories = stage_runner.fingerprint_repositories
        if not code_repositories:
            return {}
        # A configured tool the stage does not select cannot change its result,
        # so adding one leaves the fingerprints of runs that do not use it.
        selected = tuple(dict.fromkeys(getattr(stage_runner, "tools", ())))
        selected = selected or self.config.select_tools(())
        return {
            "code_repositories": {
                key: self._repository_state(key) for key in code_repositories
            },
            "tools": {
                key: {
                    "repository": self.config.tools[key].repository,
                    "revision": self.config.tools[key].revision,
                }
                for key in sorted(selected)
            },
        }

    @staticmethod
    def _extra_inputs_fingerprint(
        stage_runner: StageRunner, stage: Stage
    ) -> dict[str, Any]:
        # Stages that read files outside the run (score reads gold) declare
        # them here so a gold change makes an otherwise identical attempt new.
        try:
            extra_inputs = stage_runner.fingerprint_inputs(stage)
        except ConfigError as exc:
            # The stage run reports the same error as a config failure.
            return {"extra_inputs": {"error": str(exc)}}
        if extra_inputs is None:
            return {}
        return {"extra_inputs": extra_inputs}

    def _argv_template(self, stage: Stage) -> list[str]:
        return [
            *stage.argv,
            *(str(value) for value in self.extra_argv.get(stage.id, ())),
        ]

    def _check_profiles_files(self, stages: Sequence[Stage]) -> None:
        """Refuse the run when a stage it runs reads a missing profiles file.

        A subprocess stage's command passes its last profiles-file value, in
        argument order and as ``--flag VALUE`` or ``--flag=VALUE`` (the
        configured one, or a ``--stage-arg`` after it), to a component,
        which would otherwise fail on the missing file inside the stage. An
        in-process stage reads the files its runner resolves from its
        settings, as its profile fingerprint does. The configured default,
        ``config/model-profiles.yaml`` in the producer checkout, is a local
        file the producer does not track, so a clean checkout has none.
        """

        for stage in stages:
            for path in self._stage_profiles_files(stage):
                if path.is_file():
                    continue
                raise ConfigError(self._missing_profiles_detail(stage, path))

    def _missing_profiles_detail(self, stage: Stage, path: Path) -> str:
        template = path.with_name(f"{path.stem}.example{path.suffix}")
        create = f"create it from {template}, " if template.is_file() else "create it, "
        source = self.config.source.name
        if stage.mode == "in_process":
            where = f"the settings of stage '{stage.id}' in {source}"
        else:
            where = (
                f"the --profiles-file argument of stage '{stage.id}' in {source}, "
                f"or --stage-arg {stage.id}=--profiles-file --stage-arg "
                f"{stage.id}=<file>"
            )
        return (
            f"stage '{stage.id}' reads model profiles from {path}, which does "
            f"not exist; {create}or name another file in {where}"
        )

    def _stage_profiles_files(self, stage: Stage) -> tuple[Path, ...]:
        """Return the profiles files a stage reads, in role order.

        A value that cannot be resolved before the stage runs is left to the
        stage, as its profile fingerprint leaves it.
        """

        if stage.mode != "in_process":
            path = self._command_profiles_file(stage)
            return () if path is None else (path,)
        stage_runner = self.in_process.get(stage.id)
        if stage_runner is None:
            return ()
        try:
            selections = stage_runner.fingerprint_profiles(stage)
        except ConfigError:
            return ()
        paths = (Path(path).resolve() for _, path in selections.values())
        return tuple(dict.fromkeys(paths))

    def _command_profiles_file(self, stage: Stage) -> Path | None:
        """Return the profiles file a subprocess stage's command passes, if any.

        A value that cannot be resolved before the stage runs is left to the
        stage, as its profile fingerprint leaves it.
        """

        configured_file = argv_profiles_file(self._argv_template(stage))
        if configured_file is None:
            return None
        try:
            expanded = self._expanded_profiles_file(stage, configured_file)
        except ConfigError:
            return None
        return self._anchored_at_stage(stage, expanded).resolve()

    def _expanded_profiles_file(self, stage: Stage, configured_file: str) -> Path:
        """Expand the placeholders of a command's profiles-file value.

        Raises ``ConfigError`` when a placeholder cannot resolve.
        """

        value = stage.resolve_value(
            configured_file, self.config, use_case=self.use_case
        )
        return Path(value)

    def _anchored_at_stage(self, stage: Stage, path: Path) -> Path:
        """Join a relative path to the stage's working directory.

        Call this outside a ``ConfigError`` handler: only an unresolvable
        value is left to the stage, not a failing working-directory lookup.
        """

        return path if path.is_absolute() else self._cwd(stage) / path

    def _in_process_profile_fingerprint(self, stage: Stage) -> dict[str, Any]:
        stage_runner = self.in_process.get(stage.id)
        if stage_runner is None:
            return {}
        try:
            return profile_fingerprint(stage_runner.fingerprint_profiles(stage))
        except ConfigError as exc:
            return {"error": str(exc)}

    def _profile_fingerprint(self, stage: Stage) -> dict[str, Any]:
        """Return value-free digests of the model profiles a stage resolves."""

        if stage.mode == "in_process":
            return self._in_process_profile_fingerprint(stage)

        template = self._argv_template(stage)
        names = argv_profile_names(template)
        if not names:
            return {}
        configured_file = argv_profiles_file(template)
        if configured_file is None:
            return {
                flag: {"name": name, "entry_sha256": None, "status": "no_file"}
                for flag, name in sorted(names.items())
            }
        try:
            expanded = self._expanded_profiles_file(stage, configured_file)
        except ConfigError as exc:
            return {"error": str(exc)}
        resolved = self._anchored_at_stage(stage, expanded)
        return profile_fingerprint(
            {flag: (name, resolved) for flag, name in names.items()}
        )

    def _repository_state(self, key: str) -> dict[str, Any]:
        """Return a repository's commit, dirty flag, and dirty-diff digest."""

        pin = self.ledger.pins.repositories.get(key)
        dirty_diff_sha256 = None
        if pin is not None and pin.dirty:
            repository = self.config.repositories.get(key)
            if repository is not None:
                dirty_diff_sha256 = git_diff_sha256(repository.path)
        return {
            "commit": pin.commit if pin is not None else None,
            "dirty": pin.dirty if pin is not None else None,
            "dirty_diff_sha256": dirty_diff_sha256,
        }

    def _loop_guard_match(
        self,
        stage: Stage,
        fingerprint: str,
    ) -> tuple[tuple[str, ...], dict[str, Any]] | None:
        """Return two matching prior failures, if the guard should block."""

        grouped = self._failure_groups(stage, fingerprint)
        candidates = [
            (signature, tuple(run_ids))
            for signature, run_ids in grouped.values()
            if len(run_ids) >= 2
        ]
        if not candidates:
            return None
        signature, run_ids = min(candidates, key=lambda item: item[1])
        return run_ids, signature

    def _failure_groups(
        self, stage: Stage, fingerprint: str
    ) -> dict[str, tuple[dict[str, Any], list[str]]]:
        """Group earlier runs' failed attempts of this stage by failure signature."""

        runs_dir = self.ledger.path.parent
        grouped: dict[str, tuple[dict[str, Any], list[str]]] = {}
        for stage_path in sorted(runs_dir.glob("*/stages/*/stage.json")):
            found = self._earlier_stage_document(runs_dir, stage_path)
            if found is None:
                continue
            run_id, document = found
            if (
                document.get("id") != stage.id
                or document.get("status") not in LOOP_GUARD_STATUSES
                or document.get("fingerprint") != fingerprint
            ):
                continue
            signature = document.get("failure_signature")
            if not isinstance(signature, dict):
                continue
            key = json.dumps(signature, sort_keys=True, separators=(",", ":"))
            if key not in grouped:
                grouped[key] = (signature, [])
            grouped[key][1].append(run_id)
        return grouped

    def _earlier_stage_document(
        self, runs_dir: Path, stage_path: Path
    ) -> tuple[str, dict[str, Any]] | None:
        """Return ``(run_id, stage.json)`` for another non-legacy run."""

        try:
            relative = stage_path.relative_to(runs_dir)
        except ValueError:
            return None
        if "legacy" in relative.parts:
            return None
        run_id = relative.parts[0]
        if run_id == self.ledger.run_id or not stage_path.is_file():
            return None
        try:
            document = json.loads(stage_path.read_text(encoding="utf-8"))
        except (OSError, UnicodeError, json.JSONDecodeError):
            return None
        if not isinstance(document, dict):
            return None
        return run_id, document

    def _coverage_document(self, stage: Stage) -> dict[str, Any] | None:
        """Return the stage's coverage record, or None when it is not measured."""

        if self.coverage is None or not self.coverage.covers(stage.id):
            return None
        if self.ledger.persist:
            (self.ledger.stage_dir(stage.id) / COVERAGE_DIRNAME).mkdir(exist_ok=True)
        return self.coverage.document(stage.id, self._repository_state(stage.owner))

    def _run_subprocess(
        self,
        stage: Stage,
        argv: tuple[str, ...],
        log_path: Path,
    ) -> tuple[int | None, dict[str, Any] | None]:
        environment = self._stage_environment()
        environment["PATH"] = prepend_interpreter_bin(
            argv[0], environment.get("PATH", "")
        )
        launch_argv = argv
        if self.coverage is not None and self.coverage.covers(stage.id):
            launch_argv = self.coverage.argv(
                stage.id,
                argv,
                self.ledger.stage_dir(stage.id) / COVERAGE_DIRNAME,
            )
        try:
            with log_path.open("w", encoding="utf-8") as log:
                try:
                    exit_code = launch(
                        launch_argv,
                        cwd=self._cwd(stage),
                        env=environment,
                        log=log,
                        timeout=self.stage_timeout,
                    )
                except subprocess.TimeoutExpired:
                    return None, self._failure(
                        "timeout",
                        f"stage exceeded timeout of {self.stage_timeout:g}s",
                        log_path,
                    )
        except OSError as exc:
            return None, self._failure("spawn_error", str(exc), log_path)

        if exit_code:
            kind = stage.exit_kinds.get(exit_code)
            if kind is not None:
                return exit_code, self._failure(
                    kind,
                    f"{stage.owner} exited {exit_code}: {kind}",
                    log_path,
                    exit_code=exit_code,
                )
            return exit_code, self._failure(
                "exit_code",
                f"exit code {exit_code}",
                log_path,
                exit_code=exit_code,
            )
        return exit_code, None

    def _available_input_dirs(self, stage: Stage) -> dict[str, Path]:
        available: dict[str, Path] = {}
        for dependency in stage.reads:
            record = self.ledger.stage(dependency)
            if record.status == "not_planned":
                # The use case does not support the stage; the reader runs
                # without its output.
                continue
            if record.status not in READABLE_STATUSES:
                raise RunRecordError(
                    f"stage '{stage.id}' requires successful input '{dependency}'"
                )
            output = _stage_output_path(self.ledger, dependency)
            if not output.is_dir():
                raise RunRecordError(
                    f"stage '{stage.id}' input '{dependency}' output is missing"
                )
            if (
                record.output_digest is not None
                and output_digest(output) != record.output_digest
            ):
                raise RunRecordError(
                    f"stage '{stage.id}' input '{dependency}' output digest changed"
                )
            available[dependency] = output
        return available

    def _input_records(
        self,
        stage: Stage,
        input_dirs: Mapping[str, Path],
        absent: frozenset[str] | set[str] = frozenset(),
    ) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        for dependency in stage.reads:
            # A reused stage never saw a dependency its source run predates,
            # and no stage reads one this run does not plan.
            if (
                dependency in absent
                or self.ledger.stage(dependency).status == "not_planned"
            ):
                continue
            if dependency not in input_dirs:
                raise RunRecordError(
                    f"stage '{stage.id}' input '{dependency}' is unavailable"
                )
            source = self.ledger.stage(dependency)
            records.append(
                {
                    "stage": dependency,
                    "run_id": self.ledger.run_id,
                    "output_dir": str(input_dirs[dependency]),
                    "output_digest": source.output_digest,
                }
            )
        if self.use_case is not None:
            target_keys = stage.target_keys(self.extra_argv.get(stage.id, ()))
            target_files = self.use_case.files_for(
                target_keys, runtime_context=bool(stage.live_target_args)
            )
            copies = copied_sources(self.ledger)
            records.extend(
                _target_bundle_record(self.use_case, path, copies.get(path.resolve()))
                for path in target_files
            )
        return records

    def _argv(
        self,
        stage: Stage,
        input_dirs: Mapping[str, Path],
    ) -> tuple[str, ...]:
        if stage.mode == "in_process":
            stage_runner = self.in_process.get(stage.id)
            planned = (
                stage_runner.plan(stage, self.ledger)
                if stage_runner is not None
                else None
            )
            if planned is not None:
                return planned
            if stage.id == "discover":
                raise ConfigError("discover stage runner cannot resolve its commands")
        pinned = pinned_copies(self.ledger)
        argv = list(
            stage.resolve_argv(
                self.config,
                self.ledger.stage_output_dir(stage.id),
                input_dirs,
                self.use_case,
                pinned=pinned,
            )
        )
        for value in self.extra_argv.get(stage.id, ()):
            argv.append(
                stage.resolve_value(
                    str(value),
                    self.config,
                    output_dir=self.ledger.stage_output_dir(stage.id),
                    input_dirs=input_dirs,
                    use_case=self.use_case,
                    pinned=pinned,
                )
            )
        return tuple(argv)

    def _run_foreach(
        self,
        stage: Stage,
        argv_template: tuple[str, ...],
        inputs: Sequence[Mapping[str, Any]],
        stage_log_path: Path,
    ) -> tuple[
        dict[str, Any] | None,
        list[dict[str, Any]],
        dict[str, Any] | None,
        list[dict[str, Any]],
    ]:
        """Run one subprocess for every sorted item matched by a stage glob.

        A declared finalize command then runs once, whether or not items
        failed; it is recorded in the stage's subprocesses.
        """

        if stage.foreach is None:  # pragma: no cover - guarded by caller
            raise ConfigError(f"stage '{stage.id}' is not configured as foreach")

        input_dirs = {
            str(item["stage"]): Path(str(item["output_dir"]))
            for item in inputs
            if "stage" in item and "output_dir" in item
        }
        pattern = stage.resolve_foreach_glob(
            self.config,
            input_dirs=input_dirs,
            output_dir=self.ledger.stage_output_dir(stage.id),
            use_case=self.use_case,
        )
        matched = sorted(
            (Path(path).resolve() for path in glob(pattern) if Path(path).is_file()),
            key=lambda path: str(path),
        )
        unrunnable = self._foreach_input_failure(
            stage, matched, pattern, stage_log_path
        )
        if unrunnable is not None:
            return (*unrunnable, [])

        output_dir = self.ledger.stage_output_dir(stage.id)
        stage_log_path.write_text(
            "foreach template: " + json.dumps(list(argv_template)) + "\n",
            encoding="utf-8",
        )
        item_records, failures = self._run_foreach_items(
            stage, matched, output_dir, input_dirs, stage_log_path
        )
        finalize = self._run_finalize(stage, output_dir, input_dirs, item_records)
        failure, signature = self._foreach_outcome(
            stage, failures, item_records, finalize, stage_log_path
        )
        subprocesses = [finalize] if finalize is not None else []
        return failure, item_records, signature, subprocesses

    def _foreach_outcome(
        self,
        stage: Stage,
        failures: list[dict[str, Any]],
        item_records: list[dict[str, Any]],
        finalize: Mapping[str, Any] | None,
        stage_log_path: Path,
    ) -> tuple[dict[str, Any] | None, dict[str, Any] | None]:
        """Return the stage failure and signature from its items and finalize command.

        Item failures take precedence; a failed finalize command then only
        adds its exit code and log to them.
        """

        failed_finalize = (
            finalize if finalize is not None and finalize["exit_code"] != 0 else None
        )
        if failures:
            failure, _, signature = self._foreach_failure(
                stage, failures, item_records, stage_log_path
            )
            if failed_finalize is not None:
                failure["finalize"] = {
                    "exit_code": failed_finalize["exit_code"],
                    "log_path": failed_finalize["log_path"],
                }
            return failure, signature

        stage_log_path.write_text(
            f"foreach completed {len(item_records)} item(s)\n",
            encoding="utf-8",
        )
        if failed_finalize is None:
            return None, None
        return self._finalize_failure(stage, failed_finalize)

    def _finalize_failure(
        self, stage: Stage, finalize: Mapping[str, Any]
    ) -> tuple[dict[str, Any], dict[str, Any]]:
        """Return the failure and signature of a finalize command after good items."""

        exit_code = finalize["exit_code"]
        failure = self._failure(
            "finalize_failed",
            f"stage '{stage.id}' finalize command failed (exit_code={exit_code})",
            Path(finalize["log_path"]),
            exit_code=exit_code,
        )
        failure["log_path"] = finalize["log_path"]
        return failure, {"kind": "finalize_failed", "exit_code": exit_code}

    def _run_finalize(
        self,
        stage: Stage,
        output_dir: Path,
        input_dirs: Mapping[str, Path],
        item_records: list[dict[str, Any]],
    ) -> dict[str, Any] | None:
        """Run the stage's finalize command once; return its subprocess record."""

        if stage.foreach is None or not stage.foreach.finalize:
            return None
        argv = stage.resolve_finalize_argv(
            self.config,
            output_dir,
            input_dirs,
            self.use_case,
            pinned=pinned_copies(self.ledger),
        )
        self._check_gold_argv(stage, argv)
        log_path = self.ledger.stage_dir(stage.id) / FINALIZE_LOG
        record: dict[str, Any] = {
            "kind": "finalize",
            "argv": list(argv),
            "cwd": str(self._cwd(stage)),
            "exit_code": None,
            "log_path": str(log_path),
        }
        try:
            exit_code, _ = self._run_subprocess(stage, argv, log_path)
        except StageInterrupted as exc:
            record["interrupted"] = True
            raise StageFailure(
                StageResult(items=tuple(item_records), subprocesses=(record,)),
                interrupted=exc,
            ) from exc
        record["exit_code"] = exit_code
        return record

    def _foreach_input_failure(
        self,
        stage: Stage,
        matched: Sequence[Path],
        pattern: str,
        stage_log_path: Path,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]] | None:
        """Record and return the failure for an empty or incomplete item set."""

        if not matched:
            detail = (
                f"stage '{stage.id}' foreach matched no items for pattern: {pattern}"
            )
            stage_log_path.write_text(detail + "\n", encoding="utf-8")
            return (
                self._failure("no_items", detail, stage_log_path),
                [],
                {"kind": "no_items"},
            )

        missing = _missing_pair_stems(stage, matched)
        if missing:
            detail = (
                f"stage '{stage.id}' has incomplete handoffs; missing pair files "
                f"for: {', '.join(missing)}"
            )
            stage_log_path.write_text(detail + "\n", encoding="utf-8")
            failure = self._failure("incomplete_handoff", detail, stage_log_path)
            failure["missing_stems"] = missing
            return (
                failure,
                [],
                {"kind": "incomplete_handoff", "missing_stems": missing},
            )
        return None

    def _run_foreach_items(
        self,
        stage: Stage,
        matched: Sequence[Path],
        output_dir: Path,
        input_dirs: Mapping[str, Path],
        stage_log_path: Path,
    ) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        item_records: list[dict[str, Any]] = []
        failures: list[dict[str, Any]] = []
        for item in matched:
            skip = self.item_filters.get(stage.id, no_skip)(item)
            if skip is not None:
                item_record, line = _skipped_item(item, skip)
                item_records.append(item_record)
                with stage_log_path.open("a", encoding="utf-8") as log:
                    log.write(line)
                continue
            item_record, item_failed = self._run_foreach_item(
                stage, item, output_dir, input_dirs, item_records
            )
            item_records.append(item_record)
            if item_failed:
                failures.append(item_record)
        return item_records, failures

    def _run_foreach_item(
        self,
        stage: Stage,
        item: Path,
        output_dir: Path,
        input_dirs: Mapping[str, Path],
        item_records: list[dict[str, Any]],
    ) -> tuple[dict[str, Any], bool]:
        """Run one foreach item; return its record and whether it failed."""

        pinned = pinned_copies(self.ledger)
        item_argv = list(
            stage.resolve_argv(
                self.config,
                output_dir,
                input_dirs,
                self.use_case,
                item=item,
                pinned=pinned,
            )
        )
        for value in self.extra_argv.get(stage.id, ()):
            item_argv.append(
                stage.resolve_value(
                    str(value),
                    self.config,
                    output_dir=output_dir,
                    input_dirs=input_dirs,
                    use_case=self.use_case,
                    item=item,
                    pinned=pinned,
                )
            )
        item_id = item.stem
        item_log_path = self.ledger.stage_item_log_path(stage.id, item_id)
        item_log_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            exit_code, item_failure = self._run_subprocess(
                stage,
                tuple(item_argv),
                item_log_path,
            )
        except StageInterrupted as exc:
            item_records.append(
                {
                    "id": item_id,
                    "argv": item_argv,
                    "exit_code": None,
                    "interrupted": True,
                    "log_path": str(item_log_path),
                }
            )
            raise StageFailure(
                StageResult(items=tuple(item_records)), interrupted=exc
            ) from exc
        item_record = {
            "id": item_id,
            "argv": item_argv,
            "exit_code": exit_code,
            "log_path": str(item_log_path),
        }
        return item_record, item_failure is not None or exit_code != 0

    def _foreach_failure(
        self,
        stage: Stage,
        failures: list[dict[str, Any]],
        item_records: list[dict[str, Any]],
        stage_log_path: Path,
    ) -> tuple[dict[str, Any], list[dict[str, Any]], dict[str, Any]]:
        failures.sort(key=lambda item: str(item["id"]))
        failed_items = [
            {"id": str(item["id"]), "exit_code": item["exit_code"]} for item in failures
        ]
        failed_ids = [str(item["id"]) for item in failures]
        detail = f"stage '{stage.id}' failed for items: " + ", ".join(
            f"{item['id']} (exit_code={item['exit_code']})" for item in failed_items
        )
        stage_log_path.write_text(
            detail + "\n" + json.dumps(failed_items, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        failure = self._failure("item_failures", detail, stage_log_path)
        failure["failed_ids"] = failed_ids
        failure["failed_items"] = failed_items
        return (
            failure,
            item_records,
            {"kind": "item_failures", "failed_items": failed_items},
        )

    def _cwd(self, stage: Stage) -> Path:
        try:
            return self.config.repository(stage.owner).path
        except ConfigError:
            return self.ledger.path

    @staticmethod
    def _missing_runner_detail(stage: Stage) -> str:
        if stage.owner == "orch":
            return f"hub stage '{stage.id}' is not implemented yet"
        return f"no in-process runner is registered for '{stage.id}'"

    def _gold_bases(self, stage: Stage) -> tuple[Path, ...]:
        return (
            self.config.source.parent.resolve(),
            self.config.source.parent.parent.resolve(),
            self._cwd(stage).resolve(),
        )

    def _check_gold_argv(self, stage: Stage, argv: Sequence[str] | None = None) -> None:
        if stage.reads_gold:
            return
        gold = self.config.gold_dir.resolve()
        bases = self._gold_bases(stage)
        for value in argv or stage.argv:
            if value_reaches_gold(value, gold, bases):
                raise GoldLeakError(
                    f"stage '{stage.id}' cannot access the configured gold directory"
                )

    def _check_gold_commands(
        self, stage: Stage, argv: Sequence[str], input_dirs: Mapping[str, Path]
    ) -> None:
        """Reject a stage whose command or finalize command reaches gold."""

        self._check_gold_argv(stage, argv)
        if stage.foreach is not None and stage.foreach.finalize:
            self._check_gold_argv(
                stage,
                stage.resolve_finalize_argv(
                    self.config,
                    _stage_output_path(self.ledger, stage.id),
                    input_dirs,
                    self.use_case,
                ),
            )

    def _stage_environment(self) -> dict[str, str]:
        """Return the environment a stage receives: inherited, then overridden."""

        inherited = os.environ if self.inherited_env is None else self.inherited_env
        environment = dict(inherited)
        environment.update(self.env)
        return environment

    def _check_gold_environment(self, stage: Stage) -> None:
        """Reject an environment variable that names or resolves into gold.

        The error names the variable only: its value may be a secret.
        """

        if stage.reads_gold:
            return
        gold = self.config.gold_dir.resolve()
        bases = self._gold_bases(stage)
        environment = self._stage_environment()
        for name in sorted(environment):
            value = environment[name]
            if "\x00" in value:
                raise ConfigError(
                    f"environment variable {name} must not contain a NUL byte"
                )
            if value_reaches_gold(value, gold, bases):
                raise GoldLeakError(
                    f"stage '{stage.id}' cannot access the configured gold "
                    f"directory through environment variable {name}"
                )

    def _check_gold_inputs(
        self,
        stage: Stage,
        input_dirs: Mapping[str, Path],
    ) -> None:
        """Reject answer content in all inputs before a non-score stage runs."""

        if stage.reads_gold:
            return
        guard = self.gold_guard or GoldGuard.from_config(self.config)
        bundle_candidates: list[Path] = []
        supplied: tuple[Path, ...] = ()
        if self.use_case is not None:
            target_keys = stage.target_keys(self.extra_argv.get(stage.id, ()))
            # A stage reads the run's copy of a pinned file, so that is scanned.
            copies = copied_sources(self.ledger)
            bundle_candidates.extend(
                copies.get(path.resolve(), path)
                for path in self.use_case.files_for(
                    target_keys, runtime_context=bool(stage.live_target_args)
                )
            )
            supplied = self.use_case.used_files()
        # Checkout files the run copied are scanned too: the copy carries no
        # trace of where its bytes came from.
        bundle_candidates.extend(
            path
            for path in stage_copies(self.ledger, stage.id)
            if path not in bundle_candidates
        )
        stage_candidates: list[Path] = []
        for directory in input_dirs.values():
            if directory.is_dir():
                stage_candidates.extend(
                    path for path in directory.rglob("*") if path.is_file()
                )
        # Bundle files are the trusted root, so they get no allowance; upstream
        # outputs may repeat bundle content they were given.
        matches = (
            *guard.scan(bundle_candidates),
            *guard.scan(stage_candidates, supplied_inputs=supplied),
        )
        if matches:
            match = matches[0]
            raise GoldGuardError(match.detail(guard.gold_dir))

    def _record_blocked(
        self,
        stage: Stage,
        detail: str,
        *,
        kind: str,
        argv: Sequence[str] = (),
        inputs: list[dict[str, Any]] | None = None,
    ) -> StageOutcome:
        log_path = self.ledger.stage_log_path(stage.id)
        log_path.write_text(detail + "\n", encoding="utf-8")
        record = StageRecord(
            id=stage.id,
            owner=stage.owner,
            mode=stage.mode,
            status="blocked",
            argv=tuple(argv),
            cwd=str(self._cwd(stage)),
            inputs=inputs or [],
            log_path=str(log_path),
            failure=self._failure(kind, detail, log_path),
        )
        self.ledger.record(record)
        return StageOutcome(
            stage_id=stage.id,
            status="blocked",
            log_path=str(log_path),
            failure=record.failure,
        )

    @staticmethod
    def _failure(
        kind: str,
        detail: str,
        log_path: Path,
        *,
        exit_code: int | None = None,
    ) -> dict[str, Any]:
        failure: dict[str, Any] = {
            "kind": kind,
            "detail": detail,
            "last_log_lines": _tail(log_path),
        }
        if exit_code is not None:
            failure["exit_code"] = exit_code
        return failure


__all__ = [
    "DECLARED_TARGET",
    "DEFAULT_STAGE_TIMEOUT",
    "NO_GOLD_SET",
    "RunResult",
    "RunRunner",
    "StageOutcome",
]
