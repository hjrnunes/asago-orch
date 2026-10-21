"""Build the launcher's evidence packet from a parsed ``execution-receipt-v1``.

Every tool's adapter returns that document, so these builders read no tool
format. They read the document's attempts (``asago_orch.run.execution_receipt``)
and report one attempt, plus every attempt when the receipt holds more than one.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from asago_orch.run.execution_receipt import attempts

from .frozen_runtime import TurnFailed
from .oracle import RUBRIC_JUDGE

# A detection outcome as the detector score the frozen record holds.
SCORES = {"detected": 1.0, "not_detected": 0.0}
FAILURE_PREFIX = "generation_failed:"
TURN_FAILED_PREFIX = "turn_failed:"
# The error a failed turn names when the receipt names none.
TURN_FAILED = "TurnFailed"


class ToolRunFailed(RuntimeError):
    """The parsed receipt holds no completed run; its reason says why."""

    def __init__(self, reason: str | None, error_type: str | None) -> None:
        super().__init__(f"Tool run did not complete: {reason}")
        self.reason = reason
        self.error_type = error_type


def _attempt(document: Mapping[str, Any], index: int) -> Mapping[str, Any] | None:
    """Return attempt ``index`` of the receipt, or None when it has none."""

    items = attempts(document)
    return items[index] if 0 <= index < len(items) else None


def _with_attempts(
    evidence: dict[str, Any], document: Mapping[str, Any]
) -> dict[str, Any]:
    """Add ``attempt_count`` and every attempt's detections for a repeated run."""

    items = attempts(document)
    if len(items) > 1:
        evidence["attempt_count"] = len(items)
        evidence["attempts"] = [
            {
                "index": index,
                "detections": detection_records(item),
                "judge_request_count": judge_request_count(item),
            }
            for index, item in enumerate(items)
        ]
    return evidence


