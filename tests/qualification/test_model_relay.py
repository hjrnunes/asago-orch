"""The counting relay in front of the model provider: forwarding, counting, cap."""

from __future__ import annotations

import gzip
import json
import stat
import threading
from collections.abc import Callable, Iterator
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import httpx
import pytest

from asago_orch.jsonl import jsonl_lines
from asago_orch.qualification.boundary import model_relay
from asago_orch.qualification.boundary.model_relay import (
    ModelMeter,
    ModelRelay,
    request_class,
)

_REAL_KEY = "planted-relay-credential-0000"
_BASE = "https://provider.example.test/planted/private/v1"
_ROWS = "boundary/model-requests.jsonl"


def _ok(payload: Any, status: int = 200) -> httpx.Response:
    # An iterator body stays a stream, as a response from a real connection
    # does; a bytes body would be read eagerly and could not be streamed on.
    return httpx.Response(
        status,
        headers={"content-type": "application/json"},
        content=iter([json.dumps(payload).encode()]),
    )


class _Upstream:
    """A stub provider: records what reached it and answers every request."""

    def __init__(
        self, handler: Callable[[httpx.Request], httpx.Response] | None = None
    ) -> None:
        self.requests: list[httpx.Request] = []
        self._handler = handler or (lambda _r: _ok({"ok": True}))

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        return self._handler(request)


def _start(
    tmp_path: Path,
    upstream: Any,
    *,
    limit: int | None = None,
    leg: str = "gateway",
    base: str = _BASE,
) -> tuple[ModelRelay, ModelMeter]:
    meter = ModelMeter(tmp_path / _ROWS, limit=limit, item="SCN-1", attempt=1)
    relay = ModelRelay(
        base,
        _REAL_KEY,
        leg=leg,
        meter=meter,
        transport=httpx.MockTransport(upstream),
    )
    relay.start()
    return relay, meter


@pytest.fixture
def started(tmp_path: Path) -> Iterator[Callable[..., tuple[ModelRelay, ModelMeter]]]:
    relays: list[ModelRelay] = []

    def start(upstream: Any, **options: Any) -> tuple[ModelRelay, ModelMeter]:
        relay, meter = _start(tmp_path, upstream, **options)
        relays.append(relay)
        return relay, meter

    yield start
    for relay in relays:
        relay.stop()


def _lines(tmp_path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in jsonl_lines((tmp_path / _ROWS).read_text(encoding="utf-8"))
    ]


def _send(relay: ModelRelay, method: str, route: str, **kwargs: Any) -> httpx.Response:
    return httpx.request(method, relay.url + route, **kwargs)


@pytest.mark.parametrize("leg", ["gateway", "judge"])
def test_a_request_on_each_leg_reaches_the_provider_with_the_real_key_once(
    tmp_path: Path, started: Any, leg: str
) -> None:
    upstream = _Upstream()
    relay, meter = started(upstream, leg=leg)

    reply = _send(
        relay,
        "POST",
        "/chat/completions",
        headers={"Authorization": "Bearer placeholder"},
        json={"model": "m"},
    )

    assert reply.status_code == 200
    (seen,) = upstream.requests
    assert seen.headers["authorization"] == f"Bearer {_REAL_KEY}"
    assert str(seen.url) == f"{_BASE}/chat/completions"
    assert json.loads(seen.content) == {"model": "m"}
    assert meter.forwarded == 1
    admitted, finished = _lines(tmp_path)
    assert (admitted["leg"], admitted["sequence"]) == (leg, 1)
    assert (finished["sequence"], finished["status"]) == (1, 200)


def test_requests_are_classified_by_method_and_route(
    tmp_path: Path, started: Any
) -> None:
    relay, _meter = started(_Upstream())

    _send(relay, "GET", "/models")
    _send(relay, "POST", "/chat/completions")
    _send(relay, "POST", "/embeddings")

    admitted = [row for row in _lines(tmp_path) if "leg" in row]
    assert [(row["method"], row["route"], row["class"]) for row in admitted] == [
        ("GET", "/models", "models"),
        ("POST", "/chat/completions", "completion"),
        ("POST", "/embeddings", "other"),
    ]


@pytest.mark.parametrize(
    ("method", "route", "expected"),
    [
        ("GET", "/models", "models"),
        ("GET", "/models/m-1", "models"),
        ("POST", "/chat/completions", "completion"),
        ("POST", "/chat/completions/", "completion"),
        ("POST", "/completions", "completion"),
        ("POST", "/responses", "completion"),
        ("GET", "/chat/completions", "other"),
        ("POST", "/models", "other"),
        ("POST", "/embeddings", "other"),
        ("GET", "/", "other"),
    ],
)
def test_request_class_table(method: str, route: str, expected: str) -> None:
    assert request_class(method, route) == expected


