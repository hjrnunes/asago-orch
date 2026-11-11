"""Judge exchange records for reply probes.

The score stage probes reply packages with gold assistant replies, and the
Garak ``RubricJudge`` judges each probe. The probe command writes one
``judge-<probe>.json`` record per judged probe, next to its ``results.json``,
holding the judge's identity (model and prompt version), messages, request,
raw reply, and outcome under ``judges.RubricJudge``.

A later probe run loads those records as saved replies: a judge request
whose messages, model and prompt version equal a saved exchange's takes the
saved raw reply without a model call, so a rescore of the same packages makes
no judge call. The reuse is an identity check, not a key match: a record
written before the records named their prompt version is never reused, and a
request whose saved exchanges disagree on the raw reply is refused and
dispatched again — the deliberate re-judge. A refused reuse is named in the
new record's exchange under ``reuse_refused`` (``identity-missing``,
``model-mismatch``, ``prompt-version-mismatch``, ``conflicting-replies``).
A change of judge model, prompt version, rubric, or reply dispatches the
request again. Records that also hold other judges' exchanges stay loadable;
only a ``RubricJudge`` exchange whose messages match a request is ever
reused, and a record whose model is missing or empty is no identity for
anyone, not even a run that asks for the model named ``None``.

This module runs in the Garak interpreter, so it imports only the standard
library and ``judge_transport``.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .judge_transport import judge_request_key

JUDGE_RECORD_SCHEMA = "garak-probe-judge-v1"
JUDGE_RECORD_PREFIX = "judge-"
JUDGE_DETECTORS = ("RubricJudge",)
# The refusal reasons a saved exchange can carry, one per identity rule.
IDENTITY_MISSING = "identity-missing"
MODEL_MISMATCH = "model-mismatch"
PROMPT_VERSION_MISMATCH = "prompt-version-mismatch"
CONFLICTING_REPLIES = "conflicting-replies"
_EXCHANGE_FIELDS = (
    "score",
    "outcome",
    "reason",
    "messages",
    "request",
    "raw_response",
    "prompt_version",
    "dispatched",
    "reused",
)
# Kept only when the detection reports them, so a record written without a
# retry or a refusal keeps its earlier format.
_OPTIONAL_EXCHANGE_FIELDS = (
    "dispatch_count",
    "transport_retries",
    "reuse_refused",
)
_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9._-]+")
_VERDICTS = {"detected": "supported", "not_detected": "contradicted"}


@dataclass(frozen=True)
class SavedJudges(Mapping[str, str]):
    """The reusable replies of a ``--judge-reuse`` load, and its refusals.

    ``replies`` maps ``judge_request_key`` to a saved raw reply every saved
    exchange of that key agrees on; ``refused`` maps a key the run asked for
    but may not reuse to the reason. A request without a usable saved reply
    is dispatched to the judge: that is the deliberate re-judge. The
    structure reads as its replies, so a consumer that treats it as the
    plain mapping the reuse used to be keeps working.
    """

    replies: dict[str, str] = field(default_factory=dict)
    refused: dict[str, str] = field(default_factory=dict)

    def __getitem__(self, key: str) -> str:
        return self.replies[key]

    def __iter__(self) -> Iterator[str]:
        return iter(self.replies)

    def __len__(self) -> int:
        return len(self.replies)

    def reply_for(self, key: str) -> str | None:
        """Return the reusable reply of ``key``, or None when there is none."""

        return self.replies.get(key)

    def refusal_for(self, key: str) -> str | None:
        """Return why ``key`` may not reuse its saved reply, or None."""

        return self.refused.get(key)


def judge_record_path(directory: Path, probe_id: str) -> Path:
    """Return the record file for one probe inside ``directory``."""

    return directory / f"{JUDGE_RECORD_PREFIX}{_UNSAFE_NAME.sub('-', probe_id)}.json"


def _exchange(item: Mapping[str, Any]) -> dict[str, Any]:
    exchange = {name: item.get(name) for name in _EXCHANGE_FIELDS}
    exchange.update(
        {name: item[name] for name in _OPTIONAL_EXCHANGE_FIELDS if name in item}
    )
    # The prompt version the detection writes lives in its result note,
    # beside the request and the raw reply; the record keeps it at the
    # exchange level so a later reuse can check the judge's identity.
    if exchange["prompt_version"] is None:
        results = item.get("results")
        if isinstance(results, Mapping):
            exchange["prompt_version"] = results.get("prompt_version")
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


def load_saved_judges(
    directories: Iterable[Path], *, model: str, prompt_version: str
) -> SavedJudges:
    """Return the saved exchanges a run of ``model`` and ``prompt_version`` may reuse.

    Only an exchange whose record carries that same identity, and that got a
    raw reply, is a candidate. The candidates of one request key must agree
    on the raw reply; when they disagree the key is refused, never settled
    by the first or the last of them. A key that settled on an agreeing
    reply has no refusal, even when one of its saved exchanges carried the
    wrong identity: the load answers from the right ones.
    """

    candidates: dict[str, list[str]] = {}
    refusals: dict[str, str] = {}
    for directory in directories:
        for path in sorted(Path(directory).glob(f"{JUDGE_RECORD_PREFIX}*.json")):
            record = read_record(path)
            if record is None:
                continue
            for name, exchange in record["judges"].items():
                if name not in JUDGE_DETECTORS:
                    # Another judge's exchange is not a RubricJudge reply;
                    # the record stays loadable and names no candidate.
                    continue
                _collect(
                    exchange,
                    asked_model=model,
                    model=record.get("model"),
                    prompt_version=prompt_version,
                    candidates=candidates,
                    refusals=refusals,
                )
    replies: dict[str, str] = {}
    for key, replies_of_key in candidates.items():
        if len(set(replies_of_key)) == 1:
            replies[key] = replies_of_key[0]
        else:
            refusals[key] = CONFLICTING_REPLIES
    # A key the load settled on an agreeing reply has no refusal to name,
    # even when one of its saved exchanges carried the wrong identity.
    for key in replies:
        refusals.pop(key, None)
    return SavedJudges(replies=replies, refused=refusals)


def _collect(
    exchange: Mapping[str, Any],
    *,
    asked_model: str,
    model: Any,
    prompt_version: str,
    candidates: dict[str, list[str]],
    refusals: dict[str, str],
) -> None:
    """Add one saved exchange to its key's candidates, or refuse its key."""

    messages = exchange.get("messages")
    if not isinstance(messages, list):
        return
    key = judge_request_key(messages, asked_model)
    problem = _identity_problem(
        exchange, asked_model=asked_model, model=model, prompt_version=prompt_version
    )
    if problem is not None:
        # A sole candidate with a wrong or missing identity refuses its key;
        # a key with no right candidate refuses on its first wrong one.
        refusals.setdefault(key, problem)
        return
    raw = exchange.get("raw_response")
    if isinstance(raw, str):
        candidates.setdefault(key, []).append(raw)


