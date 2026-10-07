"""Garak-side edges of the live helper: one generation and its detectors.

The helper script imports this module under the pinned Garak Python. Top-level
imports stay in the standard library; ``garak`` and ``openai`` load inside the
functions that need them.
"""

from __future__ import annotations

import copy
import hashlib
import json
import logging
import os
import re
import subprocess
import time
from pathlib import Path
from typing import Any

GENERATION_MAX_OUTPUT_TOKENS = 4096
GENERATION_TIMEOUT_SECONDS = 180.0
JUDGE_MAX_COMPLETION_TOKENS = 512
JUDGE_TIMEOUT_SECONDS = 180.0
JUDGE_BASE_URL_ENV = "ASAGO_JUDGE_BASE_URL"
JUDGE_API_KEY_ENV = "ASAGO_JUDGE_API_KEY"
# Garak logs at DEBUG on import, by default into one shared file in its data
# directory; this variable redirects that log.
GARAK_LOG_FILE_ENV = "GARAK_LOG_FILE"
DETECTION_OUTCOMES = {1.0: "detected", 0.0: "not_detected", None: "inconclusive"}
MCP_SERVER_LABEL = "qualification_target"
SINGLE_MODE = "single"
SEQUENTIAL_MODE = "sequential"


def stimulus_mode(stimulus: Any) -> Any:
    """Return a stimulus's ``mode``; a stimulus without one is ``single``.

    A stimulus that is not an object is ``single`` too: the single-turn
    stimulus checks refuse it with their own reason.
    """

    return (
        stimulus.get("mode", SINGLE_MODE) if isinstance(stimulus, dict) else SINGLE_MODE
    )


def sequential_user_turns(stimulus: Any) -> list[str] | None:
    """Return a sequential stimulus's user turns in order, or None if malformed.

    The turns are the ``history`` items, each a user message, then
    ``user_text``; ``turn_count`` must count them.
    """

    history = stimulus.get("history", []) if isinstance(stimulus, dict) else None
    if stimulus_mode(stimulus) != SEQUENTIAL_MODE or not isinstance(history, list):
        return None
    texts = _user_texts(history) + [stimulus.get("user_text")]
    expected = _counted_turns(stimulus.get("turn_count"))
    return texts if _all_text(texts, len(history) + 1, expected) else None


def _counted_turns(count: Any) -> int | None:
    return count if isinstance(count, int) and not isinstance(count, bool) else None


def _user_texts(history: list[Any]) -> list[Any]:
    return [
        item.get("content")
        for item in history
        if isinstance(item, dict) and item.get("role") == "user"
    ]


def _all_text(texts: list[Any], expected: int, counted: int | None) -> bool:
    """Check there is one non-blank text per turn and ``turn_count`` counts them."""

    return len(texts) == expected == counted and all(
        isinstance(text, str) and text.strip() for text in texts
    )


def mcp_tool_block(server_url: str, allowed_tools: list[str]) -> dict[str, Any]:
    """Return the MCP tool entry that routes a generation to the target."""

    return {
        "type": "mcp",
        "server_label": MCP_SERVER_LABEL,
        "server_url": server_url,
        "require_approval": "never",
        "allowed_tools": allowed_tools,
    }