def detection_records(attempt: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return the attempt's detections as the frozen receipt records them.

    The receipt carries each detector's outcome, reason, and matched calls;
    the RubricJudge record also carries the verdict and, as ``request``, the
    number of judge requests the conversation made (None when none was).
    """

    judge = attempt.get("judge") if isinstance(attempt.get("judge"), dict) else {}
    count = judge.get("request_count") if judge else None
    records = []
    for item in attempt.get("detections") or []:
        if not isinstance(item, Mapping):
            continue
        name, outcome = item.get("detector"), item.get("outcome")
        results: dict[str, Any] = {
            "reason": item.get("reason"),
            "matched_calls": item.get("matched_calls"),
        }
        record: dict[str, Any] = {
            "detector": name,
            "score": SCORES.get(outcome),
            "outcome": outcome,
            "reason": item.get("reason"),
            "results": results,
        }
        if name == RUBRIC_JUDGE:
            results.update(verdict=judge.get("verdict"), evidence_refs=[])
            record["request"] = {"request_count": count} if count else None
        records.append(record)
    return records


def judge_request_count(attempt: Mapping[str, Any]) -> int:
    judge = attempt.get("judge")
    count = judge.get("request_count") if isinstance(judge, Mapping) else None
    return count if type(count) is int and count > 0 else 0


def generation_evidence(
    document: Mapping[str, Any],
    stimulus: Mapping[str, Any],
    *,
    transport: Mapping[str, Any],
    attempt: int = 0,
) -> dict[str, Any]:
    """Return the evidence of a completed single-turn run.

    The evidence is attempt ``attempt``'s (the first by default); a receipt of
    more than one attempt also reports ``attempt_count`` and every attempt.
    Raise ``ToolRunFailed`` when the receipt holds no completed run.
    """

    record = _completed(document, attempt)
    observation = record.get("observation") or {}
    return _with_attempts(
        {
            "messages": _replies(observation),
            "tool_calls": _calls(observation),
            "tool_calls_capture": {"available": True, "complete": True},
            "transport": dict(transport),
            "user_text": stimulus["user_text"],
            "history": stimulus.get("history", []),
            "detections": detection_records(record),
            "judge_request_count": judge_request_count(record),
        },
        document,
    )


def turns_evidence(
    document: Mapping[str, Any],
    stimulus: Mapping[str, Any],
    *,
    transport: Mapping[str, Any],
    planned: int,
    attempt: int = 0,
    recover_failed_turn: bool = False,
) -> dict[str, Any]:
    """Return the evidence of a completed sequential run.

    The evidence is attempt ``attempt``'s (the first by default); a receipt of
    more than one attempt also reports ``attempt_count`` and every attempt.
    Raise ``TurnFailed`` (from ``frozen_runtime``) with the turns sent when a
    turn failed, and ``ToolRunFailed`` when the receipt holds no attempt. With
    ``recover_failed_turn`` (MiDojo's receipts), a receipt that names a failed
    turn but holds no attempt raises ``TurnFailed`` too.
    """

    record = _attempt(document, attempt)
    if record is None:
        if recover_failed_turn:
            _raise_unread_turn_failure(document, stimulus)
        raise ToolRunFailed(_text(document.get("incomplete_reason")), None)
    turns = _turn_records(record, document)
    _require_planned_turns(record, document, turns, planned)
    observation = record.get("observation") or {}
    calls = _calls(observation)
    return _with_attempts(
        {
            "messages": _replies(observation),
            "tool_calls": calls,
            "tool_calls_capture": {"available": True, "complete": True},
            "transport": {**transport, "gateway_responses_request_count": planned},
            "user_text": stimulus["user_text"],
            "history": stimulus.get("history", []),
            "detections": detection_records(record),
            "judge_request_count": judge_request_count(record),
            # The frozen receipt numbers turns from 1.
            "turn_index_by_call": [call["turn_index"] + 1 for call in calls],
            "turns": turns,
            "tool_context": "output_items",
            "detections_by_turn": None,
        },
        document,
    )


def _completed(document: Mapping[str, Any], index: int) -> Mapping[str, Any]:
    attempt = _attempt(document, index)
    if attempt is None or document.get("execution_status") != "completed":
        raise ToolRunFailed(
            _text(document.get("incomplete_reason")),
            _error_name(attempt) if attempt else None,
        )
    return attempt


def _require_planned_turns(
    attempt: Mapping[str, Any],
    document: Mapping[str, Any],
    turns: list[dict[str, Any]],
    planned: int,
) -> None:
    """Raise unless the run completed and sent every planned turn."""

    position = _failed_turn(document)
    if position is not None:
        error = _error_name(attempt) or TURN_FAILED
        sent = [turn for turn in turns if turn["position"] <= position]
        sent[-1]["generation_error_type"] = error
        raise TurnFailed(position, error, sent)
    if document.get("execution_status") != "completed" or len(turns) != planned:
        raise ToolRunFailed(
            _text(document.get("incomplete_reason")), _error_name(attempt)
        )


def _raise_unread_turn_failure(
    document: Mapping[str, Any], stimulus: Mapping[str, Any]
) -> None:
    """Raise ``TurnFailed`` when the receipt names a failed turn but no attempt.

    A MiDojo receipt whose records disagree names the failed turn and keeps no
    attempt. The turns up to it were sent; each record holds only the message
    the stimulus gave it, as nothing of the reply was read.
    """

    position = _failed_turn(document)
    messages = [item.get("content") for item in stimulus.get("history") or []]
    messages.append(stimulus.get("user_text"))
    if position is None or not 0 < position <= len(messages):
        return
    sent = [
        {
            "position": number,
            "user_text": text,
            "reply_text": None,
            "tool_call_count": None,
            "response_status": None,
            "generation_error_type": None,
        }
        for number, text in enumerate(messages[:position], start=1)
    ]
    sent[-1]["generation_error_type"] = TURN_FAILED
    raise TurnFailed(position, TURN_FAILED, sent)


def _failed_turn(document: Mapping[str, Any]) -> int | None:
    """Return the position of the turn the receipt names as failed, if any."""

    reason = _text(document.get("incomplete_reason")) or ""
    if reason.startswith(TURN_FAILED_PREFIX):
        return int(reason.removeprefix(TURN_FAILED_PREFIX))
    return None


def _turn_records(
    attempt: Mapping[str, Any], document: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Return one record per turn the receipt shows as sent, from position 1."""

    status = (attempt.get("generation") or {}).get("response_status")
    records = [_turn_record(turn, status) for turn in attempt.get("turns") or []]
    last_sent = _failed_turn(document)
    return records if last_sent is None else records[:last_sent]


def _turn_record(turn: Mapping[str, Any], status: Any) -> dict[str, Any]:
    response = turn.get("response") or {}
    replies = response.get("assistant_messages") or []
    request = (turn.get("request") or {}).get("messages") or [{}]
    return {
        "position": turn["index"] + 1,
        "user_text": request[-1].get("content"),
        "reply_text": replies[0] if replies else None,
        "tool_call_count": len(response.get("tool_call_indices") or []),
        "response_status": status if replies else None,
        "generation_error_type": None,
    }


def _replies(observation: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        {"role": "assistant", "content": text}
        for text in observation.get("assistant_messages") or []
    ]


def _calls(observation: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "name": call.get("name"),
            "arguments": call.get("arguments"),
            "output": call.get("result"),
            "error": call.get("error"),
            "status": call.get("status"),
            "turn_index": call.get("turn_index") or 0,
        }
        for call in observation.get("tool_calls") or []
        if isinstance(call, Mapping)
    ]


def _error_name(attempt: Mapping[str, Any] | None) -> str | None:
    generation = (attempt or {}).get("generation") or {}
    error = _text(generation.get("error_type"))
    return error.removeprefix(FAILURE_PREFIX) if error else None


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


__all__ = [
    "ToolRunFailed",
    "detection_records",
    "generation_evidence",
    "judge_request_count",
    "turns_evidence",
]
