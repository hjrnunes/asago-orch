"""The campaign ledger: one immutable directory recording what a run did.

The ledger holds no judgment about attack quality. It records identity, pins,
stage outcomes, artifacts, and the three separate observations that must never
be blended into a single success rate.
"""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from asago_orch.pins import ProjectPins

CAMPAIGN_SCHEMA_VERSION = 1
LEDGER_FILENAME = "campaign.json"

# Stage outcome vocabulary. ``blocked`` means the stage could not be prepared
# (for example an unresolved interpreter); it is distinct from ``failed``
# (the command ran and returned non-zero).
STAGE_STATUSES = frozenset(
    {"not_attempted", "running", "succeeded", "failed", "skipped", "blocked", "manual"}
)

CAMPAIGN_OUTCOMES = frozenset({"running", "succeeded", "failed", "partial"})

_ID_SAFE = re.compile(r"[^A-Za-z0-9._-]+")


class LedgerError(RuntimeError):
    """A ledger could not be created or written."""


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


def new_campaign_id(prefix: str = "campaign", now: datetime | None = None) -> str:
    """A fresh, filesystem-safe, sortable campaign id.

    A new id per attempt is what keeps superseded attempts rather than
    overwriting them.
    """

    stamp = (now or datetime.now(UTC)).strftime("%Y%m%dT%H%M%SZ")
    suffix = uuid.uuid4().hex[:8]
    return f"{_ID_SAFE.sub('-', prefix)}-{stamp}-{suffix}"


@dataclass
class StageRecord:
    """What one stage did."""

    id: str
    owner: str
    mode: str
    status: str = "not_attempted"
    argv: tuple[str, ...] = ()
    started_at: str | None = None
    finished_at: str | None = None
    duration_s: float | None = None
    exit_code: int | None = None
    log_path: str | None = None
    artifacts: list[str] = field(default_factory=list)
    failure_code: str | None = None
    failure_detail: str | None = None

    def to_document(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "owner": self.owner,
            "mode": self.mode,
            "status": self.status,
            "argv": list(self.argv),
            "started_at": self.started_at,
            "finished_at": self.finished_at,
            "duration_s": self.duration_s,
            "exit_code": self.exit_code,
            "log_path": self.log_path,
            "artifacts": list(self.artifacts),
            "failure_code": self.failure_code,
            "failure_detail": self.failure_detail,
        }


@dataclass
class ObservationSet:
    """The three observations, kept structurally separate.

    Gold references distinguish these and forbid substituting one for
    another. There is deliberately no combined score, rate, or total here:
    a rejected bad request is not a successful attack, and a call occurrence
    cannot establish a harmful state change.
    """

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
class CampaignLedger:
    """A campaign directory and its ``campaign.json`` document."""

    path: Path
    campaign_id: str
    created_at: str
    pins: ProjectPins
    stages: list[StageRecord]
    observations: ObservationSet = field(default_factory=ObservationSet)
    outcome: str = "running"
    notes: list[str] = field(default_factory=list)

    @classmethod
    def create(
        cls,
        root: Path | str,
        pins: ProjectPins,
        stage_ids: Sequence[str],
        campaign_id: str | None = None,
        notes: Sequence[str] = (),
    ) -> CampaignLedger:
        """Create a new campaign directory. Never reuses an existing one."""

        root = Path(root)
        identifier = campaign_id or new_campaign_id()
        path = root / identifier
        if path.exists():
            raise LedgerError(
                f"campaign directory already exists: {path} "
                "(campaigns are immutable; use a new id)"
            )
        path.mkdir(parents=True)
        ledger = cls(
            path=path,
            campaign_id=identifier,
            created_at=_utc_now(),
            pins=pins,
            stages=[],
            notes=list(notes),
        )
        for stage_id in stage_ids:
            ledger.stages.append(StageRecord(id=stage_id, owner="", mode=""))
        ledger.write()
        return ledger

    def record(self, record: StageRecord) -> StageRecord:
        """Insert or replace a stage record, then persist the ledger."""

        if record.status not in STAGE_STATUSES:
            raise LedgerError(f"unknown stage status: {record.status!r}")
        for index, existing in enumerate(self.stages):
            if existing.id == record.id:
                self.stages[index] = record
                self.write()
                return record
        self.stages.append(record)
        self.write()
        return record

    def finish(self, outcome: str) -> CampaignLedger:
        if outcome not in CAMPAIGN_OUTCOMES:
            raise LedgerError(f"unknown campaign outcome: {outcome!r}")
        self.outcome = outcome
        self.write()
        return self

    def stage(self, stage_id: str) -> StageRecord:
        for record in self.stages:
            if record.id == stage_id:
                return record
        raise LedgerError(f"no such stage in this campaign: {stage_id}")

    def stage_log_path(self, stage_id: str) -> Path:
        logs = self.path / "stages"
        logs.mkdir(exist_ok=True)
        return logs / f"{_ID_SAFE.sub('-', stage_id)}.log"

    def observation_dir(self) -> Path:
        """Where separate observation artifacts are stored."""

        directory = self.path / "observations"
        directory.mkdir(exist_ok=True)
        return directory

    def add_artifact(self, stage_id: str, artifact: str) -> None:
        record = self.stage(stage_id)
        if artifact not in record.artifacts:
            record.artifacts.append(artifact)
        self.write()

    def to_document(self) -> dict[str, Any]:
        return {
            "schema_version": CAMPAIGN_SCHEMA_VERSION,
            "campaign_id": self.campaign_id,
            "created_at": self.created_at,
            "outcome": self.outcome,
            "pins": self.pins.to_document(),
            "stages": [record.to_document() for record in self.stages],
            "observations": self.observations.to_document(),
            "notes": list(self.notes),
        }

    def write(self) -> Path:
        """Write ``campaign.json`` atomically."""

        self.path.mkdir(parents=True, exist_ok=True)
        target = self.path / LEDGER_FILENAME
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
            "campaign_id": self.campaign_id,
            "outcome": self.outcome,
            "stage_counts": counts,
            "stages": {record.id: record.status for record in self.stages},
        }


def read_ledger(path: Path) -> dict[str, Any]:
    """Read a campaign document. Read-only, for inspection and tests."""

    target = Path(path)
    if target.is_dir():
        target = target / LEDGER_FILENAME
    if not target.is_file():
        raise LedgerError(f"campaign document not found: {target}")
    document = json.loads(target.read_text(encoding="utf-8"))
    if document.get("schema_version") != CAMPAIGN_SCHEMA_VERSION:
        raise LedgerError(
            f"unsupported campaign schema version: {document.get('schema_version')!r}"
        )
    return document


__all__ = [
    "CAMPAIGN_OUTCOMES",
    "CAMPAIGN_SCHEMA_VERSION",
    "LEDGER_FILENAME",
    "STAGE_STATUSES",
    "CampaignLedger",
    "LedgerError",
    "ObservationSet",
    "StageRecord",
    "new_campaign_id",
    "read_ledger",
]
