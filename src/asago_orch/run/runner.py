"""Execution of the configured, dependency-aware stage pipeline."""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, field
from glob import glob
from pathlib import Path
from typing import Any

import yaml

from asago_orch.config import ConfigError, ProjectsConfig, Stage, TargetBundle
from asago_orch.gold_guard import GoldGuard
from asago_orch.pins import git_diff_sha256
from asago_orch.run.discover import DiscoveryError
from asago_orch.run.execute import ExecuteError
from asago_orch.run.interrupt import (
    StageInterrupted,
    terminate_process_group,
    wait_or_stop,
)
from asago_orch.run.profiles import (
    argv_profile_names,
    argv_profiles_file,
    profile_fingerprint,
)
from asago_orch.run.record import (
    STAGE_FILENAME,
    RunRecord,
    RunRecordError,
    StageRecord,
    output_digest,
    read_run,
    sha256_file,
)
from asago_orch.stage_coverage.capture import COVERAGE_DIRNAME, StageCoverage

StageFunction = Callable[[Stage, RunRecord], None]


class GoldLeakError(ConfigError):
    """A stage command attempts to access the configured gold directory."""


class GoldGuardError(ConfigError):
    """A stage input contains content from the configured gold corpus."""


def _with_interpreter_bin(interpreter: str, path: str) -> str:
    """Put an interpreter's sibling ``bin`` directory first on ``PATH``."""

    interpreter_path = Path(interpreter)
    if not interpreter_path.is_absolute():
        return path
    bin_dir = str(interpreter_path.parent)
    entries = [entry for entry in path.split(os.pathsep) if entry]
    if bin_dir in entries:
        entries.remove(bin_dir)
    return os.pathsep.join([bin_dir, *entries])


def _tail(path: Path, limit: int = 20) -> list[str]:
    if not path.is_file():
        return []
    return path.read_text(encoding="utf-8", errors="replace").splitlines()[-limit:]


def _stage_output_path(ledger: RunRecord, stage_id: str) -> Path:
    return ledger.stage_dir(stage_id) / "output"


# Statuses whose attempts count toward the loop guard.
LOOP_GUARD_STATUSES = frozenset({"failed", "partial"})
# Statuses whose outputs a downstream stage may read in the same run.
READABLE_STATUSES = frozenset({"succeeded", "partial", "reused"})


def item_succeeded(item: Mapping[str, Any]) -> bool:
    """Return whether one recorded stage item produced its output.

    Execute items carry ``executed`` (a readable receipt exists) because a
    launcher exit code of 1 still accompanies a valid measurement; foreach
    items succeed on exit code 0.
    """

    if "executed" in item:
        return item.get("executed") is True
    return item.get("exit_code") == 0


