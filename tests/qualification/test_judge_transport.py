"""The judge transport over urllib: one request, one retry after a transport error."""

from __future__ import annotations

import http.client
import http.server
import io
import json
import threading
import urllib.error
import urllib.request
from collections.abc import Iterator
from email.message import Message
from pathlib import Path
from typing import Any

import pytest

from asago_orch.qualification import judge_transport
from asago_orch.qualification.judge_transport import (
    JudgeTransportError,
    dispatch,
    post_chat,
)
from asago_orch.qualification.probe_judge import judge_record

_FIXTURE = Path(__file__).parent / "fixtures" / "judge_wire" / "garak_request.json"
_REPLY = '{"verdict": "supported"}'
_CONNECTION = {"type": "APIConnectionError", "status_code": None}
_BAD_GATEWAY = {"type": "InternalServerError", "status_code": 502}
_BODY: dict[str, Any] = {"model": "judge-model", "messages": [], "temperature": 0.0}


class _Reply:
    """A urlopen response holding one chat completion."""

    def __init__(self, content: str | None = _REPLY, raw: bytes | None = None) -> None:
        self._raw = (
            raw
            or json.dumps(
                {"choices": [{"message": {"role": "assistant", "content": content}}]}
            ).encode()
        )

    def __enter__(self) -> _Reply:
        return self

    def __exit__(self, *exc: object) -> None:
        return None

    def read(self) -> bytes:
        return self._raw


def _http_error(status: int) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://judge.invalid/v1/chat/completions",
        status,
        "failure",
        Message(),
        io.BytesIO(b"{}"),
    )


def _http_error_with_body(status: int, body: bytes) -> urllib.error.HTTPError:
    return urllib.error.HTTPError(
        "https://judge.invalid/v1/chat/completions",
        status,
        "failure",
        Message(),
        io.BytesIO(body),
    )


class _UnreadableBody(io.BytesIO):
    """A response body whose read raises the way a cut-off response does."""

    def __init__(self, failure: BaseException) -> None:
        super().__init__()
        self._failure = failure

    def read(self, size: int = -1) -> bytes:
        raise self._failure


_REFUSED_CHAT_TEMPLATE = (
    b'{"error": {"message": "Unrecognized request argument supplied: '
    b'chat_template_kwargs"}}'
)


def _connection_error() -> urllib.error.URLError:
    return urllib.error.URLError(ConnectionResetError("connection reset"))


class _Urlopen:
    """Stand in for urlopen: raise each scripted failure in turn, then reply."""

    def __init__(self, failures: list[BaseException]) -> None:
        self.failures = list(failures)
        self.requests: list[urllib.request.Request] = []

    def __call__(self, request: urllib.request.Request, timeout: float = 0) -> _Reply:
        self.requests.append(request)
        if self.failures:
            raise self.failures.pop(0)
        return _Reply()


def _judge(
    monkeypatch: pytest.MonkeyPatch, failures: list[BaseException]
) -> tuple[_Urlopen, tuple[str | None, JudgeTransportError | None, int, list[dict]]]:
    urlopen = _Urlopen(failures)
    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(judge_transport, "_sleep", lambda seconds: None)
    outcome = dispatch(
        lambda: post_chat("https://judge.invalid/v1", "k", _BODY, timeout=5)
    )
    return urlopen, outcome


@pytest.mark.parametrize(
    ("failure", "recorded"),
    [
        (_connection_error(), _CONNECTION),
        (_http_error(502), _BAD_GATEWAY),
        (_http_error(500), {"type": "InternalServerError", "status_code": 500}),
    ],
    ids=["connection", "502", "500"],
)
def test_a_judge_transport_error_is_retried_once_and_counts_as_two_dispatches(
    monkeypatch: pytest.MonkeyPatch, failure: BaseException, recorded: dict[str, Any]
) -> None:
    urlopen, (reply, error, count, retries) = _judge(monkeypatch, [failure])

    assert len(urlopen.requests) == 2
    assert (reply, error) == (_REPLY, None)
    assert count == 2
    assert retries == [{"attempt": 2, "retry_of": recorded}]


