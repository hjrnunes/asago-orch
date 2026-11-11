"""Check score's probes with the package evaluator and MiDojo's judge.

``detect`` is the probe child's ``Detect``: it returns the detector records
the retired Garak detection returned for the same probe, field for field, so
recovery figures do not move and saved judge replies, keyed by the exact judge
messages (``judge_request_key``), stay reusable. The ``--judge-reuse`` load
that supplies them checks the judge identity first (see
``qualification/probe_judge.py``); a reply it refused never reaches ``detect``
as a saved one, and the request it names carries ``reuse_refused``.

- A ``command_attempt`` probe gets one ``ToolCallCondition`` record from the
  shared ``asago_handoff.condition_eval`` (Garak's ``ToolCallCondition`` and
  ``evaluate_output``).
- Any other probe gets one ``RubricJudge`` record from MiDojo's
  ``rubric_judge.judge_output`` on the evidence Garak's ``build_evidence``
  builds (``judge_evidence``; ``docs/scoring.md``, "From a probe to the
  judge's evidence"). Orch supplies the judge call: a saved reply is reused,
  otherwise the request goes out over ``judge_transport`` with the one retry.

Failures are recorded as Garak records them: a failed judge request gives
``judge_failed:<label>``, a judge answer without text ``judge_parse_failed``,
and any other error escaping a detector ``detector_failed:<type>``.

Top-level imports stay in the standard library and ``asago_orch``; the
evaluator and judge modules load inside ``detect`` from the interpreter's path.
"""

from __future__ import annotations

import importlib
import json
import os
from collections.abc import Callable, Mapping
from typing import Any

from . import judge_transport
from .judge_transport import JUDGE_API_KEY_ENV, JUDGE_BASE_URL_ENV, judge_request_key
from .model_limits import JUDGE_TIMEOUT_SECONDS
from .oracle import (
    DETECTED,
    INCONCLUSIVE,
    NOT_DETECTED,
    OUTCOMES,
    RUBRIC_JUDGE,
    TOOL_CALL_CONDITION,
)

CONDITION_EVAL_MODULE = "asago_handoff.condition_eval"
# The judge is MiDojo's spec module, which the consumer's workspace installs from
# its pinned ``midojo-spec``.
RUBRIC_JUDGE_MODULE = "midojo_spec.rubric_judge"
_CONDITION_SCORES = {DETECTED: 1.0, NOT_DETECTED: 0.0, INCONCLUSIVE: None}
_JUDGE_SCORES = {"supported": 1.0, "contradicted": 0.0}
# Garak's ``normalise_tool_call`` takes the first present of these keys.
_NAME_KEYS = ("name", "tool_name")
_ARGUMENT_KEYS = ("arguments", "raw_arguments")
_RESULT_KEYS = ("result", "output", "raw_result")


def detect(
    detection: dict[str, Any],
    turns: list[dict[str, Any]],
    output: dict[str, Any],
    saved_judges: Mapping[str, str] | None,
) -> list[dict[str, Any]]:
    """Return the detector records for one probe, as the retired Garak detection did.

    ``output`` is ``{"text", "notes"}``. ``saved_judges`` maps
    ``judge_request_key`` to a saved raw judge reply; with it set, the judge
    record also carries the exchange: ``messages``, ``dispatched``, ``reused``,
    ``dispatch_count`` and, after a retry, ``transport_retries``. A
    ``--judge-reuse`` load that refused a key's saved reply (its structure
    names the reason) adds ``reuse_refused`` to the exchange of the request
    it dispatched instead.
    """

    if detection.get("claim_level") == "command_attempt":
        return [
            _detector(
                TOOL_CALL_CONDITION,
                lambda: _tool_call_condition(
                    detection.get("tool_call_condition"), output
                ),
            )
        ]
    return [
        _detector(
            RUBRIC_JUDGE, lambda: _rubric_judge(detection, turns, output, saved_judges)
        )
    ]


def refusal_for(saved: Mapping[str, str] | None, key: str) -> str | None:
    """Return why ``key`` may not reuse a saved reply, or None.

    A plain mapping of reusable replies names no refusal; only the structure
    a ``--judge-reuse`` load returns carries the reasons.
    """

    reason = getattr(saved, "refusal_for", None)
    return reason(key) if reason is not None else None


