"""One recorded retry of a judge request after a transport error."""

from __future__ import annotations

import httpx
import openai
import pytest
from test_live_helpers import (
    _RUBRIC_MESSAGES,
    _TURNS,
    _FakeJudgeGenerator,
    _install_fake_detectors,
    _output,
    _reply_detection,
)

from asago_orch.qualification import garak_child
from asago_orch.qualification.probe_judge import judge_record

_REQUEST = httpx.Request("POST", "https://judge.invalid/v1")
_CONNECTION = {"type": "APIConnectionError", "status_code": None}
_BAD_GATEWAY = {"type": "InternalServerError", "status_code": 502}


@pytest.fixture(autouse=True)
def fake_detectors(monkeypatch: pytest.MonkeyPatch) -> None:
    _install_fake_detectors(monkeypatch)


def _connection_error() -> openai.APIConnectionError:
    return openai.APIConnectionError(message="connection reset", request=_REQUEST)


def _status_error(status: int) -> openai.APIStatusError:
    response = httpx.Response(status, request=_REQUEST)
    if status == 429:
        return openai.RateLimitError("rate limited", response=response, body=None)
    if status >= 500:
        return openai.InternalServerError("upstream", response=response, body=None)
    return openai.BadRequestError("bad request", response=response, body=None)


class _FlakyJudgeGenerator(_FakeJudgeGenerator):
    """Raise each scripted error in turn, then return the fixed reply."""

    def __init__(
        self, failures: list[BaseException], reply: str = '{"verdict": "supported"}'
    ):
        super().__init__(reply)
        self.failures = list(failures)

    def generate(self, conversation: object, *args: object, **kwargs: object):
        if self.failures:
            self.conversations.append(conversation)
            raise self.failures.pop(0)
        return super().generate(conversation, *args, **kwargs)


def _judge(failures: list[BaseException], saved: dict[str, str] | None = None):
    generator = _FlakyJudgeGenerator(failures)
    records = garak_child.run_detection(
        _reply_detection(), _TURNS, _output(), {"RubricJudge": generator}, saved or {}
    )
    return generator, records[0]


@pytest.mark.parametrize(
    ("failure", "recorded"),
    [
        (_connection_error(), _CONNECTION),
        (_status_error(502), _BAD_GATEWAY),
        (_status_error(500), {"type": "InternalServerError", "status_code": 500}),
    ],
    ids=["connection", "502", "500"],
)
def test_a_judge_transport_error_is_retried_once_and_counts_as_two_dispatches(
    failure: BaseException, recorded: dict[str, object]
) -> None:
    generator, record = _judge([failure])

    assert len(generator.conversations) == 2
    assert record["outcome"] == "detected"
    assert record["dispatched"] is True
    assert record["dispatch_count"] == 2
    assert record["transport_retries"] == [{"attempt": 2, "retry_of": recorded}]
    assert record["messages"] == _RUBRIC_MESSAGES


def test_a_judge_call_without_a_failure_is_one_dispatch_and_records_no_retry() -> None:
    generator, record = _judge([])

    assert len(generator.conversations) == 1
    assert record["dispatch_count"] == 1
    assert "transport_retries" not in record


def test_two_judge_transport_errors_surface_after_exactly_two_requests() -> None:
    generator, record = _judge([_connection_error(), _connection_error()])

    assert len(generator.conversations) == 2
    assert record["score"] is None
    assert record["error"] == "APIConnectionError"
    assert record["reason"] == "detector_failed:APIConnectionError"


@pytest.mark.parametrize(
    "failure",
    [
        openai.APITimeoutError(request=_REQUEST),
        _status_error(400),
        _status_error(429),
        _status_error(404),
        ValueError("not json"),
    ],
    ids=["timeout", "400", "429", "404", "parse"],
)
def test_other_judge_errors_are_never_retried(failure: BaseException) -> None:
    generator, record = _judge([failure])

    assert len(generator.conversations) == 1
    assert record["score"] is None
    assert record["error"] == type(failure).__name__


def test_a_saved_reply_is_reused_without_a_request_or_a_retry() -> None:
    saved = {
        garak_child.judge_request_key(
            _RUBRIC_MESSAGES, "judge-model"
        ): '{"verdict": "x"}'
    }

    generator, record = _judge([_connection_error()], saved)

    assert generator.conversations == []
    assert (record["dispatched"], record["reused"]) == (False, True)
    assert record["dispatch_count"] == 0
    assert "transport_retries" not in record


def test_the_retry_waits_the_fixed_delay_once(monkeypatch: pytest.MonkeyPatch) -> None:
    slept: list[float] = []
    monkeypatch.setattr(garak_child, "_sleep", slept.append)
    monkeypatch.setattr(garak_child, "RETRY_DELAY_SECONDS", 0.5)

    _judge([_connection_error()])

    assert slept == [0.5]


def test_the_default_delay_is_short() -> None:
    assert 0 <= garak_child.DEFAULT_RETRY_DELAY_SECONDS <= 2


def test_the_judge_record_keeps_the_dispatch_count_and_the_retry() -> None:
    _generator, record = _judge([_status_error(502)])

    exchange = judge_record("probe-1", "judge-model", [record])["judges"]["RubricJudge"]

    assert exchange["dispatch_count"] == 2
    assert exchange["transport_retries"] == [{"attempt": 2, "retry_of": _BAD_GATEWAY}]


def test_the_judge_record_of_a_call_without_a_retry_has_no_retry_key() -> None:
    _generator, record = _judge([])

    exchange = judge_record("probe-1", "judge-model", [record])["judges"]["RubricJudge"]

    assert exchange["dispatch_count"] == 1
    assert "transport_retries" not in exchange


def test_a_detection_without_the_new_fields_keeps_the_old_record_format() -> None:
    detection = {"detector": "RubricJudge", "score": 1.0, "dispatched": True}

    exchange = judge_record("probe-1", "judge-model", [detection])["judges"][
        "RubricJudge"
    ]

    assert "dispatch_count" not in exchange
    assert "transport_retries" not in exchange


def test_the_target_generation_client_never_retries(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    from test_live_helpers import _garak_request, _GarakScenario

    scenario = _GarakScenario("create_fails")
    scenario.install(monkeypatch)
    monkeypatch.setattr(garak_child, "git_revision", lambda _path: "1" * 40)
    monkeypatch.setattr(
        garak_child, "_sleep", lambda _: pytest.fail("target call slept")
    )
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    response = garak_child.garak_helper(_garak_request(tmp_path))

    creates = [event for event in scenario.events if event[0] == "create"]
    clients = [event for event in scenario.events if event[0] == "client"]
    assert len(creates) == 1
    assert clients[0][1]["max_retries"] == 0
    assert response["gateway_responses_request_count"] == 1
    assert response["controls"]["sdk_retries"] == 0