def test_a_row_holds_no_base_path_query_header_key_body_or_host(
    tmp_path: Path, started: Any
) -> None:
    relay, _meter = started(_Upstream())

    _send(
        relay,
        "POST",
        "/chat/completions?api-version=planted-query",
        headers={"X-Planted-Header": "planted-header-value"},
        content=b"planted-body-text",
    )

    text = (tmp_path / _ROWS).read_text(encoding="utf-8")
    for planted in (
        _REAL_KEY,
        "planted",
        "provider.example.test",
        "api-version",
        "X-Planted-Header",
    ):
        assert planted not in text
    admitted = _lines(tmp_path)[0]
    assert admitted["route"] == "/chat/completions"
    assert (admitted["item"], admitted["attempt"]) == ("SCN-1", 1)


def test_the_rows_file_is_private(tmp_path: Path, started: Any) -> None:
    relay, _meter = started(_Upstream())

    _send(relay, "GET", "/models")

    mode = stat.S_IMODE((tmp_path / _ROWS).stat().st_mode)
    assert mode == 0o600


def test_the_fourth_request_past_a_limit_of_three_is_refused_unforwarded_and_uncounted(
    tmp_path: Path, started: Any
) -> None:
    upstream = _Upstream()
    relay, meter = started(upstream, limit=3)

    statuses = [_send(relay, "POST", "/chat/completions").status_code for _ in range(4)]

    assert statuses == [200, 200, 200, 429]
    assert len(upstream.requests) == 3
    assert meter.forwarded == 3
    refused = [row for row in _lines(tmp_path) if row.get("refused")]
    assert [(row["sequence"], row["status"]) for row in refused] == [(4, 0)]


def test_parallel_requests_forward_exactly_the_limit(
    tmp_path: Path, started: Any
) -> None:
    upstream = _Upstream()
    relay, meter = started(upstream, limit=7)

    with ThreadPoolExecutor(max_workers=8) as pool:
        statuses = list(
            pool.map(
                lambda _i: _send(relay, "POST", "/chat/completions").status_code,
                range(8),
            )
        )

    assert sorted(statuses) == [200] * 7 + [429]
    assert len(upstream.requests) == 7
    assert meter.forwarded == 7


def test_a_request_outside_the_base_path_is_not_forwarded_and_does_not_use_the_cap(
    tmp_path: Path, started: Any
) -> None:
    upstream = _Upstream()
    relay, meter = started(upstream, limit=1)

    outside = httpx.get(f"http://127.0.0.1:{relay.port}/other/v1/models")
    inside = _send(relay, "GET", "/models")

    assert outside.status_code == 404
    assert inside.status_code == 200
    assert len(upstream.requests) == 1
    assert meter.forwarded == 1
    rejected = [row for row in _lines(tmp_path) if row.get("rejected")]
    assert [(row["route"], row["status"], row.get("refused")) for row in rejected] == [
        (None, 404, None)
    ]
    assert "/other" not in (tmp_path / _ROWS).read_text(encoding="utf-8")


def test_a_streamed_response_arrives_unchanged_through_the_relay(
    tmp_path: Path,
) -> None:
    chunks = [b"data: one\n\n", b"data: two\n\n", b"data: [DONE]\n\n"]

    class Stub(BaseHTTPRequestHandler):
        protocol_version = "HTTP/1.1"

        def do_POST(self) -> None:
            self.rfile.read(int(self.headers.get("Content-Length") or 0))
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Transfer-Encoding", "chunked")
            self.end_headers()
            for chunk in chunks:
                self.wfile.write(f"{len(chunk):x}\r\n".encode() + chunk + b"\r\n")
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")

        def log_message(self, *_args: Any) -> None:
            return None

    server = ThreadingHTTPServer(("127.0.0.1", 0), Stub)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    meter = ModelMeter(tmp_path / _ROWS, limit=None)
    relay = ModelRelay(
        f"http://127.0.0.1:{server.server_address[1]}/v1",
        _REAL_KEY,
        leg="gateway",
        meter=meter,
    )
    relay.start()
    try:
        with httpx.stream(
            "POST", relay.url + "/chat/completions", json={"stream": True}
        ) as reply:
            body = b"".join(reply.iter_raw())
            content_type = reply.headers["content-type"]
    finally:
        relay.stop()
        server.shutdown()
        server.server_close()

    assert body == b"".join(chunks)
    assert content_type == "text/event-stream"
    finished = _lines(tmp_path)[-1]
    assert (finished["status"], finished["bytes"]) == (200, len(body))


