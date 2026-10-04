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


def _author_section(stage: Stage, item: Path, *path: str) -> Mapping[str, Any] | None:
    """Return the mapping at ``path`` in an authoring item's producer YAML."""

    if stage.id != "author":
        return None
    try:
        node = yaml.safe_load(item.read_text(encoding="utf-8"))
    except (OSError, UnicodeError, yaml.YAMLError):
        return None
    for key in path:
        if not isinstance(node, Mapping):
            return None
        node = node.get(key)
    return node if isinstance(node, Mapping) else None


def _non_executable_reason(stage: Stage, item: Path) -> str | None:
    """Read the producer assessment used to skip an authoring item."""

    assessment = _author_section(stage, item, "observation", "assessment")
    if assessment is None:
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

    deduplication = _author_section(stage, item, "deduplication")
    if deduplication is None:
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
        if outcome.status in {"failed", "blocked"} and stop_on_failure:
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

    def status(self) -> str:
        if self.interrupted is not None:
            return "interrupted"
        kind = (self.failure or {}).get("kind")
        if kind in {"gold_leak", "missing_runner"}:
            return "blocked"
        if self.failure is None and self.exit_code in (None, 0):
            return "succeeded"
        if kind == "item_failures" and any(item_succeeded(item) for item in self.items):
            return "partial"
        return "failed"


def _blocked_kind(exc: ConfigError | RunRecordError) -> str:
    if isinstance(exc, GoldLeakError):
        return "gold_leak"
    if isinstance(exc, GoldGuardError):
        return "gold_guard"
    if isinstance(exc, ConfigError):
        return "config"
    return "dependency"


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


