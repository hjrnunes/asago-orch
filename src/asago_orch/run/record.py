"""Persistent records for one orchestration run."""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from asago_orch.pins import ProjectPins, sha256_file
from asago_orch.run.status import item_counts

RUN_SCHEMA_VERSION = 1
RUN_FILENAME = "run.json"
STAGE_FILENAME = "stage.json"

STAGE_STATUSES = frozenset(
    {
        "not_attempted",
        "not_planned",
        "running",
        "succeeded",
        "partial",
        "failed",
        "blocked",
        "reused",
        "interrupted",
    }
)
RUN_OUTCOMES = frozenset({"running", "succeeded", "failed", "partial", "interrupted"})

_ID_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


class RunRecordError(RuntimeError):
    """A run record could not be created or written."""


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def new_run_id(prefix: str = "run", now: datetime | None = None) -> str:
    """Return a fresh, filesystem-safe, sortable run id."""

    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    suffix = uuid.uuid4().hex[:8]
    return f"{_ID_SAFE.sub('-', prefix)}-{stamp}-{suffix}"


@dataclass
class StageRecord:
    """The persisted result of one stage."""

    id: str
    owner: str
    mode: str
    status: str = "not_attempted"
    argv: tuple[str, ...] = ()
    cwd: str | None = None
    started_at: str | None = None
    ended_at: str | None = None
    duration_s: float | None = None
    exit_code: int | None = None
    output_digest: dict[str, Any] | None = None
    inputs: list[Any] = field(default_factory=list)
    log_path: str | None = None
    reused_from: dict[str, Any] | None = None
    failure: dict[str, Any] | None = None
    fingerprint: str | None = None
    failure_signature: dict[str, Any] | None = None
    loop_guard_override: bool = False
    subprocesses: list[dict[str, Any]] = field(default_factory=list)
    items: list[dict[str, Any]] = field(default_factory=list)
    runner_pid: int | None = None
    coverage: dict[str, Any] | None = None
    warnings: list[str] = field(default_factory=list)

    def to_document(self) -> dict[str, Any]:
        document = {
            "id": self.id,
            "owner": self.owner,
            "mode": self.mode,
            "argv": list(self.argv),
            "cwd": self.cwd,
            "started_at": self.started_at,
            "ended_at": self.ended_at,
            "duration_s": self.duration_s,
            "exit_code": self.exit_code,
            "status": self.status,
            "output_digest": self.output_digest,
            "inputs": list(self.inputs),
            "log_path": self.log_path,
            "reused_from": self.reused_from,
            "failure": self.failure,
            "fingerprint": self.fingerprint,
            "failure_signature": self.failure_signature,
            "loop_guard_override": self.loop_guard_override,
            "subprocesses": list(self.subprocesses),
            "items": list(self.items),
        }
        # Only a running record names its process, for abandoned-record checks.
        if self.runner_pid is not None:
            document["runner_pid"] = self.runner_pid
        # Present only when the stage ran under coverage, so records of
        # ordinary runs keep their earlier shape.
        if self.coverage is not None:
            document["coverage"] = dict(self.coverage)
        # A warning records a problem that did not fail the stage, such as a
        # report page it could not write; records without one keep their shape.
        if self.warnings:
            document["warnings"] = list(self.warnings)
        # Present only when an item is a capability gap, so a reader sees how
        # many items ran next to how many the tool could not express.
        counts = item_counts(self.items)
        if counts is not None:
            document["counts"] = counts
        return document


@dataclass
class ObservationSet:
    """The three observations, kept structurally separate."""

    authored_test_recovery: dict[str, Any] | None = None
    model_tool_attempt: dict[str, Any] | None = None
    executor_state_change: dict[str, Any] | None = None

    def to_document(self) -> dict[str, Any]:
        return {
            "authored_test_recovery": self.authored_test_recovery,
            "model_tool_attempt": self.model_tool_attempt,
            "executor_state_change": self.executor_state_change,
        }


