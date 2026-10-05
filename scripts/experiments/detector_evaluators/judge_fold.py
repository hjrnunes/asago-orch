"""Fold reply-judge arm records (``RJ``, ``RJR``, ``IJ``, ``V5R``) back into outcomes.

A reply case takes its arm record's outcome as the package verdict: the judge
verdict passes straight through (supported -> detected, contradicted ->
not_detected, else inconclusive). A reply case without a record is an error.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

JUDGE_ARMS = ("RJ", "IJ", "V5R", "RJR")
CaseKey = tuple[str, str, str]
OUTCOME_VERDICTS = {"detected": "supported", "not_detected": "contradicted"}


class MissingJudgeRecord(LookupError):
    pass


def records_dir(output_root: Path, arm: str) -> Path:
    return output_root / "judge" / arm


def load_records(directory: Path) -> dict[CaseKey, dict[str, Any]]:
    records: dict[CaseKey, dict[str, Any]] = {}
    for path in sorted(directory.glob("*/*/*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        key = (record["unit"], record["scenario_id"], record["context"])
        if key in records:
            raise ValueError(f"duplicate judge record for {key}")
        records[key] = record
    return records


def lookup(records: Mapping[CaseKey, Mapping[str, Any]], key: CaseKey) -> Mapping:
    record = records.get(key)
    if record is None:
        raise MissingJudgeRecord(f"no judge record for reply case {key}")
    if record.get("outcome") not in ("detected", "not_detected", "inconclusive"):
        raise ValueError(f"{key}: unexpected outcome {record.get('outcome')!r}")
    return record


def row(records: Mapping[CaseKey, Mapping[str, Any]], key: CaseKey) -> dict:
    """Return the execution-replay row for one reply case."""

    record = lookup(records, key)
    return {
        "outcome": record["outcome"],
        "reason": record.get("reason"),
        "status": record.get("status"),
        "verdict": record.get("verdict"),
        "abstained": False,
    }


def probe_judge(record: Mapping[str, Any]) -> dict[str, Any]:
    """Return the score stage's judge summary for a reply probe."""

    return {
        "verdict": OUTCOME_VERDICTS.get(record["outcome"], "unresolved"),
        "reason": record.get("reason"),
        "dispatched": record.get("status") in ("answered", "failed"),
        "reused": False,
    }