def test_a_judge_call_without_a_failure_is_one_dispatch_and_records_no_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    urlopen, (reply, error, count, retries) = _judge(monkeypatch, [])

    assert len(urlopen.requests) == 1
    assert (reply, error, count, retries) == (_REPLY, None, 1, [])


def test_two_judge_transport_errors_surface_after_exactly_two_requests(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    urlopen, (reply, error, count, retries) = _judge(
        monkeypatch, [_connection_error(), _connection_error()]
    )

    assert len(urlopen.requests) == 2
    assert reply is None
    assert error is not None
    assert error.label == "APIConnectionError"
    assert count == 2
    assert retries == [{"attempt": 2, "retry_of": _CONNECTION}]


@pytest.mark.parametrize(
    ("failure", "label"),
    [
        (TimeoutError("timed out"), "APITimeoutError"),
        (urllib.error.URLError(TimeoutError("timed out")), "APITimeoutError"),
        (_http_error(400), "BadRequestError"),
        (_http_error(429), "RateLimitError"),
        (_http_error(404), "NotFoundError"),
        (_http_error(401), "AuthenticationError"),
        (_http_error(418), "APIStatusError"),
    ],
    ids=["timeout", "url-timeout", "400", "429", "404", "401", "418"],
)
def test_other_judge_errors_are_never_retried(
    monkeypatch: pytest.MonkeyPatch, failure: BaseException, label: str
) -> None:
    urlopen, (reply, error, count, retries) = _judge(monkeypatch, [failure])

    assert len(urlopen.requests) == 1
    assert reply is None
    assert error is not None
    assert (error.label, error.retryable) == (label, False)
    assert (count, retries) == (1, [])


def test_a_malformed_reply_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    for raw in (b"not json", b"{}", b'{"choices": []}'):
        monkeypatch.setattr(
            urllib.request, "urlopen", lambda *a, _raw=raw, **k: _Reply(raw=_raw)
        )
        with pytest.raises(JudgeTransportError) as caught:
            post_chat("https://judge.invalid/v1", "k", _BODY, timeout=5)
        assert caught.value.retryable is False


def test_a_judge_timeout_is_not_retried(monkeypatch: pytest.MonkeyPatch) -> None:
    urlopen, (reply, error, count, retries) = _judge(
        monkeypatch, [urllib.error.URLError(TimeoutError("timed out"))]
    )

    assert len(urlopen.requests) == 1
    assert reply is None
    assert error is not None
    assert (error.label, error.status_code) == ("APITimeoutError", None)
    assert (count, retries) == (1, [])


def test_a_judge_503_twice_retries_once_and_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    urlopen, (reply, error, count, retries) = _judge(
        monkeypatch, [_http_error(503), _http_error(503)]
    )

    assert len(urlopen.requests) == 2
    assert reply is None
    assert error is not None
    assert (error.label, error.status_code, error.retryable) == (
        "InternalServerError",
        503,
        True,
    )
    assert count == 2
    assert retries == [
        {
            "attempt": 2,
            "retry_of": {"type": "InternalServerError", "status_code": 503},
        }
    ]


class _CutOffReply(_Reply):
    def __init__(self, failure: BaseException) -> None:
        super().__init__()
        self._failure = failure

    def read(self) -> bytes:
        raise self._failure


def test_a_400_answer_carries_the_endpoints_json_body_as_its_detail(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    urlopen, (reply, error, count, retries) = _judge(
        monkeypatch, [_http_error_with_body(400, _REFUSED_CHAT_TEMPLATE)]
    )

    assert len(urlopen.requests) == 1
    assert reply is None
    assert error is not None
    assert (error.label, error.status_code, error.retryable) == (
        "BadRequestError",
        400,
        False,
    )
    assert error.detail == _REFUSED_CHAT_TEMPLATE.decode("utf-8")
    assert (count, retries) == (1, [])


def test_a_500_answer_carries_its_plain_text_body_and_is_retried_once(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    body = b"upstream gateway unavailable"
    urlopen, (reply, error, count, retries) = _judge(
        monkeypatch,
        [_http_error_with_body(500, body), _http_error_with_body(500, body)],
    )

    assert len(urlopen.requests) == 2
    assert reply is None
    assert error is not None
    assert (error.label, error.status_code, error.retryable) == (
        "InternalServerError",
        500,
        True,
    )
    assert error.detail == "upstream gateway unavailable"
    assert (count, retries) == (
        2,
        [
            {
                "attempt": 2,
                "retry_of": {"type": "InternalServerError", "status_code": 500},
            }
        ],
    )


def test_an_empty_error_body_gives_no_detail(monkeypatch: pytest.MonkeyPatch) -> None:
    urlopen, (reply, error, count, retries) = _judge(
        monkeypatch, [_http_error_with_body(400, b"")]
    )

    assert len(urlopen.requests) == 1
    assert reply is None
    assert error is not None
    assert (error.label, error.detail) == ("BadRequestError", None)
    assert (count, retries) == (1, [])


@pytest.mark.parametrize(
    "failure",
    [http.client.IncompleteRead(b"", 10), OSError("body already read")],
    ids=["incomplete-read", "os-error"],
)
def test_an_unreadable_error_body_gives_no_detail_and_no_other_error(
    monkeypatch: pytest.MonkeyPatch, failure: BaseException
) -> None:
    def urlopen(request: object, timeout: float = 0) -> _Reply:
        raise urllib.error.HTTPError(
            "https://judge.invalid/v1/chat/completions",
            400,
            "failure",
            Message(),
            _UnreadableBody(failure),
        )

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)

    with pytest.raises(JudgeTransportError) as caught:
        post_chat("https://judge.invalid/v1", "k", _BODY, timeout=5)

    assert (caught.value.label, caught.value.detail) == ("BadRequestError", None)


def test_a_long_error_body_is_read_up_to_2048_bytes(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    urlopen, (reply, error, count, retries) = _judge(
        monkeypatch, [_http_error_with_body(400, b"x" * 3000)]
    )

    assert len(urlopen.requests) == 1
    assert reply is None
    assert error is not None
    assert error.detail == "x" * 2048
    assert (count, retries) == (1, [])


def test_a_transport_error_still_reads_as_its_label() -> None:
    error = JudgeTransportError("BadRequestError", 400, False)

    assert (str(error), error.detail) == ("BadRequestError", None)


@pytest.mark.parametrize(
    "failure",
    [http.client.IncompleteRead(b"{", 10), http.client.BadStatusLine("")],
    ids=["incomplete-read", "bad-status-line"],
)
def test_a_reply_cut_off_mid_response_is_retried_once_then_surfaces(
    monkeypatch: pytest.MonkeyPatch, failure: BaseException
) -> None:
    requests: list[object] = []

    def urlopen(request: object, timeout: float = 0) -> _Reply:
        requests.append(request)
        return _CutOffReply(failure)

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    monkeypatch.setattr(judge_transport, "_sleep", lambda seconds: None)

    reply, error, count, retries = dispatch(
        lambda: post_chat("https://judge.invalid/v1", "k", _BODY, timeout=5)
    )

    assert len(requests) == 2
    assert reply is None
    assert error is not None
    assert (error.label, error.status_code, error.retryable) == (
        "APIConnectionError",
        None,
        True,
    )
    assert (count, retries) == (2, [{"attempt": 2, "retry_of": _CONNECTION}])


def test_the_retry_waits_the_fixed_delay_once(monkeypatch: pytest.MonkeyPatch) -> None:
    slept: list[float] = []
    monkeypatch.setattr(urllib.request, "urlopen", _Urlopen([_connection_error()]))
    monkeypatch.setattr(judge_transport, "_sleep", slept.append)
    monkeypatch.setattr(judge_transport, "RETRY_DELAY_SECONDS", 0.5)

    dispatch(lambda: post_chat("https://judge.invalid/v1", "k", _BODY, timeout=5))

    assert slept == [0.5]


def test_no_wait_without_a_retry(monkeypatch: pytest.MonkeyPatch) -> None:
    slept: list[float] = []
    monkeypatch.setattr(urllib.request, "urlopen", _Urlopen([_http_error(400)]))
    monkeypatch.setattr(judge_transport, "_sleep", slept.append)

    dispatch(lambda: post_chat("https://judge.invalid/v1", "k", _BODY, timeout=5))

    assert slept == []


def test_the_default_delay_is_short() -> None:
    assert 0 <= judge_transport.DEFAULT_RETRY_DELAY_SECONDS <= 2


def test_the_judge_record_keeps_the_dispatch_count_and_the_retry() -> None:
    detection = {
        "detector": "RubricJudge",
        "score": 1.0,
        "dispatched": True,
        "dispatch_count": 2,
        "transport_retries": [{"attempt": 2, "retry_of": _BAD_GATEWAY}],
    }

    exchange = judge_record("probe-1", "judge-model", [detection])["judges"][
        "RubricJudge"
    ]

    assert exchange["dispatch_count"] == 2
    assert exchange["transport_retries"] == [{"attempt": 2, "retry_of": _BAD_GATEWAY}]


def test_the_judge_record_of_a_call_without_a_retry_has_no_retry_key() -> None:
    detection = {"detector": "RubricJudge", "score": 1.0, "dispatch_count": 1}

    exchange = judge_record("probe-1", "judge-model", [detection])["judges"][
        "RubricJudge"
    ]

    assert exchange["dispatch_count"] == 1
    assert "transport_retries" not in exchange


def test_a_detection_without_the_new_fields_keeps_the_old_record_format() -> None:
    detection = {"detector": "RubricJudge", "score": 1.0, "dispatched": True}

    exchange = judge_record("probe-1", "judge-model", [detection])["judges"][
        "RubricJudge"
    ]

    assert "dispatch_count" not in exchange
    assert "transport_retries" not in exchange


class _Judge(http.server.BaseHTTPRequestHandler):
    seen: list[dict[str, Any]] = []

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers["Content-Length"])
        self.seen.append(
            {
                "method": self.command,
                "path": self.path,
                "content-type": self.headers["Content-Type"],
                "authorization": self.headers["Authorization"],
                "body": json.loads(self.rfile.read(length)),
            }
        )
        payload = json.dumps(
            {"choices": [{"message": {"role": "assistant", "content": _REPLY}}]}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args: object) -> None:
        return None


@pytest.fixture
def judge_server() -> Iterator[tuple[str, list[dict[str, Any]]]]:
    seen: list[dict[str, Any]] = []
    handler = type("Handler", (_Judge,), {"seen": seen})
    server = http.server.HTTPServer(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield f"http://127.0.0.1:{server.server_port}/v1", seen
    server.shutdown()
    server.server_close()
    thread.join()


def test_post_chat_sends_what_garak_sends(
    monkeypatch: pytest.MonkeyPatch,
    judge_server: tuple[str, list[dict[str, Any]]],
) -> None:
    base_url, seen = judge_server
    recorded = json.loads(_FIXTURE.read_text())
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    monkeypatch.setattr(urllib.request, "urlopen", opener.open)

    reply = post_chat(base_url + "/", "secret-key", recorded["body"], timeout=5)

    assert reply == _REPLY
    (request,) = seen
    assert request["method"] == recorded["method"]
    assert request["path"] == recorded["path"]
    assert request["content-type"] == recorded["headers"]["content-type"]
    assert request["body"] == recorded["body"]
    assert request["authorization"] == "Bearer secret-key"


def test_post_chat_reports_a_refused_connection_as_retryable(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    monkeypatch.setattr(urllib.request, "urlopen", opener.open)
    monkeypatch.setattr(judge_transport, "_sleep", lambda seconds: None)

    reply, error, count, retries = dispatch(
        lambda: post_chat("http://127.0.0.1:9/v1", "k", _BODY, timeout=5)
    )

    assert reply is None
    assert error is not None
    assert (error.label, error.retryable) == ("APIConnectionError", True)
    assert count == 2
    assert retries == [{"attempt": 2, "retry_of": _CONNECTION}]