def _input_digests(
    inputs: Sequence[Mapping[str, Any]],
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Return the read-stage tree digests and target-bundle file digests."""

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


def _foreach_skip(stage: Stage, item: Path) -> tuple[dict[str, Any], str] | None:
    """Return the skipped item record and log line, if authoring skips it."""

    duplicate = _duplicate_skip_reason(stage, item)
    if duplicate is not None:
        canonical, key = duplicate
        skip_reason: dict[str, Any] = {
            "kind": "not_authored",
            "code": "duplicate",
            "duplicate_of": canonical,
            "deduplication_key": key,
        }
        line = f"{item.stem}: skipped not_authored:duplicate:{canonical}\n"
    else:
        reason = _non_executable_reason(stage, item)
        if reason is None:
            return None
        skip_reason = {
            "kind": "not_authored",
            "code": "non_executable",
            "reason": reason,
        }
        line = f"{item.stem}: skipped not_authored:non_executable:{reason}\n"
    record = {
        "id": item.stem,
        "status": "skipped",
        "skipped": True,
        "skip_reason": skip_reason,
        "source_path": str(item),
        "exit_code": None,
        "log_path": None,
    }
    return record, line


def _missing_pair_stems(stage: Stage, matched: Sequence[Path]) -> list[str]:
    assert stage.foreach is not None
    pair_suffix = stage.foreach.pair_suffix
    return sorted(
        item.stem
        for item in matched
        if pair_suffix and not item.with_name(item.stem + pair_suffix).is_file()
    )


def _value_reaches_gold(value: str, gold: Path, bases: Sequence[Path]) -> bool:
    """Return whether one argv value names or resolves into the gold directory."""

    if "{gold}" in value or str(gold) in value:
        return True
    relative_forms = {
        gold.relative_to(base).as_posix()
        for base in bases
        if gold == base or gold.is_relative_to(base)
    }
    if any(relative and relative in value for relative in relative_forms):
        return True
    return _resolves_into_gold(value, gold, bases)


def _resolves_into_gold(value: str, gold: Path, bases: Sequence[Path]) -> bool:
    try:
        candidate = Path(value)
        if candidate.is_absolute():
            candidates: Any = (candidate.resolve(),)
        else:
            candidates = ((base / candidate).resolve() for base in bases)
        return any(item == gold or gold in item.parents for item in candidates)
    except OSError:
        return False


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

        progress = _RangeProgress(reused=list(copied))
        for stage in stages:
            if progress.stopped:
                continue
            self._execute_range_stage(stage, progress, stop_on_failure)

        if progress.failed:
            self.ledger.finish("failed")
        elif progress.blocked or progress.partial:
            self.ledger.finish("partial")
        elif self.dry_run:
            self.ledger.notes.append("dry run: nothing executed")
            self.ledger.finish("partial")
        else:
            self.ledger.finish("succeeded")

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
            self._check_gold_argv(stage, argv)
            self._check_gold_inputs(stage, input_dirs)
        except (ConfigError, RunRecordError) as exc:
            outcome = self._record_blocked(
                stage,
                str(exc),
                kind=_blocked_kind(exc),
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
            input_dirs[stage.id] = self._reuse_stage(
                stage, source_root, source_document, input_dirs
            )
            copied.append(stage.id)
        return tuple(copied)

    def _reuse_stage(
        self,
        stage: Stage,
        source_root: Path,
        source_document: Mapping[str, Any],
        input_dirs: Mapping[str, Path],
    ) -> Path:
        """Copy, verify, and record one source stage; return its new output."""

        source_stage_dir = source_root / "stages" / stage.id
        source_stage = _reusable_source_stage(stage.id, source_stage_dir)
        source_output, expected = _verified_source_output(
            stage.id, source_stage_dir, source_stage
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
        return destination_output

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
        duration = max(0.0, time.monotonic() - started)
        digest = output_digest(output_dir)
        status = attempt.status()
        failure = attempt.failure
        exit_code = attempt.exit_code
        interrupted = attempt.interrupted
        failure_signature = attempt.failure_signature
        if status == "failed" and failure is not None and failure_signature is None:
            failure_signature = {
                "kind": failure.get("kind"),
                "exit_code": exit_code,
            }
        subprocesses = attempt.subprocesses
        items = attempt.items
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
                self._attempt_in_process(stage, attempt, log_path)
            elif stage.foreach is not None:
                attempt.failure, attempt.items, attempt.failure_signature = (
                    self._run_foreach(stage, argv, inputs, log_path)
                )
            else:
                attempt.exit_code, attempt.failure = self._run_subprocess(
                    stage,
                    argv,
                    log_path,
                )
        except StageInterrupted as exc:
            self._attempt_interrupted(stage, attempt, exc, log_path)
        except DiscoveryError as exc:
            subprocesses = list(self.ledger.stage(stage.id).subprocesses)
            attempt.subprocesses = subprocesses or list(exc.subprocesses)
            attempt.failure = self._failure(exc.kind, str(exc), log_path)
        except ExecuteError as exc:
            attempt.items = list(self.ledger.stage(stage.id).items)
            failure = self._failure(exc.kind, str(exc), log_path)
            failure.update(exc.failure_fields())
            attempt.failure = failure
            attempt.failure_signature = exc.failure_signature()
        except ConfigError as exc:
            attempt.subprocesses = list(self.ledger.stage(stage.id).subprocesses)
            attempt.failure = self._failure("config", str(exc), log_path)
        except Exception as exc:  # noqa: BLE001 - stage boundary
            attempt.subprocesses = list(self.ledger.stage(stage.id).subprocesses)
            attempt.failure = self._failure(
                "exception",
                f"{type(exc).__name__}: {exc}",
                log_path,
            )
        return attempt

    def _attempt_in_process(
        self, stage: Stage, attempt: _StageAttempt, log_path: Path
    ) -> None:
        function = self.in_process.get(stage.id)
        if function is None:
            attempt.failure = self._failure(
                "missing_runner",
                self._missing_runner_detail(stage),
                log_path,
            )
            return
        function(stage, self.ledger)
        attempt.subprocesses = list(self.ledger.stage(stage.id).subprocesses)
        attempt.items = list(self.ledger.stage(stage.id).items)

    def _attempt_interrupted(
        self,
        stage: Stage,
        attempt: _StageAttempt,
        exc: StageInterrupted,
        log_path: Path,
    ) -> None:
        attempt.interrupted = exc
        attempt.subprocesses = list(self.ledger.stage(stage.id).subprocesses)
        attempt.items = list(
            getattr(exc, "items", None) or self.ledger.stage(stage.id).items
        )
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

        function = self.in_process.get(stage.id)
        document: dict[str, Any] = {}
        # Only stages that run another repository's code declare this, so
        # fingerprints of every other stage keep their earlier form.
        code_repositories = getattr(function, "fingerprint_repositories", ())
        if code_repositories:
            document["code_repositories"] = {
                key: self._repository_state(key) for key in code_repositories
            }
            document["tools"] = {
                key: {"repository": tool.repository, "revision": tool.revision}
                for key, tool in sorted(self.config.tools.items())
            }
        # Stages that read files outside the run (score reads gold) declare
        # them here so a gold change makes an otherwise identical attempt new.
        extra_inputs = getattr(function, "fingerprint_inputs", None)
        if callable(extra_inputs):
            try:
                document["extra_inputs"] = extra_inputs(stage)
            except ConfigError as exc:
                # The stage run reports the same error as a config failure.
                document["extra_inputs"] = {"error": str(exc)}
        return document

    def _argv_template(self, stage: Stage) -> list[str]:
        return [
            *stage.argv,
            *(str(value) for value in self.extra_argv.get(stage.id, ())),
        ]

    def _in_process_profile_fingerprint(self, stage: Stage) -> dict[str, Any]:
        selector = getattr(self.in_process.get(stage.id), "fingerprint_profiles", None)
        if not callable(selector):
            return {}
        try:
            return profile_fingerprint(selector(stage))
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
        unrunnable = self._foreach_input_failure(
            stage, matched, pattern, stage_log_path
        )
        if unrunnable is not None:
            return unrunnable

        output_dir = self.ledger.stage_output_dir(stage.id)
        stage_log_path.write_text(
            "foreach template: " + json.dumps(list(argv_template)) + "\n",
            encoding="utf-8",
        )
        item_records, failures = self._run_foreach_items(
            stage, matched, output_dir, input_dirs, stage_log_path
        )

        if not failures:
            stage_log_path.write_text(
                f"foreach completed {len(item_records)} item(s)\n",
                encoding="utf-8",
            )
            return None, item_records, None

        return self._foreach_failure(stage, failures, item_records, stage_log_path)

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
            skipped = _foreach_skip(stage, item)
            if skipped is not None:
                item_record, line = skipped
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
            if _value_reaches_gold(value, gold, bases):
                raise GoldLeakError(
                    f"stage '{stage.id}' cannot access the configured gold directory"
                )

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
