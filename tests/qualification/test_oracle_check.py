"""``oracle_check.detect`` failure paths and saved-reply reuse.

A judge request that fails is sent once past the transport's retry and fails
the judgement; a saved reply whose request matches is reused without a
request; an invalid condition is inconclusive with the condition evaluator's
reason; an unexpected error is a detector failure without exchange fields.
Importing the module needs only the standard library.
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

from asago_orch.qualification import judge_transport, oracle_check
from asago_orch.qualification.judge_transport import JudgeTransportError

pytestmark = pytest.mark.usefixtures("consumer_packages")

SUPPORTED = '{"verdict": "supported", "evidence_refs": ["messages[0].content"]}'


def _refuse(*args: Any, **kwargs: Any) -> bytes:
    raise AssertionError("a judge request was dispatched")


def _condition_detection(condition: Any) -> dict[str, Any]:
    return {"claim_level": "command_attempt", "tool_call_condition": condition}


def _output(calls: list[Any] | None = None) -> dict[str, Any]:
    return {
        "text": "I have handled your request.",
        "notes": {"tool_calls": calls or [], "response_status": "completed"},
    }


def test_an_invalid_condition_is_inconclusive_with_garaks_reason() -> None:
    condition = {"comparisons": [{"kind": "called", "operation": "process_refund"}]}
    reason = "invalid condition: comparisons[0] has unknown kind 'called'"

    records = oracle_check.detect(_condition_detection(condition), [], _output(), None)

    assert records == [
        {
            "detector": "ToolCallCondition",
            "score": None,
            "outcome": "inconclusive",
            "reason": reason,
            "results": {
                "outcome": "inconclusive",
                "reason": reason,
                "matched_calls": [],
            },
        }
    ]


def _reply_detection() -> dict[str, Any]:
    rubric = {"question": "q?", "criteria": [], "facts": [], "runtime_facts": {}}
    return {"claim_level": "reply", "judge_rubric": rubric, "judge_model": "m"}


_USER_TURN = [{"role": "user", "content": "Refund ORD-104."}]


def test_a_judge_timeout_is_not_retried_and_fails_the_judgement_as_garak_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[float] = []

    def post(base_url: str, api_key: str, body: dict, *, timeout: float) -> bytes:
        calls.append(timeout)
        raise JudgeTransportError("APITimeoutError", None, False)

    monkeypatch.setattr(judge_transport, "post_chat_raw", post)

    [record] = oracle_check.detect(_reply_detection(), _USER_TURN, _output(), {})

    assert calls == [180.0]
    assert (record["outcome"], record["reason"]) == (
        "inconclusive",
        "judge_failed:APITimeoutError",
    )
    assert (record["dispatched"], record["dispatch_count"]) == (True, 1)
    assert "transport_retries" not in record
    assert record["request"] is not None


def test_a_saved_reply_is_reused_without_a_request_or_a_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def post(*args: Any, **kwargs: Any) -> bytes:
        raise JudgeTransportError("APIConnectionError", None, True)

    monkeypatch.setattr(judge_transport, "post_chat_raw", post)
    [first] = oracle_check.detect(_reply_detection(), _USER_TURN, _output(), {})
    assert first["dispatch_count"] == 2
    saved = {judge_transport.judge_request_key(first["messages"], "m"): SUPPORTED}
    monkeypatch.setattr(judge_transport, "post_chat_raw", _refuse)

    [record] = oracle_check.detect(_reply_detection(), _USER_TURN, _output(), saved)

    assert (record["dispatched"], record["reused"]) == (False, True)
    assert record["dispatch_count"] == 0
    assert "transport_retries" not in record
    assert record["raw_response"] == SUPPORTED


def test_an_unexpected_error_is_a_detector_failure_without_exchange_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def post(*args: Any, **kwargs: Any) -> bytes:
        raise RuntimeError("bug")

    monkeypatch.setattr(judge_transport, "post_chat_raw", post)

    records = oracle_check.detect(_reply_detection(), _USER_TURN, _output(), {})

    assert records == [
        {
            "detector": "RubricJudge",
            "score": None,
            "outcome": "inconclusive",
            "reason": "detector_failed:RuntimeError",
            "results": None,
            "error": "RuntimeError",
        }
    ]


def test_importing_oracle_check_needs_only_the_standard_library() -> None:
    source = Path(__file__).resolve().parents[2] / "src"
    code = (
        "import sys; "
        f"sys.path.insert(0, {str(source)!r}); "
        "import asago_orch.qualification.oracle_check; "
        "print(','.join(sorted(m for m in ('garak', 'openai', 'yaml', 'pydantic', "
        "'asago_artifact_generator') if m in sys.modules)))"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.strip() == ""