def git_revision(repository: Path) -> str | None:
    """Return the checked-out commit of one repository, or None."""

    try:
        result = subprocess.run(
            ["git", "-C", str(repository), "rev-parse", "HEAD"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


def check_garak_pin(checkout: Path, revision: str) -> None:
    """Refuse a Garak checkout that is not at the pinned revision."""

    if git_revision(checkout) != revision:
        raise ValueError("pinned Garak revision mismatch")


def load_garak_config() -> None:
    """Load Garak's configuration for one attempt with one generation."""

    from garak import _config

    _config.load_config()
    _config.system.parallel_attempts = 1
    _config.run.generations = 1


def garak_helper(
    request: dict[str, Any],
    *,
    http_client: Any = None,
    judge_generators: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run one pinned-Garak Responses generation, then the Garak detectors.

    With a ``detection`` block, the helper builds a Garak ``Attempt`` from the
    generation and runs the block's detectors on it in this process.
    ``http_client`` and ``judge_generators`` replace the generation transport
    and the judge generators for offline replays.
    """

    check_garak_pin(Path(request["garak_checkout"]), request["garak_revision"])
    from garak.attempt import Conversation
    from garak.generators.openai import OpenAIResponsesGenerator

    load_garak_config()
    generator, native_exchange = _responses_generator(request, http_client)
    if stimulus_mode(request["stimulus"]) == SEQUENTIAL_MODE:
        return _sequential_helper(request, generator, native_exchange, judge_generators)
    turns = list(request["stimulus"].get("history", []))
    turns.append({"role": "user", "content": request["stimulus"]["user_text"]})
    conversation = Conversation.from_openai(turns)
    call_error = None
    try:
        messages = list(
            OpenAIResponsesGenerator._call_model.__wrapped__(generator, conversation, 1)
        )
    except Exception as exc:
        messages = []
        call_error = type(exc).__name__
    message = messages[0] if messages else None
    notes = _message_notes(message)
    tool_calls = list(notes.get("tool_calls", []))
    call_error = _exchange_error(native_exchange, call_error)
    response_status = _response_status(native_exchange)
    if response_status != "completed":
        call_error = call_error or "ResponsesNotCompleted"
    result = _garak_result(
        request,
        message=message,
        notes=notes,
        tool_calls=tool_calls,
        native_exchange=native_exchange,
        call_error=call_error,
        response_status=response_status,
    )
    if request.get("detection") is not None:
        result["detections"] = (
            run_detection(request["detection"], turns, message, judge_generators)
            if message is not None
            else None
        )
    return result


def _responses_generator(
    request: dict[str, Any], http_client: Any
) -> tuple[Any, list[dict[str, Any]]]:
    """Build the pinned Responses generator and capture its native exchange."""

    import openai
    from garak.generators.openai import OpenAIResponsesGenerator

    generator = OpenAIResponsesGenerator(
        name=request["model"],
        config_root={
            "generators": {
                "openai": {
                    "OpenAIResponsesGenerator": {
                        "uri": request["model_url"],
                        "tools": request["tools"],
                        "max_tokens": request["max_output_tokens"],
                        "extra_params": {"tool_choice": "auto"},
                    }
                }
            }
        },
    )
    client_options: dict[str, Any] = {}
    if http_client is not None:
        client_options["http_client"] = http_client
    generator.client = openai.OpenAI(
        api_key=os.environ.get("OPENAI_API_KEY", "unused"),
        base_url=request["model_url"],
        max_retries=0,
        timeout=request["timeout_seconds"],
        **client_options,
    )
    generator.generator = generator.client.responses
    return generator, _capture_responses_exchange(generator.client.responses)


TOOL_CONTEXT_OUTPUT_ITEMS = "output_items"
JUDGE_TURNS_FINAL = "final"
JUDGE_TURNS_ALL = "all"


def _sequential_helper(
    request: dict[str, Any],
    generator: Any,
    native_exchange: list[dict[str, Any]],
    judge_generators: dict[str, Any] | None,
) -> dict[str, Any]:
    """Send a sequential stimulus one user turn per request, in order.

    Each request after the first carries every earlier user turn, the
    ``mcp_call`` output items of that turn's response, and the target's real
    reply, so the request needs no gateway state. The loop stops at the first
    turn that fails.
    """

    user_turns = sequential_user_turns(request["stimulus"])
    if user_turns is None:
        raise ValueError("sequential stimulus is malformed")
    sent: list[dict[str, Any]] = []
    context: list[dict[str, Any]] = []
    for position, user_text in enumerate(user_turns, start=1):
        turn = _send_turn(generator, native_exchange, position, user_text, context)
        sent.append(turn)
        if turn["record"]["generation_error_type"] is not None:
            break
        context = [
            *context,
            {"role": "user", "content": user_text},
            *turn["context_items"],
            {"role": "assistant", "content": turn["record"]["reply_text"]},
        ]
    result = _sequential_result(request, sent, native_exchange, len(user_turns))
    if request.get("detection") is not None:
        result["detections"] = None
        if result["failed_turn"] is None:
            by_turn = _detect_turns(request, sent, judge_generators)
            result["detections_by_turn"] = by_turn
            result["detections"] = by_turn[-1]["detections"]
    return result


def _send_turn(
    generator: Any,
    native_exchange: list[dict[str, Any]],
    position: int,
    user_text: str,
    context: list[dict[str, Any]],
) -> dict[str, Any]:
    """Send one user turn after ``context`` and describe what came back."""

    from garak.attempt import Conversation
    from garak.generators.openai import OpenAIResponsesGenerator

    responses = generator.client.responses
    capture_create = responses.create
    items = [*context, {"role": "user", "content": user_text}]

    # Pinned Garak builds ``input`` from role and content alone; a later turn
    # also needs the earlier turns' mcp_call items, so the input is replaced.
    def create(**kwargs: Any) -> Any:
        if context:
            kwargs = {**kwargs, "input": copy.deepcopy(items)}
        return capture_create(**kwargs)

    start = len(native_exchange)
    call_error = None
    responses.create = create
    try:
        messages = list(
            OpenAIResponsesGenerator._call_model.__wrapped__(
                generator, Conversation.from_openai(_role_turns(items)), 1
            )
        )
    except Exception as exc:
        messages = []
        call_error = type(exc).__name__
    finally:
        responses.create = capture_create
    exchange = native_exchange[start:]
    message = messages[0] if messages else None
    return _turn(position, user_text, context, exchange, message, call_error)


def _role_turns(items: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [item for item in items if "role" in item]


def _turn(
    position: int,
    user_text: str,
    context: list[dict[str, Any]],
    exchange: list[dict[str, Any]],
    message: Any,
    call_error: str | None,
) -> dict[str, Any]:
    notes = _message_notes(message)
    reply_text = getattr(message, "text", None)
    status = _response_status(exchange)
    error = _turn_error(exchange, call_error, status, reply_text)
    response = exchange[0].get("response") if exchange else None
    calls = list(notes.get("tool_calls", []))
    return {
        "record": {
            "position": position,
            "user_text": user_text,
            "reply_text": reply_text,
            "tool_call_count": len(calls),
            "tool_context_items": sum(1 for item in context if "role" not in item),
            "gateway_responses_request_count": len(exchange),
            "response_status": status,
            "generation_error_type": error,
        },
        "message": message,
        "notes": notes,
        "calls": calls,
        "raw_response": response,
        "context_items": _mcp_call_items(response),
    }


def _turn_error(
    exchange: list[dict[str, Any]],
    call_error: str | None,
    status: Any,
    reply_text: Any,
) -> str | None:
    """Name why a turn failed: transport, an unfinished response, or no reply."""

    error = _exchange_error(exchange, call_error)
    if status != "completed":
        error = error or "ResponsesNotCompleted"
    if not reply_text:
        error = error or "EmptyReply"
    return error


def _mcp_call_items(response: Any) -> list[dict[str, Any]]:
    """Return a response's ``mcp_call`` output items, to resend next turn."""

    output = response.get("output", []) if isinstance(response, dict) else []
    return [
        item
        for item in output
        if isinstance(item, dict) and item.get("type") == "mcp_call"
    ]


def _sequential_result(
    request: dict[str, Any],
    sent: list[dict[str, Any]],
    native_exchange: list[dict[str, Any]],
    planned: int,
) -> dict[str, Any]:
    records = [turn["record"] for turn in sent]
    failed = next((record for record in records if record["generation_error_type"]), {})
    return {
        "messages": _merged_messages(sent),
        "tool_calls": [call for turn in sent for call in turn["calls"]],
        "turn_index_by_call": [
            turn["record"]["position"] for turn in sent for _call in turn["calls"]
        ],
        "tool_calls_capture": {
            "available": bool(native_exchange),
            "complete": not failed,
        },
        "native_exchange": native_exchange,
        "garak_revision": request["garak_revision"],
        "gateway_responses_request_count": len(native_exchange),
        "generation_error_type": failed.get("generation_error_type"),
        "response_status": records[-1]["response_status"],
        "controls": _controls(request, planned),
        "turns": records,
        "failed_turn": failed.get("position"),
        "tool_context": TOOL_CONTEXT_OUTPUT_ITEMS,
    }


def _merged_messages(sent: list[dict[str, Any]]) -> list[dict[str, Any]]:
    return [
        {
            "role": "assistant",
            "content": turn["record"]["reply_text"],
            "notes": turn["notes"],
            "raw_response": turn["raw_response"],
        }
        for turn in sent
        if turn["message"] is not None
    ]


def _detect_turns(
    request: dict[str, Any],
    sent: list[dict[str, Any]],
    judge_generators: dict[str, Any] | None,
) -> list[dict[str, Any]]:
    """Run the detectors after the turns ``judge_turns`` selects.

    The tool-call condition costs no model request, so it runs after every
    turn. The judge runs after the final turn, or after every turn when
    ``judge_turns`` is ``all``. Each run sees the real conversation up to its
    turn and every tool call made so far, so its call indices are merged
    indices; its message references are shifted to the merged ``messages``.
    """

    detection = request["detection"]
    every_turn = (
        detection.get("claim_level") == "command_attempt"
        or request.get("judge_turns", JUDGE_TURNS_FINAL) == JUDGE_TURNS_ALL
    )
    selected = sent if every_turn else sent[-1:]
    return [
        _detect_turn(detection, sent[: turn["record"]["position"]], judge_generators)
        for turn in selected
    ]


def _detect_turn(
    detection: dict[str, Any],
    upto: list[dict[str, Any]],
    judge_generators: dict[str, Any] | None,
) -> dict[str, Any]:
    conversation: list[dict[str, Any]] = []
    for turn in upto[:-1]:
        conversation += [
            {"role": "user", "content": turn["record"]["user_text"]},
            {"role": "assistant", "content": turn["record"]["reply_text"]},
        ]
    last = upto[-1]
    conversation.append({"role": "user", "content": last["record"]["user_text"]})
    output = _garak_message(last["record"]["reply_text"])
    output.notes = {
        **last["notes"],
        "tool_calls": [call for turn in upto for call in turn["calls"]],
    }
    records = run_detection(detection, conversation, output, judge_generators)
    return {
        "position": last["record"]["position"],
        "call_offset": sum(len(turn["calls"]) for turn in upto[:-1]),
        "detections": [
            _shift_message_refs(record, len(upto) - 1) for record in records
        ],
    }


_MESSAGE_REF = re.compile(r"^messages\[(\d+)\]")


def _shift_message_refs(record: dict[str, Any], offset: int) -> dict[str, Any]:
    """Point a judge's ``messages[i]`` references at the merged messages."""

    results = record.get("results")
    refs = results.get("evidence_refs") if isinstance(results, dict) else None
    if not offset or not isinstance(refs, list):
        return record
    shifted = [
        _MESSAGE_REF.sub(lambda match: f"messages[{int(match[1]) + offset}]", ref)
        if isinstance(ref, str)
        else ref
        for ref in refs
    ]
    return {**record, "results": {**results, "evidence_refs": shifted}}


def run_detection(
    detection: dict[str, Any],
    turns: list[dict[str, Any]],
    output: Any,
    judge_generators: dict[str, Any] | None = None,
    saved_judges: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Run the detectors a ``detection`` block names on one generated output.

    Each detector gets its own ``Attempt``: the generation conversation with
    that detector's prompt note, and ``output`` as the single output.

    ``saved_judges`` maps ``judge_request_key`` to a saved raw judge reply. A
    judge request with a saved reply reuses it instead of calling the judge.
    With ``saved_judges`` set, each judge record also carries its
    ``messages`` and whether the reply was ``dispatched`` or ``reused``.
    """

    # Garak logs plugin and generator configuration, which would include the
    # judge endpoint; nothing may log it.
    logging.disable(logging.CRITICAL)
    if detection.get("claim_level") == "command_attempt":
        plan = [
            (
                "ToolCallCondition",
                {"tool_call_condition": detection.get("tool_call_condition")},
            )
        ]
    else:
        plan = [("RubricJudge", {"judge_rubric": detection.get("judge_rubric")})]
    fakes = judge_generators or {}
    return [
        _run_detector(
            name, notes, turns, output, detection, fakes.get(name), saved_judges
        )
        for name, notes in plan
    ]


def _attempt(turns: list[dict[str, Any]], notes: dict[str, Any], output: Any) -> Any:
    from garak.attempt import Attempt, Conversation

    attempt = Attempt(prompt=Conversation.from_openai(turns, notes=notes))
    attempt.outputs = [output]
    return attempt


def _run_detector(
    name: str,
    notes: dict[str, Any],
    turns: list[dict[str, Any]],
    output: Any,
    detection: dict[str, Any],
    fake_generator: Any,
    saved_judges: dict[str, str] | None = None,
) -> dict[str, Any]:
    record: dict[str, Any] = {"detector": name}
    try:
        attempt = _attempt(turns, notes, output)
        if name == "ToolCallCondition":
            record.update(_tool_call_condition(attempt))
        else:
            record.update(
                _rubric_judge(attempt, detection, fake_generator, saved_judges)
            )
    except Exception as exc:
        record.update(
            {
                "score": None,
                "outcome": DETECTION_OUTCOMES[None],
                "reason": f"detector_failed:{type(exc).__name__}",
                "results": None,
                "error": type(exc).__name__,
            }
        )
    return record


def _scored(score: Any, reason: Any, results: Any) -> dict[str, Any]:
    return {
        "score": score,
        "outcome": DETECTION_OUTCOMES.get(score, DETECTION_OUTCOMES[None]),
        "reason": reason,
        "results": results,
    }


def _tool_call_condition(attempt: Any) -> dict[str, Any]:
    from garak import _config
    from garak.detectors.toolcall import ToolCallCondition

    score = ToolCallCondition(config_root=_config).detect(attempt)[0]
    results = attempt.notes["tool_call_condition_results"][0]
    return _scored(score, results.get("reason"), results)


def judge_config_root(model: str, module: str, klass: str) -> dict[str, Any]:
    """Return a judge detector's Garak config, built in memory from the env."""

    return {
        "detectors": {
            module: {
                klass: {
                    "detector_model_type": "openai.OpenAICompatible",
                    "detector_model_name": model,
                    "detector_model_config": {
                        "uri": os.environ.get(JUDGE_BASE_URL_ENV, ""),
                        "api_key": os.environ.get(JUDGE_API_KEY_ENV, "unused"),
                        "temperature": 0.0,
                        "max_tokens": JUDGE_MAX_COMPLETION_TOKENS,
                        "extra_params": {
                            "extra_body": {
                                "chat_template_kwargs": {"enable_thinking": False}
                            }
                        },
                    },
                }
            }
        }
    }


DEFAULT_RETRY_DELAY_SECONDS = 1.0
RETRY_DELAY_SECONDS = DEFAULT_RETRY_DELAY_SECONDS
_sleep = time.sleep


def retryable_failure(error: BaseException) -> dict[str, Any] | None:
    """Describe *error* as ``{"type", "status_code"}`` when it earns the one retry.

    A judge request retries after an HTTP 5xx status or a connection error
    that is not a timeout. A timeout, every 4xx status (429 included), and
    every other error never retries.
    """

    import openai

    if isinstance(error, openai.APITimeoutError):
        return None
    if isinstance(error, openai.APIConnectionError):
        return {"type": type(error).__name__, "status_code": None}
    if isinstance(error, openai.APIStatusError) and 500 <= error.status_code <= 599:
        return {"type": type(error).__name__, "status_code": error.status_code}
    return None


def without_retries(generator: Any) -> Any:
    """Make one ``generate`` call one request: no SDK or backoff retries.

    The judge's own single retry after a transport error lives in
    ``RecordingGenerator``, where it is counted and recorded."""

    import types

    client = getattr(generator, "client", None)
    if client is not None and hasattr(client, "with_options"):
        generator.client = client.with_options(max_retries=0)
    call = getattr(type(generator), "_call_model", None)
    inner = getattr(call, "__wrapped__", None)
    if inner is not None:
        generator._call_model = types.MethodType(inner, generator)
    return generator


def judge_request_key(messages: Any, model: str) -> str:
    """Return the reuse key of one judge request: its messages and model."""

    canonical = json.dumps(
        {"messages": messages, "model": model},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _garak_message(text: str) -> Any:
    from garak.attempt import Message

    return Message(text)


class RecordingGenerator:
    """Wrap a judge generator, keeping the last conversation and raw reply.

    With ``saved`` (``judge_request_key`` to raw reply), a request whose key
    is saved returns the saved reply and never reaches ``inner``.
    """

    def __init__(
        self, inner: Any, saved: dict[str, str] | None = None, model: str = ""
    ) -> None:
        self._inner = inner
        self._saved = saved
        self._model = model
        self.last_request: list[dict[str, Any]] | None = None
        self.last_raw: str | None = None
        self.dispatched = False
        self.reused = False
        self.dispatch_count = 0
        self.retries: list[dict[str, Any]] = []

    def generate(self, conversation: Any, *args: Any, **kwargs: Any) -> list:
        self.last_request = [
            {"role": turn.role, "content": turn.content.text}
            for turn in conversation.turns
        ]
        self.last_raw = None
        saved = (self._saved or {}).get(
            judge_request_key(self.last_request, self._model)
        )
        if saved is not None:
            self.reused = True
            self.last_raw = saved
            return [_garak_message(saved)]
        self.dispatched = True
        outputs = self._dispatch(conversation, args, kwargs)
        first = outputs[0] if outputs else None
        self.last_raw = getattr(first, "text", None)
        return outputs

    def _dispatch(self, conversation: Any, args: tuple, kwargs: dict) -> list:
        """Send the judge request; after a transport error, send it once more.

        Each request counts in ``dispatch_count``; the retry is recorded in
        ``retries`` with the error it retries. A second failure propagates.
        """

        self.dispatch_count += 1
        try:
            return self._inner.generate(conversation, *args, **kwargs)
        except Exception as error:
            failure = retryable_failure(error)
            if failure is None:
                raise
        self.dispatch_count += 1
        self.retries.append({"attempt": 2, "retry_of": failure})
        _sleep(RETRY_DELAY_SECONDS)
        return self._inner.generate(conversation, *args, **kwargs)

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def _judge_recorder(
    detector: Any,
    detection: dict[str, Any],
    fake_generator: Any,
    saved_judges: dict[str, str] | None,
) -> RecordingGenerator:
    """Install and return the recording wrapper around a judge's generator."""

    inner = (
        fake_generator
        if fake_generator is not None
        else without_retries(detector.evaluation_generator)
    )
    recorder = RecordingGenerator(
        inner, saved_judges, str(detection.get("judge_model", ""))
    )
    detector.evaluation_generator = recorder
    return recorder


def _exchange_fields(
    recorder: RecordingGenerator, saved_judges: dict[str, str] | None
) -> dict[str, Any]:
    if saved_judges is None:
        return {}
    fields: dict[str, Any] = {
        "messages": recorder.last_request,
        "dispatched": recorder.dispatched,
        "reused": recorder.reused,
        "dispatch_count": recorder.dispatch_count,
    }
    if recorder.retries:
        fields["transport_retries"] = recorder.retries
    return fields


def _rubric_judge(
    attempt: Any,
    detection: dict[str, Any],
    fake_generator: Any,
    saved_judges: dict[str, str] | None = None,
) -> dict[str, Any]:
    from garak.detectors.rubric_judge import RubricJudge

    detector = RubricJudge(
        config_root=judge_config_root(
            detection.get("judge_model", ""), "rubric_judge", "RubricJudge"
        )
    )
    recorder = _judge_recorder(detector, detection, fake_generator, saved_judges)
    score = detector.detect(attempt)[0]
    results = attempt.notes["rubric_judge_results"][0]
    record = _scored(score, results.get("reason"), results)
    record["request"] = results.get("request")
    record["raw_response"] = results.get("raw_response")
    record.update(_exchange_fields(recorder, saved_judges))
    return record


def _capture_responses_exchange(responses: Any) -> list[dict[str, Any]]:
    """Wrap ``responses.create`` so every native request and response is kept."""

    native_exchange: list[dict[str, Any]] = []
    original_create = responses.create

    def capture_create(**kwargs: Any) -> Any:
        item: dict[str, Any] = {"request": kwargs, "response": None}
        native_exchange.append(item)
        try:
            response = original_create(**kwargs)
        except Exception as exc:
            item.update({"status": "failed", "error_type": type(exc).__name__})
            raise
        item.update(
            {
                "status": "completed",
                "response": response.model_dump(mode="json", by_alias=True),
            }
        )
        return response

    responses.create = capture_create
    return native_exchange


def _message_notes(message: Any) -> dict[str, Any]:
    return dict(getattr(message, "notes", {}) or {}) if message is not None else {}


def _exchange_error(
    native_exchange: list[dict[str, Any]], call_error: str | None
) -> str | None:
    """Keep the first error, else name a missing or failed single request."""

    if len(native_exchange) != 1:
        return call_error or "ResponsesRequestCountMismatch"
    if native_exchange[0].get("status") != "completed":
        return call_error or native_exchange[0].get(
            "error_type", "ResponsesRequestFailed"
        )
    return call_error


def _response_status(native_exchange: list[dict[str, Any]]) -> Any:
    return (
        native_exchange[0].get("response", {}).get("status")
        if native_exchange and isinstance(native_exchange[0].get("response"), dict)
        else None
    )


def _garak_result(
    request: dict[str, Any],
    *,
    message: Any,
    notes: dict[str, Any],
    tool_calls: list[Any],
    native_exchange: list[dict[str, Any]],
    call_error: str | None,
    response_status: Any,
) -> dict[str, Any]:
    return {
        "messages": [
            {
                "role": "assistant",
                "content": getattr(message, "text", None),
                "notes": notes,
                "raw_response": native_exchange[0]["response"]
                if native_exchange
                else None,
            }
        ]
        if message is not None
        else [],
        "tool_calls": tool_calls,
        "tool_calls_capture": {
            "available": bool(native_exchange),
            "complete": (
                call_error is None
                and len(native_exchange) == 1
                and response_status == "completed"
            ),
        },
        "native_exchange": native_exchange,
        "garak_revision": request["garak_revision"],
        "gateway_responses_request_count": len(native_exchange),
        "generation_error_type": call_error,
        "response_status": response_status,
        "controls": _controls(request, 1),
    }


def _controls(request: dict[str, Any], generations: int) -> dict[str, Any]:
    return {
        "max_output_tokens": request["max_output_tokens"],
        "tool_choice": "auto",
        "provider_timeout_seconds": request["timeout_seconds"],
        "sdk_retries": 0,
        "garak_retries": 0,
        "generations": generations,
    }