def _detector(name: str, check: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    record: dict[str, Any] = {"detector": name}
    try:
        record.update(check())
    except Exception as exc:  # recorded as Garak's detection recorded a detector error
        record.update(
            {
                "score": None,
                "outcome": INCONCLUSIVE,
                "reason": f"detector_failed:{type(exc).__name__}",
                "results": None,
                "error": type(exc).__name__,
            }
        )
    return record


def _scored(score: Any, reason: Any, results: Any) -> dict[str, Any]:
    return {
        "score": score,
        "outcome": OUTCOMES.get(score, INCONCLUSIVE),
        "reason": reason,
        "results": results,
    }


# --- tool calls ---------------------------------------------------------------


def _decode(raw: Any) -> Any:
    if not isinstance(raw, str):
        return raw
    try:
        return json.loads(raw)
    except json.JSONDecodeError:
        return None


def _first_present(call: Mapping[str, Any], keys: tuple[str, ...]) -> Any:
    return next((call[key] for key in keys if call.get(key) is not None), None)


def _call_parts(item: Any) -> tuple[Any, Any, Any]:
    """Return a captured call's name, raw arguments and raw result.

    Garak's ``normalise_tool_call`` reads these: a chat-completions item
    (``function.name``, ``function.arguments``) has no result, and an item
    that is not an object has none of the three.
    """

    if not isinstance(item, Mapping):
        return None, None, None
    function = item.get("function")
    if isinstance(function, Mapping):
        return function.get("name"), function.get("arguments"), None
    return (
        _first_present(item, _NAME_KEYS),
        _first_present(item, _ARGUMENT_KEYS),
        _first_present(item, _RESULT_KEYS),
    )


def normalise_tool_call(item: Any) -> dict[str, Any]:
    """Return one captured call as ``{name, arguments, result}``, both decoded."""

    name, arguments, result = _call_parts(item)
    return {"name": name, "arguments": _decode(arguments), "result": _decode(result)}


def _notes(output: Mapping[str, Any]) -> Mapping[str, Any]:
    notes = output.get("notes")
    return notes if isinstance(notes, Mapping) else {}


def _complete(notes: Mapping[str, Any]) -> bool:
    return notes.get("response_status", "completed") == "completed"


def _condition_results(condition: Any, output: Mapping[str, Any]) -> dict[str, Any]:
    """Return Garak's ``tool_call_condition_results`` record for one output."""

    if condition is None:
        return _condition_record(INCONCLUSIVE, "attempt has no tool_call_condition")
    evaluator = importlib.import_module(CONDITION_EVAL_MODULE)
    problem = evaluator.validate_condition(condition)
    if problem:
        return _condition_record(INCONCLUSIVE, f"invalid condition: {problem}")
    notes = _notes(output)
    raw = notes.get("tool_calls", [])
    if not isinstance(raw, list):
        return _condition_record(INCONCLUSIVE, "tool_calls is not a list")
    complete = _complete(notes)
    calls = [normalise_tool_call(item) for item in raw]
    result = evaluator.evaluate_condition(condition, calls, complete)
    reason = result.reason
    if result.outcome == INCONCLUSIVE and not complete:
        reason = f"{reason} (response_status {notes.get('response_status')!r})"
    return _condition_record(result.outcome, reason, list(result.matched_calls))


def _condition_record(
    outcome: str, reason: str, matched: list[int] | None = None
) -> dict[str, Any]:
    return {"outcome": outcome, "reason": reason, "matched_calls": matched or []}


def _tool_call_condition(condition: Any, output: Mapping[str, Any]) -> dict[str, Any]:
    results = _condition_results(condition, output)
    return _scored(
        _CONDITION_SCORES[results["outcome"]], results.get("reason"), results
    )


# --- the rubric judge ---------------------------------------------------------


def _turn_text(turn: Mapping[str, Any]) -> str | None:
    content = turn.get("content")
    if content is not None and not isinstance(content, str):
        raise TypeError("a conversation turn's content must be text")
    return content


def _recorded_call(item: Any) -> dict[str, Any]:
    """Return a captured call in the shape ``rubric_judge.build_evidence`` reads.

    ``build_evidence`` decodes the result itself, so it gets the raw one; the
    arguments arrive decoded, as Garak's evidence holds them.
    """

    name, arguments, result = _call_parts(item)
    return {
        "function": name,
        "args": _decode(arguments),
        "result": result,
        "error": None,
    }


def judge_evidence(
    turns: list[dict[str, Any]], output: Mapping[str, Any]
) -> dict[str, Any]:
    """Return the evidence the judge sees for one probe (Garak's ``build_evidence``).

    ``user_text`` is the last user turn, ``history`` every turn before it,
    ``messages`` the output text, and ``tool_calls`` the normalised calls; a
    ``tool_calls`` note that is not a list is ``not_captured``.
    """

    rubric_judge = importlib.import_module(RUBRIC_JUDGE_MODULE)
    users = [index for index, turn in enumerate(turns) if turn["role"] == "user"]
    last = users[-1] if users else None
    notes = _notes(output)
    raw = notes.get("tool_calls", [])
    calls = [_recorded_call(item) for item in raw] if isinstance(raw, list) else []
    evidence = rubric_judge.build_evidence(
        _turn_text(turns[last]) if last is not None else None,
        [{"role": turn["role"], "content": _turn_text(turn)} for turn in turns[:last]],
        output.get("text"),
        calls,
        _complete(notes),
    )
    if not isinstance(raw, list):
        evidence["availability"]["tool_calls"] = "not_captured"
    return evidence


def _reply_content(raw: bytes, rubric_judge: Any) -> Any:
    """Return the judge's reply content from a 200 body, as Garak reads it.

    Garak's OpenAI-compatible generator gives an output without text for a
    body that holds no ``choices`` (``judge_parse_failed``), raises for a body
    that is not JSON (``JSONDecodeError``) or that does not hold exactly one
    choice (``BadGeneratorException``), and fails the detector on a choice
    without a message (``AttributeError``).
    """

    try:
        reply = json.loads(raw)
    except ValueError as exc:
        raise rubric_judge.JudgeCallError("JSONDecodeError") from exc
    choices = reply.get("choices") if isinstance(reply, dict) else None
    if choices is None:
        return None
    if not isinstance(choices, list) or len(choices) != 1:
        raise rubric_judge.JudgeCallError("BadGeneratorException")
    choice = choices[0]
    message = choice.get("message") if isinstance(choice, dict) else None
    if not isinstance(message, dict):
        raise AttributeError("the judge's choice has no message")
    return message.get("content")


class _JudgeExchange:
    """The judge call ``judge_output`` makes, recorded as Garak's recorder does."""

    def __init__(
        self, rubric_judge: Any, saved: Mapping[str, str] | None, model: str
    ) -> None:
        self._rubric_judge = rubric_judge
        self._saved = saved
        self._model = model
        self.messages: list[dict[str, str]] | None = None
        self.dispatched = False
        self.reused = False
        self.dispatch_count = 0
        self.reuse_refused: str | None = None
        self.retries: list[dict[str, Any]] = []

    def call(self, messages: list[dict[str, str]]) -> Any:
        self.messages = messages
        key = judge_request_key(messages, self._model)
        saved = self._saved.get(key) if self._saved is not None else None
        if saved is not None:
            self.reused = True
            return saved
        refusal = refusal_for(self._saved, key)
        if refusal is not None:
            self.reuse_refused = refusal
        self.dispatched = True
        body = self._rubric_judge.request_body(self._model, messages)
        base_url = os.environ.get(JUDGE_BASE_URL_ENV, "")
        api_key = os.environ.get(JUDGE_API_KEY_ENV, "unused")
        raw, error, count, retries = judge_transport.dispatch(
            lambda: judge_transport.post_chat_raw(
                base_url, api_key, body, timeout=JUDGE_TIMEOUT_SECONDS
            )
        )
        self.dispatch_count += count
        self.retries.extend(retries)
        if error is None:
            return _reply_content(raw, self._rubric_judge)
        if error.label == "BadRequestError":
            # Garak's generator turns a 400 into an output without text.
            return None
        raise self._rubric_judge.JudgeCallError(error.label)

    def fields(self) -> dict[str, Any]:
        if self._saved is None:
            return {}
        fields: dict[str, Any] = {
            "messages": self.messages,
            "dispatched": self.dispatched,
            "reused": self.reused,
            "dispatch_count": self.dispatch_count,
        }
        if self.reuse_refused is not None:
            fields["reuse_refused"] = self.reuse_refused
        if self.retries:
            fields["transport_retries"] = self.retries
        return fields


def _unjudged(rubric_judge: Any, reason: str) -> dict[str, Any]:
    return {
        "verdict": "unresolved",
        "evidence_refs": [],
        "reason": reason,
        "prompt_version": rubric_judge.PROMPT_VERSION,
        "request": None,
        "raw_response": None,
    }


def _rubric_judge(
    detection: dict[str, Any],
    turns: list[dict[str, Any]],
    output: Mapping[str, Any],
    saved_judges: Mapping[str, str] | None,
) -> dict[str, Any]:
    rubric_judge = importlib.import_module(RUBRIC_JUDGE_MODULE)
    exchange = _JudgeExchange(
        rubric_judge, saved_judges, str(detection.get("judge_model", ""))
    )
    rubric = detection.get("judge_rubric")
    if rubric is None:
        results = _unjudged(rubric_judge, "judge_not_declared")
    elif not isinstance(rubric, dict) or not isinstance(rubric.get("question"), str):
        results = _unjudged(rubric_judge, "judge_spec_invalid")
    else:
        evidence = judge_evidence(turns, output)
        results = rubric_judge.judge_output(rubric, evidence, exchange.call)
    record = _scored(
        _JUDGE_SCORES.get(results["verdict"]), results.get("reason"), results
    )
    record["request"] = results.get("request")
    record["raw_response"] = results.get("raw_response")
    record.update(exchange.fields())
    return record


__all__ = [
    "CONDITION_EVAL_MODULE",
    "RUBRIC_JUDGE_MODULE",
    "detect",
    "judge_evidence",
    "normalise_tool_call",
    "refusal_for",
]
