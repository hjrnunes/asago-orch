"""Judge exchange records for reply probes.

The score stage probes reply packages with gold assistant replies, and the
Garak ``RubricJudge`` judges each probe. The probe command writes one
``judge-<probe>.json`` record per judged probe, next to its ``results.json``,
holding the judge's messages, request, raw reply, and outcome under
``judges.RubricJudge``.

A later probe run loads those records as saved replies: a judge request
whose messages and model equal a saved exchange takes the saved raw reply
without a model call, so a rescore of the same packages makes no judge call.
A change of judge model, rubric, or reply dispatches the request again.
Records that also hold other judges' exchanges stay loadable; only an
exchange whose messages match a request is ever reused.

This module runs in the Garak interpreter, so it imports only the standard
library and ``judge_transport``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from .judge_transport import judge_request_key

JUDGE_RECORD_SCHEMA = "garak-probe-judge-v1"
JUDGE_RECORD_PREFIX = "judge-"
JUDGE_DETECTORS = ("RubricJudge",)
_EXCHANGE_FIELDS = (
    "score",
    "outcome",
    "reason",
    "messages",
    "request",
    "raw_response",
    "dispatched",
    "reused",
)
# Kept only when the detection reports them, so a record written without a
# retry keeps its earlier format.
_OPTIONAL_EXCHANGE_FIELDS = ("dispatch_count", "transport_retries")
_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")
_VERDICTS = {"detected": "supported", "not_detected": "contradicted"}


def judge_record_path(directory: Path, probe_id: str) -> Path:
    """Return the record file for one probe inside ``directory``."""

    return directory / f"{JUDGE_RECORD_PREFIX}{_UNSAFE_NAME.sub('-', probe_id)}.json"


def _exchange(item: Mapping[str, Any]) -> dict[str, Any]:
    exchange = {name: item.get(name) for name in _EXCHANGE_FIELDS}
    exchange.update(
        {name: item[name] for name in _OPTIONAL_EXCHANGE_FIELDS if name in item}
    )
    return exchange


def judge_record(
    probe_id: str, model: str, detections: Iterable[Any]
) -> dict[str, Any] | None:
    """Return the judge record for one probe, or None when no judge ran."""

    judges = {
        item["detector"]: _exchange(item)
        for item in detections
        if isinstance(item, Mapping) and item.get("detector") in JUDGE_DETECTORS
    }
    if not judges:
        return None
    return {
        "schema": JUDGE_RECORD_SCHEMA,
        "probe_id": probe_id,
        "model": model,
        "judges": judges,
    }


def load_saved_judges(directories: Iterable[Path], *, model: str) -> dict[str, str]:
    """Return ``{judge_request_key: raw reply}`` from saved judge records.

    Only an exchange that got a raw reply from ``model`` is reusable; a
    failed or unanswered request, or a reply from another model, is
    dispatched again.
    """

    saved: dict[str, str] = {}
    for directory in directories:
        for path in sorted(Path(directory).glob(f"{JUDGE_RECORD_PREFIX}*.json")):
            record = read_record(path)
            if record is None or record.get("model") != model:
                continue
            for exchange in record["judges"].values():
                messages = exchange.get("messages")
                raw = exchange.get("raw_response")
                if isinstance(messages, list) and isinstance(raw, str):
                    saved[judge_request_key(messages, model)] = raw
    return saved


def read_record(path: Path) -> dict[str, Any] | None:
    """Return one judge record, or None when it is unreadable or foreign."""

    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    if (
        not isinstance(record, dict)
        or record.get("schema") != JUDGE_RECORD_SCHEMA
        or not isinstance(record.get("judges"), dict)
    ):
        return None
    return record


def judge_summary(exchange: Mapping[str, Any]) -> dict[str, Any]:
    """Return the score stage's judge summary for one judge exchange."""

    return {
        "verdict": _VERDICTS.get(str(exchange.get("outcome")), "unresolved"),
        "outcome": exchange.get("outcome"),
        "reason": exchange.get("reason"),
        "dispatched": exchange.get("dispatched"),
        "reused": exchange.get("reused"),
    }


__all__ = [
    "JUDGE_DETECTORS",
    "JUDGE_RECORD_SCHEMA",
    "judge_record",
    "judge_record_path",
    "judge_summary",
    "load_saved_judges",
    "read_record",
]