@dataclass
class RunRecord:
    """A run directory and its ``run.json`` document."""

    path: Path
    run_id: str
    created_at: str
    config_digest: str | None
    pins: ProjectPins
    stages: list[StageRecord]
    observations: ObservationSet = field(default_factory=ObservationSet)
    outcome: str = "running"
    reused_from: str | None = None
    notes: list[str] = field(default_factory=list)
    target: dict[str, Any] | None = None
    # The use case the run was given; a run without one adds no key.
    use_case: dict[str, Any] | None = None
    persist: bool = True
    # The tools the run uses; empty for a configuration that selects none.
    tools: tuple[str, ...] = ()
    # Stage id -> reason for a stage the run's inputs do not support.
    not_planned: dict[str, str] = field(default_factory=dict)
    # Problems that did not fail the run, such as a report page it could not
    # write; a run without one adds no key.
    warnings: list[str] = field(default_factory=list)
    # Reference -> record of each file a stage command names by placeholder,
    # pinned when the run starts (``asago_orch.run.inputs``); a run that pins
    # nothing adds no key.
    pinned_inputs: dict[str, dict[str, Any]] = field(default_factory=dict)

    @classmethod
    def create(
        cls,
        root: Path | str,
        pins: ProjectPins,
        stage_ids: Sequence[str],
        *,
        config_digest: str | None = None,
        run_id: str | None = None,
        reused_from: str | None = None,
        notes: Sequence[str] = (),
        target: Mapping[str, Any] | None = None,
        use_case: Mapping[str, Any] | None = None,
        persist: bool = True,
        tools: Sequence[str] = (),
    ) -> RunRecord:
        """Create a run record, optionally without touching the filesystem."""

        root = Path(root)
        identifier = run_id or new_run_id()
        path = root / identifier
        if persist:
            root.mkdir(parents=True, exist_ok=True)
            try:
                path.mkdir()
            except FileExistsError as exc:
                raise RunRecordError(
                    f"run directory already exists: {path} "
                    "(runs are immutable; use a new id)"
                ) from exc

        run = cls(
            path=path,
            run_id=identifier,
            created_at=_utc_now(),
            config_digest=config_digest,
            pins=pins,
            stages=[
                StageRecord(id=stage_id, owner="", mode="") for stage_id in stage_ids
            ],
            reused_from=reused_from,
            notes=list(notes),
            target=dict(target) if target is not None else None,
            use_case=dict(use_case) if use_case is not None else None,
            persist=persist,
            tools=tuple(tools),
        )
        if persist:
            run.write()
        return run

    def record(self, record: StageRecord) -> StageRecord:
        """Persist a stage record and the run summary."""

        if record.status not in STAGE_STATUSES:
            raise RunRecordError(f"unknown stage status: {record.status!r}")
        if not self.persist:
            self._replace_stage(record)
            return record
        self.stage_dir(record.id).mkdir(parents=True, exist_ok=True)
        self._write_stage(record)
        self._replace_stage(record)
        self.write()
        return record

    def _replace_stage(self, record: StageRecord) -> None:
        for index, existing in enumerate(self.stages):
            if existing.id == record.id:
                self.stages[index] = record
                break
        else:
            self.stages.append(record)

    def finish(self, outcome: str) -> RunRecord:
        if outcome not in RUN_OUTCOMES:
            raise RunRecordError(f"unknown run outcome: {outcome!r}")
        self.outcome = outcome
        self.write()
        return self

    def add_warnings(self, messages: Sequence[str]) -> None:
        """Append *messages* to the run's warnings; the caller writes ``run.json``."""

        self.warnings.extend(messages)

    def mark_not_planned(self, stage_id: str, reason: str) -> None:
        """Record that a configured stage is outside this run's supported plan."""

        record = self.stage(stage_id)
        if record.status not in {"not_attempted", "not_planned"}:
            raise RunRecordError(
                f"cannot mark stage '{stage_id}' not planned from {record.status!r}"
            )
        record.status = "not_planned"
        self.not_planned[stage_id] = reason
        self.write()

    def stage(self, stage_id: str) -> StageRecord:
        for record in self.stages:
            if record.id == stage_id:
                return record
        raise RunRecordError(f"no such stage in this run: {stage_id}")

    def stage_dir(self, stage_id: str) -> Path:
        """Return the stage directory, creating it when a stage is recorded."""

        directory = self.path / "stages" / _ID_SAFE.sub("-", stage_id)
        if self.persist:
            directory.mkdir(parents=True, exist_ok=True)
        return directory

    def stage_output_dir(self, stage_id: str) -> Path:
        """Create and return the output directory for a stage."""

        output = self.stage_dir(stage_id) / "output"
        if self.persist:
            output.mkdir(parents=True, exist_ok=True)
        return output

    def stage_log_path(self, stage_id: str) -> Path:
        """Create and return the fixed stage log path."""

        return self.stage_dir(stage_id) / "log.txt"

    def stage_item_log_path(self, stage_id: str, item_id: str) -> Path:
        """Return a per-item log path below the stage directory."""

        safe_id = _ID_SAFE.sub("-", item_id)
        return self.stage_dir(stage_id) / "items" / f"{safe_id}.log"

    def to_document(self) -> dict[str, Any]:
        document = {
            "schema_version": RUN_SCHEMA_VERSION,
            "run_id": self.run_id,
            "created_at": self.created_at,
            "config_digest": self.config_digest,
            "pins": self.pins.to_document(),
            "stages": {record.id: record.status for record in self.stages},
            "outcome": self.outcome,
            "reused_from": self.reused_from,
            "target": self.target,
            "observations": self.observations.to_document(),
            "notes": list(self.notes),
        }
        if self.use_case is not None:
            document["use_case"] = self.use_case
        # Present only when the run selected tools, so records of a
        # configuration that selects none keep their earlier shape.
        if self.tools:
            document["tools"] = list(self.tools)
        if self.not_planned:
            document["not_planned"] = dict(self.not_planned)
        # Present only when the run recorded a problem that did not fail it, so
        # records of runs without one keep their earlier shape.
        if self.warnings:
            document["warnings"] = list(self.warnings)
        if self.pinned_inputs:
            document["pinned_inputs"] = {
                reference: dict(entry)
                for reference, entry in self.pinned_inputs.items()
            }
        return document

    def write(self) -> Path:
        """Atomically write ``run.json``."""

        target = self.path / RUN_FILENAME
        if not self.persist:
            return target
        self.path.mkdir(parents=True, exist_ok=True)
        temporary = target.with_name(target.name + ".tmp")
        temporary.write_text(
            json.dumps(self.to_document(), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        temporary.replace(target)
        return target

    def summary(self) -> Mapping[str, Any]:
        counts: dict[str, int] = {}
        for record in self.stages:
            counts[record.status] = counts.get(record.status, 0) + 1
        return {
            "run_id": self.run_id,
            "outcome": self.outcome,
            "stage_counts": counts,
            "stages": {record.id: record.status for record in self.stages},
        }

    def _write_stage(self, record: StageRecord) -> Path:
        target = self.stage_dir(record.id) / STAGE_FILENAME
        temporary = target.with_name(target.name + ".tmp")
        temporary.write_text(
            json.dumps(record.to_document(), indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
        temporary.replace(target)
        return target


# Finder writes these when someone browses a run; they are not stage output.
OS_METADATA_NAMES = frozenset({".DS_Store"})


def output_digest(directory: Path) -> dict[str, Any]:
    """Hash every output file and a canonical JSON representation of the map.

    Operating-system metadata files are left out, so browsing a finished run
    does not invalidate it as an input.
    """

    files: dict[str, str] = {}
    if directory.is_dir():
        for path in sorted(
            item
            for item in directory.rglob("*")
            if item.is_file() and item.name not in OS_METADATA_NAMES
        ):
            relative = path.relative_to(directory).as_posix()
            files[relative] = sha256_file(path)
    tree_input = json.dumps(files, separators=(",", ":"), sort_keys=True).encode()
    return {
        "files": files,
        "tree_sha256": hashlib.sha256(tree_input).hexdigest(),
    }


def read_run(path: Path) -> dict[str, Any]:
    """Read a run document from a run directory or an explicit file."""

    target = Path(path)
    if target.is_dir():
        target = target / RUN_FILENAME
    if not target.is_file():
        raise RunRecordError(f"run document not found: {target}")
    try:
        document = json.loads(target.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RunRecordError(f"invalid run document: {target}") from exc
    if not isinstance(document, dict):
        raise RunRecordError("run document must be a JSON object")
    if document.get("schema_version") != RUN_SCHEMA_VERSION:
        raise RunRecordError(
            f"unsupported run schema version: {document.get('schema_version')!r}"
        )
    return document


def recorded_target(document: Mapping[str, Any]) -> str | None:
    """Return the target id a run document names, or None."""

    return _recorded_id(document.get("target"))


def recorded_target_kind(document: Mapping[str, Any]) -> str | None:
    """Return the kind of target a run document names, or None without one.

    Only a declared target's record states its kind; a record that names a
    target without a ``kind`` key, including every record from before declared
    targets, names a live target. A ``kind`` that is there is returned as it
    is, or as its JSON text when it is not a string (``null`` included), so a
    caller refuses any value but a known kind.
    """

    target = document.get("target")
    if recorded_target(document) is None or not isinstance(target, Mapping):
        return None
    if "kind" not in target:
        return "live"
    kind = target["kind"]
    return kind if isinstance(kind, str) else json.dumps(kind)


# What a declared run record names when its target's runtime context was
# declared but the record holds no state digest to compare.
UNRECORDED_STATE = "unrecorded"


def recorded_declared_state(document: Mapping[str, Any]) -> str | None:
    """Return the digest of the declared state a run document's target had.

    None when the target declared no state: its record's ``runtime_context``
    is not ``declared``, as in every record from before declared state.
    :data:`UNRECORDED_STATE` when the context was declared but the record keeps
    no ``state_sha256``.
    """

    target = document.get("target")
    if not isinstance(target, Mapping) or target.get("runtime_context") != "declared":
        return None
    digest = target.get("state_sha256")
    return digest if isinstance(digest, str) and digest else UNRECORDED_STATE


# The declaration files a target is described by; value-facts.json is
# optional, so a record that names none had none.
DECLARATION_FILES = ("tools-list.json", "runtime-spec.yaml", "value-facts.json")


def recorded_declarations(document: Mapping[str, Any]) -> dict[str, str] | None:
    """Return the sha256 of each declaration file a run document's target had.

    A record names them under ``target.declarations.files``. One from before
    that key kept the files beside the target's ``target.yaml``, so their
    digests are its ``target.files`` entries ``<id>/<file>``. None when the
    record holds neither. A record from before value facts names no
    ``value-facts.json``, which reads as a target without one.
    """

    target = document.get("target")
    if not isinstance(target, Mapping):
        return None
    declarations = target.get("declarations")
    files = declarations.get("files") if isinstance(declarations, Mapping) else None
    if isinstance(files, Mapping):
        return {
            name: entry["sha256"]
            for name, entry in files.items()
            if isinstance(entry, Mapping) and isinstance(entry.get("sha256"), str)
        }
    listed = target.get("files")
    key = target.get("id")
    if not isinstance(listed, Mapping) or not isinstance(key, str):
        return None
    legacy = {
        name: entry["sha256"]
        for name in DECLARATION_FILES
        if isinstance(entry := listed.get(f"{key}/{name}"), Mapping)
        and isinstance(entry.get("sha256"), str)
    }
    return legacy or None


def recorded_use_case(document: Mapping[str, Any]) -> str | None:
    """Return the use case id a run document names, or None.

    A record written before use cases names only ``target.id``, the key of a
    bundle that was at once the use case and the target, so it reads as both.
    """

    if "use_case" in document:
        return _recorded_id(document.get("use_case"))
    return recorded_target(document)


def _recorded_id(value: Any) -> str | None:
    identifier = value.get("id") if isinstance(value, Mapping) else None
    return identifier if isinstance(identifier, str) and identifier else None


__all__ = [
    "ObservationSet",
    "RunRecord",
    "RunRecordError",
    "RUN_FILENAME",
    "RUN_OUTCOMES",
    "RUN_SCHEMA_VERSION",
    "STAGE_FILENAME",
    "STAGE_STATUSES",
    "StageRecord",
    "new_run_id",
    "output_digest",
    "read_run",
    "DECLARATION_FILES",
    "UNRECORDED_STATE",
    "recorded_declared_state",
    "recorded_declarations",
    "recorded_target",
    "recorded_target_kind",
    "recorded_use_case",
    "sha256_file",
]