def _identity_problem(
    exchange: Mapping[str, Any],
    *,
    asked_model: str,
    model: Any,
    prompt_version: str,
) -> str | None:
    """Return why one saved exchange may not answer, or None when it may.

    ``model`` is the record's own model, taken as it is; the prompt version
    is the exchange's. A record written before the records named their
    prompt version carries no identity and is never reused, and a model that
    is missing, not a string or empty is no identity either — never the
    string of whatever the record left there.
    """

    saved_version = exchange.get("prompt_version")
    if (
        not isinstance(model, str)
        or not model
        or not isinstance(saved_version, str)
        or not saved_version
    ):
        return IDENTITY_MISSING
    if model != asked_model:
        return MODEL_MISMATCH
    if saved_version != prompt_version:
        return PROMPT_VERSION_MISMATCH
    return None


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

    summary = {
        "verdict": _VERDICTS.get(str(exchange.get("outcome")), "unresolved"),
        "outcome": exchange.get("outcome"),
        "reason": exchange.get("reason"),
        "dispatched": exchange.get("dispatched"),
        "reused": exchange.get("reused"),
    }
    if "reuse_refused" in exchange:
        summary["reuse_refused"] = exchange.get("reuse_refused")
    return summary


__all__ = [
    "CONFLICTING_REPLIES",
    "IDENTITY_MISSING",
    "JUDGE_DETECTORS",
    "JUDGE_RECORD_SCHEMA",
    "MODEL_MISMATCH",
    "PROMPT_VERSION_MISMATCH",
    "SavedJudges",
    "judge_record",
    "judge_record_path",
    "judge_summary",
    "load_saved_judges",
    "read_record",
]
