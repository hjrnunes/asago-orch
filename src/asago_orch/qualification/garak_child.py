"""Garak-side edges of score probes: the detectors on one saved generation.

Execute runs Garak through the consumer's adapter (``garak_entry``); this
module keeps what score probes and orch share: the stimulus mode, the judge
request key and retry rule, and ``run_detection`` with ``RecordingGenerator``.
The probe child imports this module under the pinned Garak Python. Top-level
imports stay in the standard library; ``garak`` and ``openai`` load inside the
functions that need them.
"""

from __future__ import annotations

import hashlib
import json
import logging
import os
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


JUDGE_TURNS_FINAL = "final"
JUDGE_TURNS_ALL = "all"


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
                        # One request per ``generate`` call: the single retry
                        # after a transport error lives in ``RecordingGenerator``,
                        # where it is counted and recorded.
                        "max_retries": 0,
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
        fake_generator if fake_generator is not None else detector.evaluation_generator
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