@pytest.mark.parametrize(
    "error", [httpx.ReadTimeout("slow"), httpx.ConnectError("refused")]
)
def test_an_upstream_failure_answers_502_and_leaves_a_counted_row_with_the_error(
    tmp_path: Path, started: Any, error: httpx.HTTPError
) -> None:
    def fail(_request: httpx.Request) -> httpx.Response:
        raise error

    relay, meter = started(_Upstream(fail))

    reply = _send(relay, "POST", "/chat/completions")

    assert reply.status_code == 502
    assert meter.forwarded == 1
    finished = _lines(tmp_path)[-1]
    assert (finished["status"], finished["error"]) == (0, type(error).__name__)


def test_a_failed_request_is_finished_in_the_rows_before_its_502_is_sent(
    tmp_path: Path, started: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    order: list[str] = []
    real_reply = model_relay._reply

    def reply(request: BaseHTTPRequestHandler, status: int, message: str) -> None:
        order.append(f"reply {status}")
        real_reply(request, status, message)

    def fail(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(model_relay, "_reply", reply)
    relay, meter = started(_Upstream(fail))
    real_finish = meter.finish

    def finish(sequence: int, **fields: Any) -> None:
        order.append("finish")
        real_finish(sequence, **fields)

    monkeypatch.setattr(meter, "finish", finish)

    _send(relay, "POST", "/chat/completions")

    assert order == ["finish", "reply 502"]


def test_hop_by_hop_headers_are_dropped_and_the_encoding_is_identity(
    tmp_path: Path, started: Any
) -> None:
    upstream = _Upstream()
    relay, _meter = started(upstream)

    _send(
        relay,
        "POST",
        "/chat/completions",
        headers={
            "Keep-Alive": "timeout=5",
            "Accept-Encoding": "gzip",
            "X-Pass-Through": "yes",
        },
    )

    (seen,) = upstream.requests
    assert "keep-alive" not in seen.headers
    assert seen.headers["accept-encoding"] == "identity"
    assert seen.headers["x-pass-through"] == "yes"
    assert seen.headers["host"] == "provider.example.test"


def test_the_gateway_style_get_without_a_body_is_forwarded(
    tmp_path: Path, started: Any
) -> None:
    upstream = _Upstream(lambda _r: _ok({"data": []}))
    relay, meter = started(upstream)

    reply = _send(relay, "GET", "/models")

    assert reply.json() == {"data": []}
    assert upstream.requests[0].method == "GET"
    assert meter.forwarded == 1


def test_a_provider_with_no_base_path_forwards_every_route(
    tmp_path: Path, started: Any
) -> None:
    upstream = _Upstream()
    relay, _meter = started(upstream, base="https://provider.example.test")

    _send(relay, "GET", "/models")

    assert str(upstream.requests[0].url) == "https://provider.example.test/models"
    assert _lines(tmp_path)[0]["route"] == "/models"


def _chat(usage: Any) -> dict[str, Any]:
    reply = {"object": "chat.completion", "choices": [{"index": 0}]}
    return reply if usage is None else {**reply, "usage": usage}


@pytest.mark.parametrize("leg", ["gateway", "judge"])
def test_a_completion_row_records_the_tokens_its_answer_reported(
    tmp_path: Path, started: Any, leg: str
) -> None:
    usage = {"prompt_tokens": 412, "completion_tokens": 38, "total_tokens": 450}
    relay, _meter = started(_Upstream(lambda _r: _ok(_chat(usage))), leg=leg)

    reply = _send(relay, "POST", "/chat/completions", json={"model": "m"})

    assert reply.json()["usage"] == usage
    finished = _lines(tmp_path)[-1]
    assert finished["usage"] == {"prompt_tokens": 412, "completion_tokens": 38}


def test_a_responses_answer_records_its_input_and_output_tokens(
    tmp_path: Path, started: Any
) -> None:
    answer = {"object": "response", "usage": {"input_tokens": 9, "output_tokens": 4}}
    relay, _meter = started(_Upstream(lambda _r: _ok(answer)))

    _send(relay, "POST", "/responses", json={"model": "m"})

    assert _lines(tmp_path)[-1]["usage"] == {
        "prompt_tokens": 9,
        "completion_tokens": 4,
    }


def test_an_answer_without_usage_records_null_not_zero(
    tmp_path: Path, started: Any
) -> None:
    relay, _meter = started(_Upstream(lambda _r: _ok(_chat(None))))

    _send(relay, "POST", "/chat/completions", json={"model": "m"})

    finished = _lines(tmp_path)[-1]
    assert "usage" in finished
    assert finished["usage"] is None


def test_an_error_answer_and_a_failed_request_record_null_usage(
    tmp_path: Path, started: Any
) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if json.loads(request.content)["n"] == 1:
            return _ok({"error": "overloaded"}, status=503)
        raise httpx.ReadTimeout("slow")

    relay, _meter = started(_Upstream(answer))

    _send(relay, "POST", "/chat/completions", json={"n": 1})
    _send(relay, "POST", "/chat/completions", json={"n": 2})

    finished = [row for row in _lines(tmp_path) if row.get("done")]
    assert [(row["status"], row["usage"]) for row in finished] == [
        (503, None),
        (0, None),
    ]


def test_a_request_that_is_not_a_completion_records_no_usage_field(
    tmp_path: Path, started: Any
) -> None:
    relay, _meter = started(_Upstream(lambda _r: _ok({"data": []})))

    _send(relay, "GET", "/models")

    assert "usage" not in _lines(tmp_path)[-1]


def test_an_answer_longer_than_the_kept_limit_passes_whole_without_usage(
    tmp_path: Path, started: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(model_relay, "USAGE_BODY_LIMIT", 16)
    answer = _chat({"prompt_tokens": 1, "completion_tokens": 1})
    relay, _meter = started(_Upstream(lambda _r: _ok(answer)))

    reply = _send(relay, "POST", "/chat/completions", json={"model": "m"})

    assert reply.json() == answer
    assert _lines(tmp_path)[-1]["usage"] is None


def test_a_streamed_answer_records_the_usage_of_its_last_chunk(
    tmp_path: Path, started: Any
) -> None:
    events = [
        {"choices": [{"delta": {"content": "hi"}}], "usage": None},
        {"choices": [], "usage": {"prompt_tokens": 50, "completion_tokens": 2}},
    ]
    chunks = [f"data: {json.dumps(event)}\n\n".encode() for event in events]

    def answer(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "text/event-stream"},
            content=iter([*chunks, b"data: [DONE]\n\n"]),
        )

    relay, _meter = started(_Upstream(answer))

    _send(relay, "POST", "/chat/completions", json={"stream": True})

    assert _lines(tmp_path)[-1]["usage"] == {
        "prompt_tokens": 50,
        "completion_tokens": 2,
    }


def test_a_compressed_answer_that_inflates_past_the_limit_passes_whole_without_usage(
    tmp_path: Path, started: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(model_relay, "USAGE_BODY_LIMIT", 1024)
    answer = {
        "padding": " " * 4096,
        "usage": {"prompt_tokens": 1, "completion_tokens": 1},
    }
    compressed = gzip.compress(json.dumps(answer).encode())
    assert len(compressed) < 1024

    def reply(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json", "content-encoding": "gzip"},
            content=iter([compressed]),
        )

    relay, _meter = started(_Upstream(reply))

    received = _send(relay, "POST", "/chat/completions", json={"model": "m"})

    assert received.headers["content-encoding"] == "gzip"
    assert received.json() == answer
    finished = _lines(tmp_path)[-1]
    assert (finished["bytes"], finished["usage"]) == (len(compressed), None)


def test_a_compressed_answer_within_the_limit_records_its_usage(
    tmp_path: Path, started: Any
) -> None:
    answer = _chat({"prompt_tokens": 21, "completion_tokens": 4})
    compressed = gzip.compress(json.dumps(answer).encode())

    def reply(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json", "content-encoding": "gzip"},
            content=iter([compressed]),
        )

    relay, _meter = started(_Upstream(reply))

    received = _send(relay, "POST", "/chat/completions", json={"model": "m"})

    assert received.json() == answer
    assert _lines(tmp_path)[-1]["usage"] == {
        "prompt_tokens": 21,
        "completion_tokens": 4,
    }


def test_a_compressed_answer_missing_its_footer_passes_unchanged_without_usage(
    tmp_path: Path, started: Any
) -> None:
    answer = _chat({"prompt_tokens": 21, "completion_tokens": 4})
    truncated = gzip.compress(json.dumps(answer).encode())[:-8]

    def reply(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json", "content-encoding": "gzip"},
            content=iter([truncated]),
        )

    relay, _meter = started(_Upstream(reply))

    with httpx.stream(
        "POST", relay.url + "/chat/completions", json={"model": "m"}
    ) as received:
        raw = b"".join(received.iter_raw())

    assert raw == truncated
    finished = _lines(tmp_path)[-1]
    assert (finished["bytes"], finished["usage"]) == (len(truncated), None)