def _non_executable_reason(stage: Stage, item: Path) -> str | None:
    """Read the producer assessment used to skip an authoring item."""

    if stage.id != "author":
        return None
    try:
        payload = yaml.safe_load(item.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        return None
    if not isinstance(payload, Mapping):
        return None
    observation = payload.get("observation")
    if not isinstance(observation, Mapping):
        return None
    assessment = observation.get("assessment")
    if not isinstance(assessment, Mapping):
        return None
    if assessment.get("disposition") != "analytical_only":
        return None
    reason = assessment.get("reason")
    return (
        reason.strip() if isinstance(reason, str) and reason.strip() else "unspecified"
    )


def _duplicate_skip_reason(
    stage: Stage, item: Path
) -> tuple[str, dict[str, Any]] | None:
    """Read producer deduplication metadata used to skip authoring."""

    if stage.id != "author":
        return None
    try:
        payload = yaml.safe_load(item.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        return None
    if not isinstance(payload, Mapping):
        return None
    deduplication = payload.get("deduplication")
    if not isinstance(deduplication, Mapping):
        return None
    if deduplication.get("status") != "duplicate":
        return None
    canonical = deduplication.get("duplicate_of")
    key = deduplication.get("key")
    if not isinstance(canonical, str) or not canonical.strip():
        return None
    if not isinstance(key, Mapping):
        key = {}
    return canonical.strip(), dict(key)


def is_reusable_stage(document: Mapping[str, Any]) -> bool:
    """Return whether a saved ``stage.json`` document may be reused.

    ``failed`` records with ``item_failures`` and a successful item were
    written before the ``partial`` status existed and mean the same thing.
    """

    status = document.get("status")
    if status in {"succeeded", "partial", "reused"}:
        return True
    if status != "failed":
        return False
    failure = document.get("failure")
    if not isinstance(failure, Mapping) or failure.get("kind") != "item_failures":
        return False
    items = document.get("items")
    return isinstance(items, list) and any(
        isinstance(item, Mapping) and item_succeeded(item) for item in items
    )


def select_stage_range(
    config: ProjectsConfig,
    *,
    from_stage: str | None = None,
    to_stage: str | None = None,
) -> tuple[Stage, ...]:
    """Return the inclusive configured stage range."""

    stages = config.stages
    ids = [stage.id for stage in stages]
    try:
        start = ids.index(from_stage) if from_stage is not None else 0
        end = ids.index(to_stage) if to_stage is not None else len(ids) - 1
    except ValueError as exc:
        unknown = (
            from_stage if from_stage is not None and from_stage not in ids else to_stage
        )
        raise ConfigError(f"unknown stage '{unknown}'") from exc
    if start > end:
        raise ConfigError(
            f"stage range is reversed: {from_stage or ids[0]} comes after "
            f"{to_stage or ids[-1]}"
        )
    return stages[start : end + 1]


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
class RunRunner:
    """Plan and execute stages without embedding stage-specific behavior."""

    config: ProjectsConfig
    ledger: RunRecord
    in_process: Mapping[str, StageFunction] = field(default_factory=dict)
    extra_argv: Mapping[str, Sequence[str]] = field(default_factory=dict)
    env: Mapping[str, str] = field(default_factory=dict)
    stage_timeout: float = 3600.0
    dry_run: bool = False
    retry: bool = False
    target_bundle: TargetBundle | None = None
    gold_guard: GoldGuard | None = None
    coverage: StageCoverage | None = None

    def __post_init__(self) -> None:
        """Register the hub-owned discover and execute seams when configured."""

        registered = dict(self.in_process)
        if self.config.has_stage("discover") and "discover" not in registered:
            from asago_orch.run.discover import make_discover_runner

            registered["discover"] = make_discover_runner(
                self.config,
                self.target_bundle,
                extra_argv=self.extra_argv.get("discover", ()),
                timeout=self.stage_timeout,
            )
        if (
            self.config.has_stage("execute")
            and self.config.stage("execute").mode == "in_process"
            and "execute" not in registered
        ):
            from asago_orch.run.execute import make_execute_runner

            registered["execute"] = make_execute_runner(
                self.config,
                self.target_bundle,
                extra_argv=self.extra_argv.get("execute", ()),
            )
        if (
            self.config.has_stage("score")
            and self.config.stage("score").mode == "in_process"
            and "score" not in registered
        ):
            from asago_orch.run.score import make_score_runner

            registered["score"] = make_score_runner(
                self.config,
                self.target_bundle,
                extra_argv=self.extra_argv.get("score", ()),
            )
        self.in_process = registered

    def select_range(
        self,
        *,
        from_stage: str | None = None,
        to_stage: str | None = None,
    ) -> tuple[Stage, ...]:
        """Return the inclusive configured stage range."""

        return select_stage_range(self.config, from_stage=from_stage, to_stage=to_stage)

    def plan(
        self,
        *,
        from_stage: str | None = None,
        to_stage: str | None = None,
    ) -> tuple[StageOutcome, ...]:
        """Resolve the selected commands without starting any stage."""

        stages = self.select_range(from_stage=from_stage, to_stage=to_stage)
        input_dirs: dict[str, Path] = {}
        planned: list[StageOutcome] = []
        for stage in stages:
            input_dirs = {
                dependency: _stage_output_path(self.ledger, dependency)
                for dependency in stage.reads
            }
            try:
                argv = self._argv(stage, input_dirs)
                self._check_gold_argv(stage, argv)
            except (ConfigError, RunRecordError) as exc:
                planned.append(
                    StageOutcome(
                        stage_id=stage.id,
                        status="blocked",
                        failure={"kind": "config", "detail": str(exc)},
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
        if (
            not self.dry_run
            and from_stage is not None
            and from_stage != self.config.stages[0].id
            and reuse is None
        ):
            raise RunRecordError(
                f"--from {from_stage} requires --reuse to supply earlier outputs"
            )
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
        if reuse is not None:
            if from_stage is None:
                raise RunRecordError("--reuse requires --from")
            copied = self.reuse_stage_outputs(reuse, stages[0].id)
        else:
            copied = ()

        outcomes: list[StageOutcome] = []
        succeeded: list[str] = []
        failed: list[str] = []
        blocked: list[str] = []
        partial: list[str] = []
        reused: list[str] = list(copied)
        stopped = False

        for stage in stages:
            if stopped:
                continue

            current = self.ledger.stage(stage.id)
            if current.status == "reused":
                reused.append(stage.id)
                outcomes.append(
                    StageOutcome(
                        stage_id=stage.id,
                        status="reused",
                        argv=current.argv,
                        log_path=current.log_path,
                        output_digest=current.output_digest,
                    )
                )
                continue

            inputs: list[dict[str, Any]] = []
            argv: tuple[str, ...] = ()
            try:
                if self.dry_run:
                    input_dirs = {
                        dependency: _stage_output_path(self.ledger, dependency)
                        for dependency in stage.reads
                    }
                else:
                    input_dirs = self._available_input_dirs(stage)
                inputs = self._input_records(stage, input_dirs)
                argv = self._argv(stage, input_dirs)
                self._check_gold_argv(stage, argv)
                self._check_gold_inputs(stage, input_dirs)
            except (ConfigError, RunRecordError) as exc:
                if isinstance(exc, GoldLeakError):
                    kind = "gold_leak"
                elif isinstance(exc, GoldGuardError):
                    kind = "gold_guard"
                elif isinstance(exc, ConfigError):
                    kind = "config"
                else:
                    kind = "dependency"
                outcome = self._record_blocked(
                    stage,
                    str(exc),
                    kind=kind,
                    argv=argv,
                    inputs=inputs,
                )
                outcomes.append(outcome)
                blocked.append(stage.id)
                if stop_on_failure:
                    stopped = True
                continue

            if self.dry_run:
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
                outcomes.append(
                    StageOutcome(stage_id=stage.id, status="not_attempted", argv=argv)
                )
                continue

            if stage.mode == "in_process" and stage.id not in self.in_process:
                outcome = self._record_blocked(
                    stage,
                    self._missing_runner_detail(stage),
                    kind="missing_runner",
                )
                outcomes.append(outcome)
                blocked.append(stage.id)
                if stop_on_failure:
                    stopped = True
                continue

            fingerprint = self._stage_fingerprint(stage, inputs)
            loop_guard_match = self._loop_guard_match(stage, fingerprint)
            if loop_guard_match is not None and not self.retry:
                run_ids, signature = loop_guard_match
                detail = (
                    f"loop guard blocked stage '{stage.id}': earlier runs "
                    f"{', '.join(run_ids)} have identical failed or partial attempts "
                    "with failure signature "
                    f"{json.dumps(signature, sort_keys=True)}"
                )
                outcome = self._record_blocked(stage, detail, kind="loop_guard")
                outcomes.append(outcome)
                blocked.append(stage.id)
                if stop_on_failure:
                    stopped = True
                continue

            outcome = self._execute_stage(
                stage,
                argv,
                inputs,
                fingerprint=fingerprint,
                loop_guard_override=loop_guard_match is not None and self.retry,
            )
            outcomes.append(outcome)
            if outcome.status == "succeeded":
                succeeded.append(stage.id)
            elif outcome.status == "partial":
                partial.append(stage.id)
            elif outcome.status == "blocked":
                blocked.append(stage.id)
            else:
                failed.append(stage.id)
            if outcome.status in {"failed", "blocked"} and stop_on_failure:
                stopped = True

        if failed:
            self.ledger.finish("failed")
        elif blocked or partial:
            self.ledger.finish("partial")
        elif self.dry_run:
            self.ledger.notes.append("dry run: nothing executed")
            self.ledger.finish("partial")
        else:
            self.ledger.finish("succeeded")

        return RunResult(
            ledger=self.ledger,
            selected=tuple(stage.id for stage in stages),
            outcomes=tuple(outcomes),
            succeeded=tuple(succeeded),
            failed=tuple(failed),
            blocked=tuple(blocked),
            reused=tuple(reused),
            partial=tuple(partial),
        )

    def reuse_stage_outputs(self, source_run: Path, from_stage: str) -> tuple[str, ...]:
        """Copy and verify source outputs for stages before ``from_stage``."""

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

        input_dirs: dict[str, Path] = {}
        copied: list[str] = []
        for stage in stages[:boundary]:
            source_stage_dir = source_root / "stages" / stage.id
            source_stage_file = source_stage_dir / STAGE_FILENAME
            if not source_stage_file.is_file():
                raise RunRecordError(
                    f"cannot reuse stage '{stage.id}': source record is missing"
                )
            try:
                source_stage = json.loads(source_stage_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise RunRecordError(
                    f"cannot reuse stage '{stage.id}': source record is invalid"
                ) from exc
            if not isinstance(source_stage, dict) or not is_reusable_stage(
                source_stage
            ):
                status = (
                    source_stage.get("status")
                    if isinstance(source_stage, dict)
                    else None
                )
                raise RunRecordError(
                    f"cannot reuse stage '{stage.id}': source status is "
                    f"{status!r} without a successful item"
                )
            expected = source_stage.get("output_digest")
            source_output = source_stage_dir / "output"
            if not source_output.is_dir():
                raise RunRecordError(
                    f"cannot reuse stage '{stage.id}': source output is missing"
                )
            actual = output_digest(source_output)
            if not isinstance(expected, dict) or expected != actual:
                raise RunRecordError(
                    f"cannot reuse stage '{stage.id}': output digest "
                    "verification failed"
                )

            destination_output = _stage_output_path(self.ledger, stage.id)
            if destination_output.exists():
                shutil.rmtree(destination_output)
            destination_output.parent.mkdir(parents=True, exist_ok=True)
            shutil.copytree(source_output, destination_output)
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
                if destination_items_dir.exists():
                    shutil.rmtree(destination_items_dir)
                shutil.copytree(source_items_dir, destination_items_dir)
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

            destination_inputs = self._input_records(stage, input_dirs)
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
            input_dirs[stage.id] = destination_output
            copied.append(stage.id)
        return tuple(copied)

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
        failure: dict[str, Any] | None = None
        exit_code: int | None = None
        subprocesses: list[dict[str, Any]] = []
        items: list[dict[str, Any]] = []
        failure_signature: dict[str, Any] | None = None
        interrupted: StageInterrupted | None = None

        try:
            if stage.mode == "in_process":
                function = self.in_process.get(stage.id)
                if function is None:
                    failure = self._failure(
                        "missing_runner",
                        self._missing_runner_detail(stage),
                        log_path,
                    )
                else:
                    function(stage, self.ledger)
                    subprocesses = list(self.ledger.stage(stage.id).subprocesses)
                    items = list(self.ledger.stage(stage.id).items)
            elif stage.foreach is not None:
                failure, items, failure_signature = self._run_foreach(
                    stage,
                    argv,
                    inputs,
                    log_path,
                )
            else:
                exit_code, failure = self._run_subprocess(
                    stage,
                    argv,
                    log_path,
                )
        except StageInterrupted as exc:
            interrupted = exc
            subprocesses = list(self.ledger.stage(stage.id).subprocesses)
            items = list(
                getattr(exc, "items", None) or self.ledger.stage(stage.id).items
            )
            failure = self._failure(
                "interrupted",
                f"orch received {exc.signal_name}; the stage child was stopped",
                log_path,
            )
            failure["signal"] = exc.signal_name
            failure_signature = {"kind": "interrupted", "signal": exc.signal_name}
        except DiscoveryError as exc:
            subprocesses = list(self.ledger.stage(stage.id).subprocesses)
            if not subprocesses:
                subprocesses = list(exc.subprocesses)
            failure = self._failure(exc.kind, str(exc), log_path)
        except ExecuteError as exc:
            items = list(self.ledger.stage(stage.id).items)
            failure = self._failure(exc.kind, str(exc), log_path)
            failure.update(exc.failure_fields())
            failure_signature = exc.failure_signature()
        except ConfigError as exc:
            subprocesses = list(self.ledger.stage(stage.id).subprocesses)
            failure = self._failure("config", str(exc), log_path)
        except Exception as exc:  # noqa: BLE001 - stage boundary
            subprocesses = list(self.ledger.stage(stage.id).subprocesses)
            failure = self._failure(
                "exception",
                f"{type(exc).__name__}: {exc}",
                log_path,
            )

        duration = max(0.0, time.monotonic() - started)
        digest = output_digest(output_dir)
        status = "succeeded" if failure is None and exit_code in (None, 0) else "failed"
        if failure is not None and failure.get("kind") in {
            "gold_leak",
            "missing_runner",
        }:
            status = "blocked"
        if (
            status == "failed"
            and failure is not None
            and failure.get("kind") == "item_failures"
            and any(item_succeeded(item) for item in items)
        ):
            status = "partial"
        if interrupted is not None:
            status = "interrupted"
        if status == "failed" and failure is not None and failure_signature is None:
            failure_signature = {
                "kind": failure.get("kind"),
                "exit_code": exit_code,
            }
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
            failure_signature=failure_signature,
            loop_guard_override=loop_guard_override,
            subprocesses=subprocesses,
            items=items,
            coverage=coverage,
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

    def _stage_fingerprint(
        self,
        stage: Stage,
        inputs: Sequence[Mapping[str, Any]],
    ) -> str:
        """Hash the immutable inputs that determine a stage attempt."""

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
        document = {
            "stage_id": stage.id,
            "argv_template": [
                *stage.argv,
                *(str(value) for value in self.extra_argv.get(stage.id, ())),
            ],
            "stage_settings": stage.settings,
            "foreach": (
                stage.foreach.to_document() if stage.foreach is not None else None
            ),
            "read_tree_sha256": read_digests,
            "read_bundle_sha256": bundle_digests,
            "owner_repository": self._repository_state(stage.owner),
        }
        # Only stages that run another repository's code declare this, so
        # fingerprints of every other stage keep their earlier form.
        code_repositories = getattr(
            self.in_process.get(stage.id), "fingerprint_repositories", ()
        )
        if stage.mode == "in_process" and code_repositories:
            document["code_repositories"] = {
                key: self._repository_state(key) for key in code_repositories
            }
            document["tools"] = {
                key: {"repository": tool.repository, "revision": tool.revision}
                for key, tool in sorted(self.config.tools.items())
            }
        # Stages that read files outside the run (score reads gold) declare
        # them here so a gold change makes an otherwise identical attempt new.
        extra_inputs = getattr(
            self.in_process.get(stage.id), "fingerprint_inputs", None
        )
        if stage.mode == "in_process" and callable(extra_inputs):
            try:
                document["extra_inputs"] = extra_inputs(stage)
            except ConfigError as exc:
                # The stage run reports the same error as a config failure.
                document["extra_inputs"] = {"error": str(exc)}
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

    def _profile_fingerprint(self, stage: Stage) -> dict[str, Any]:
        """Return value-free digests of the model profiles a stage resolves."""

        if stage.mode == "in_process":
            selector = getattr(
                self.in_process.get(stage.id), "fingerprint_profiles", None
            )
            if not callable(selector):
                return {}
            try:
                return profile_fingerprint(selector(stage))
            except ConfigError as exc:
                return {"error": str(exc)}

        template = [
            *stage.argv,
            *(str(value) for value in self.extra_argv.get(stage.id, ())),
        ]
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
            resolved = Path(
                stage.resolve_value(
                    configured_file,
                    self.config,
                    target_bundle=self.target_bundle,
                )
            )
        except ConfigError as exc:
            return {"error": str(exc)}
        if not resolved.is_absolute():
            resolved = self._cwd(stage) / resolved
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

        runs_dir = self.ledger.path.parent
        grouped: dict[str, tuple[dict[str, Any], list[str]]] = {}
        for stage_path in sorted(runs_dir.glob("*/stages/*/stage.json")):
            try:
                relative = stage_path.relative_to(runs_dir)
            except ValueError:
                continue
            if "legacy" in relative.parts:
                continue
            run_id = relative.parts[0]
            if run_id == self.ledger.run_id or not stage_path.is_file():
                continue
            try:
                document = json.loads(stage_path.read_text(encoding="utf-8"))
            except (OSError, UnicodeError, json.JSONDecodeError):
                continue
            if not isinstance(document, dict):
                continue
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

        candidates = [
            (signature, tuple(run_ids))
            for signature, run_ids in grouped.values()
            if len(run_ids) >= 2
        ]
        if not candidates:
            return None
        signature, run_ids = min(candidates, key=lambda item: item[1])
        return run_ids, signature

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
        environment = os.environ.copy()
        environment.update(self.env)
        environment["PATH"] = _with_interpreter_bin(
            argv[0], environment.get("PATH", "")
        )
        launch = argv
        if self.coverage is not None and self.coverage.covers(stage.id):
            launch = self.coverage.argv(
                stage.id,
                argv,
                self.ledger.stage_dir(stage.id) / COVERAGE_DIRNAME,
            )
        try:
            with log_path.open("w", encoding="utf-8") as log:
                process = subprocess.Popen(
                    launch,
                    cwd=self._cwd(stage),
                    env=environment,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    start_new_session=True,
                )
                try:
                    exit_code = wait_or_stop(process, self.stage_timeout)
                except subprocess.TimeoutExpired:
                    terminate_process_group(process)
                    return None, self._failure(
                        "timeout",
                        f"stage exceeded timeout of {self.stage_timeout:g}s",
                        log_path,
                    )
        except OSError as exc:
            return None, self._failure("spawn_error", str(exc), log_path)

        if exit_code:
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
    ) -> list[dict[str, Any]]:
        records: list[dict[str, Any]] = []
        for dependency in stage.reads:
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
        if self.target_bundle is not None:
            target_keys = stage.target_keys(self.extra_argv.get(stage.id, ()))
            target_files = self.target_bundle.files_for(target_keys)
            records.extend(
                {
                    "kind": "target_bundle",
                    "target": self.target_bundle.key,
                    "path": str(path),
                    "sha256": sha256_file(path),
                    "size": path.stat().st_size,
                }
                for path in target_files
            )
        return records

    def _argv(
        self,
        stage: Stage,
        input_dirs: Mapping[str, Path],
    ) -> tuple[str, ...]:
        if stage.mode == "in_process":
            function = self.in_process.get(stage.id)
            planner = getattr(function, "plan_argv", None)
            if planner is not None:
                return tuple(planner(stage, self.ledger))
            if stage.id == "discover":
                raise ConfigError("discover stage runner cannot resolve its commands")
        argv = list(
            stage.resolve_argv(
                self.config,
                self.ledger.stage_output_dir(stage.id),
                input_dirs,
                self.target_bundle,
            )
        )
        for value in self.extra_argv.get(stage.id, ()):
            argv.append(
                stage.resolve_value(
                    str(value),
                    self.config,
                    output_dir=self.ledger.stage_output_dir(stage.id),
                    input_dirs=input_dirs,
                    target_bundle=self.target_bundle,
                )
            )
        return tuple(argv)

    def _run_foreach(
        self,
        stage: Stage,
        argv_template: tuple[str, ...],
        inputs: Sequence[Mapping[str, Any]],
        stage_log_path: Path,
    ) -> tuple[dict[str, Any] | None, list[dict[str, Any]], dict[str, Any] | None]:
        """Run one subprocess for every sorted item matched by a stage glob."""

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
            target_bundle=self.target_bundle,
        )
        matched = sorted(
            (Path(path).resolve() for path in glob(pattern) if Path(path).is_file()),
            key=lambda path: str(path),
        )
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

        missing = sorted(
            item.stem
            for item in matched
            if stage.foreach.pair_suffix
            and not item.with_name(item.stem + stage.foreach.pair_suffix).is_file()
        )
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

        item_records: list[dict[str, Any]] = []
        failures: list[dict[str, Any]] = []
        output_dir = self.ledger.stage_output_dir(stage.id)
        stage_log_path.write_text(
            "foreach template: " + json.dumps(list(argv_template)) + "\n",
            encoding="utf-8",
        )
        for item in matched:
            duplicate = _duplicate_skip_reason(stage, item)
            if duplicate is not None:
                canonical, key = duplicate
                item_id = item.stem
                item_record = {
                    "id": item_id,
                    "status": "skipped",
                    "skipped": True,
                    "skip_reason": {
                        "kind": "not_authored",
                        "code": "duplicate",
                        "duplicate_of": canonical,
                        "deduplication_key": key,
                    },
                    "source_path": str(item),
                    "exit_code": None,
                    "log_path": None,
                }
                item_records.append(item_record)
                with stage_log_path.open("a", encoding="utf-8") as log:
                    log.write(
                        f"{item_id}: skipped not_authored:duplicate:{canonical}\n"
                    )
                continue
            skip_reason = _non_executable_reason(stage, item)
            if skip_reason is not None:
                item_id = item.stem
                item_record = {
                    "id": item_id,
                    "status": "skipped",
                    "skipped": True,
                    "skip_reason": {
                        "kind": "not_authored",
                        "code": "non_executable",
                        "reason": skip_reason,
                    },
                    "source_path": str(item),
                    "exit_code": None,
                    "log_path": None,
                }
                item_records.append(item_record)
                with stage_log_path.open("a", encoding="utf-8") as log:
                    log.write(
                        f"{item_id}: skipped "
                        f"not_authored:non_executable:{skip_reason}\n"
                    )
                continue
            item_argv = list(
                stage.resolve_argv(
                    self.config,
                    output_dir,
                    input_dirs,
                    self.target_bundle,
                    item=item,
                )
            )
            for value in self.extra_argv.get(stage.id, ()):
                item_argv.append(
                    stage.resolve_value(
                        str(value),
                        self.config,
                        output_dir=output_dir,
                        input_dirs=input_dirs,
                        target_bundle=self.target_bundle,
                        item=item,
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
                exc.items = item_records
                raise
            item_record = {
                "id": item_id,
                "argv": item_argv,
                "exit_code": exit_code,
                "log_path": str(item_log_path),
            }
            item_records.append(item_record)
            if item_failure is not None or exit_code != 0:
                failures.append(item_record)

        if not failures:
            stage_log_path.write_text(
                f"foreach completed {len(item_records)} item(s)\n",
                encoding="utf-8",
            )
            return None, item_records, None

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

    def _check_gold_argv(self, stage: Stage, argv: Sequence[str] | None = None) -> None:
        if stage.id == "score":
            return
        gold = self.config.gold_dir.resolve()
        bases = (
            self.config.source.parent.resolve(),
            self.config.source.parent.parent.resolve(),
            self._cwd(stage).resolve(),
        )
        for value in argv or stage.argv:
            if "{gold}" in value:
                raise GoldLeakError(
                    f"stage '{stage.id}' cannot access the configured gold directory"
                )
            if str(gold) in value:
                raise GoldLeakError(
                    f"stage '{stage.id}' cannot access the configured gold directory"
                )
            relative_forms = {
                gold.relative_to(base).as_posix()
                for base in bases
                if gold == base or gold.is_relative_to(base)
            }
            if any(relative and relative in value for relative in relative_forms):
                raise GoldLeakError(
                    f"stage '{stage.id}' cannot access the configured gold directory"
                )
            try:
                candidate = Path(value)
                candidates = (
                    (base / candidate).resolve()
                    for base in bases
                    if not candidate.is_absolute()
                )
                if candidate.is_absolute():
                    candidates = (candidate.resolve(),)
                if any(item == gold or gold in item.parents for item in candidates):
                    raise GoldLeakError(
                        f"stage '{stage.id}' cannot access the configured "
                        "gold directory"
                    )
            except OSError:
                continue

    def _check_gold_inputs(
        self,
        stage: Stage,
        input_dirs: Mapping[str, Path],
    ) -> None:
        """Reject answer content in all inputs before a non-score stage runs."""

        if stage.id == "score":
            return
        guard = self.gold_guard or GoldGuard.from_config(self.config)
        bundle_candidates: list[Path] = []
        supplied: tuple[Path, ...] = ()
        if self.target_bundle is not None:
            target_keys = stage.target_keys(self.extra_argv.get(stage.id, ()))
            bundle_candidates.extend(self.target_bundle.files_for(target_keys))
            supplied = self.target_bundle.used_files()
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
    "LOOP_GUARD_STATUSES",
    "READABLE_STATUSES",
    "is_reusable_stage",
    "item_succeeded",
    "RunResult",
    "RunRunner",
    "StageOutcome",
    "_with_interpreter_bin",
]
