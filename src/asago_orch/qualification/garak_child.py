"""Garak-side edges of score probes: the detectors on one saved generation.

Execute runs Garak through the consumer's adapter (``garak_entry``); this
module keeps the Garak detection score probes run: ``run_detection`` with
``RecordingGenerator``. The probe child imports this module under the pinned
Garak Python. Top-level imports stay in the standard library and ``asago_orch``;
``garak`` and ``openai`` load inside the functions that need them.
"""

from __future__ import annotations

import logging
import os
import time
from pathlib import Path
from typing import Any

from asago_orch.pins import git_revision
from asago_orch.qualification import judge_transport
from asago_orch.qualification.judge_transport import (
    JUDGE_API_KEY_ENV,
    JUDGE_BASE_URL_ENV,
    judge_request_key,
    retryable_failure,
)
from asago_orch.qualification.model_limits import JUDGE_MAX_COMPLETION_TOKENS

# Garak logs at DEBUG on import, by default into one shared file in its data
# directory; this variable redirects that log.
GARAK_LOG_FILE_ENV = "GARAK_LOG_FILE"
DETECTION_OUTCOMES = {1.0: "detected", 0.0: "not_detected", None: "inconclusive"}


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


_sleep = time.sleep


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
        _sleep(judge_transport.RETRY_DELAY_SECONDS)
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
