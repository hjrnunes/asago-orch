"""Judge proxy: counts, caps, records, replays, and retries judge chat completions."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import openai
import pytest

from asago_orch.qualification.boundary.judge_proxy import (
    PLACEHOLDER_KEY,
    JudgeProxy,
    completion_body,
    judge_request_key,
    refused_requests,
)

_UPSTREAM = "https://judge.example.test/v1"
_KEY = "planted-judge-credential-0000"
_MODEL = "judge-model"
_MESSAGES = [
    {"role": "system", "content": "You judge."},
    {"role": "user", "content": '{"question": "q"}'},
]


class _Upstream:
    def __init__(self, *responses: Any) -> None:
        self.responses = list(responses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        response = self.responses.pop(0)
        if isinstance(response, Exception):
            raise response
        return response


def _reply(content: str) -> httpx.Response:
    return httpx.Response(200, json=completion_body(content, _MODEL))


def _client(proxy: JudgeProxy) -> openai.OpenAI:
    return openai.OpenAI(base_url=proxy.url, api_key=PLACEHOLDER_KEY, max_retries=0)


def _judge(proxy: JudgeProxy) -> str | None:
    response = _client(proxy).chat.completions.create(
        model=_MODEL,
        messages=_MESSAGES,
        temperature=0.0,
        extra_body={"chat_template_kwargs": {"enable_thinking": False}},
    )
    return response.choices[0].message.content


def _proxy(upstream: _Upstream | None, **kwargs: Any) -> JudgeProxy:
    return JudgeProxy(
        upstream=(_UPSTREAM, _KEY) if upstream is not None else None,
        transport=httpx.MockTransport(upstream) if upstream is not None else None,
        **kwargs,
    )


def test_a_judge_request_reaches_the_upstream_with_the_real_key() -> None:
    upstream = _Upstream(_reply('{"verdict": "supported"}'))

    with _proxy(upstream) as proxy:
        assert proxy.url == f"http://127.0.0.1:{proxy.port}"
        assert _judge(proxy) == '{"verdict": "supported"}'

    (sent,) = upstream.requests
    assert str(sent.url) == f"{_UPSTREAM}/chat/completions"
    assert sent.headers["authorization"] == f"Bearer {_KEY}"
    assert PLACEHOLDER_KEY not in json.dumps(dict(sent.headers))
    body = json.loads(sent.content)
    assert body["messages"] == _MESSAGES
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    (exchange,) = proxy.exchanges()
    assert exchange == {
        "sequence": 1,
        "key": judge_request_key(_MESSAGES, _MODEL),
        "model": _MODEL,
        "messages": _MESSAGES,
        "source": "upstream",
        "status": 200,
        "reply": '{"verdict": "supported"}',
        "error": None,
        "attempt": 1,
    }
    assert proxy.upstream_calls() == 1


def test_a_saved_reply_is_served_without_an_upstream_call() -> None:
    upstream = _Upstream()
    saved = {judge_request_key(_MESSAGES, _MODEL): '{"verdict": "contradicted"}'}

    with _proxy(upstream, saved=saved) as proxy:
        first = _judge(proxy)
        second = _judge(proxy)

    assert first == second == '{"verdict": "contradicted"}'
    assert upstream.requests == []
    assert [e["source"] for e in proxy.exchanges()] == ["replay", "replay"]
    assert proxy.upstream_calls() == 0


def test_a_miss_without_an_upstream_fails_without_a_retry() -> None:
    with _proxy(None) as proxy:
        with pytest.raises(openai.NotFoundError):
            _judge(proxy)

    (exchange,) = proxy.exchanges()
    assert (exchange["source"], exchange["status"]) == ("miss", 404)


def test_an_upstream_server_error_is_retried_once_and_both_exchanges_recorded() -> None:
    upstream = _Upstream(
        httpx.Response(503, json={"error": {"message": "busy"}}),
        _reply('{"verdict": "supported"}'),
    )

    with _proxy(upstream, retry_delay=0) as proxy:
        assert _judge(proxy) == '{"verdict": "supported"}'

    assert len(upstream.requests) == 2
    first, second = proxy.exchanges()
    assert (first["attempt"], first["status"], first["reply"]) == (1, 503, None)
    assert (second["attempt"], second["status"]) == (2, 200)
    assert first["key"] == second["key"] == judge_request_key(_MESSAGES, _MODEL)
    assert proxy.upstream_calls() == 2
    # The tool made one judge request; the proxy's retry is not another.
    assert proxy.request_count() == 1


def test_an_upstream_transport_error_is_retried_once() -> None:
    upstream = _Upstream(httpx.ConnectError("refused"), _reply("{}"))

    with _proxy(upstream, retry_delay=0) as proxy:
        assert _judge(proxy) == "{}"

    first, second = proxy.exchanges()
    assert (first["attempt"], first["status"], first["error"]) == (
        1,
        None,
        "ConnectError",
    )
    assert (second["attempt"], second["status"]) == (2, 200)


def test_a_second_failure_passes_back_as_the_tool_would_see_it() -> None:
    upstream = _Upstream(httpx.ConnectError("refused"), httpx.Response(502, text="x"))

    with _proxy(upstream, retry_delay=0) as proxy:
        with pytest.raises(openai.InternalServerError) as raised:
            _judge(proxy)

    assert raised.value.status_code == 502
    assert [e["attempt"] for e in proxy.exchanges()] == [1, 2]


def test_an_upstream_transport_error_after_the_retry_reaches_the_tool_unanswered() -> (
    None
):
    upstream = _Upstream(httpx.ConnectError("refused"), httpx.ConnectError("again"))

    with _proxy(upstream, retry_delay=0) as proxy:
        with pytest.raises(openai.APIConnectionError):
            _judge(proxy)

    assert [e["error"] for e in proxy.exchanges()] == ["ConnectError", "ConnectError"]


@pytest.mark.parametrize(
    "first",
    [
        httpx.Response(400, json={"error": {"message": "bad"}}),
        httpx.Response(429, json={"error": {"message": "slow down"}}),
        httpx.ReadTimeout("slow"),
    ],
    ids=["4xx", "429", "timeout"],
)
def test_a_client_error_or_a_timeout_is_not_retried(first: Any) -> None:
    upstream = _Upstream(first, _reply("{}"))

    with _proxy(upstream, retry_delay=0) as proxy:
        with pytest.raises((openai.APIStatusError, openai.APIConnectionError)):
            _judge(proxy)

    assert len(upstream.requests) == 1
    assert [e["attempt"] for e in proxy.exchanges()] == [1]


def test_records_name_no_upstream_endpoint_or_key(tmp_path: Path) -> None:
    echo = f"rejected by {_UPSTREAM} for key {_KEY}"
    upstream = _Upstream(httpx.Response(400, json={"error": {"message": echo}}))

    with _proxy(upstream) as proxy:
        with pytest.raises(openai.BadRequestError):
            _judge(proxy)
    path = proxy.write_exchanges(tmp_path)

    assert path == tmp_path / "boundary" / "judge-exchanges.jsonl"
    assert path.stat().st_mode & 0o777 == 0o600
    text = path.read_text()
    for planted in (_KEY, _UPSTREAM, "judge.example.test"):
        assert planted not in text
    assert json.loads(text)["status"] == 400


def test_a_body_that_is_not_a_chat_request_is_recorded_with_no_key() -> None:
    with _proxy(None) as proxy:
        response = httpx.post(f"{proxy.url}/chat/completions", content=b"not json")

    assert response.status_code == 404
    assert proxy.exchanges()[0]["key"] is None


def test_a_request_past_the_cap_is_refused_unforwarded_and_recorded(
    tmp_path: Path,
) -> None:
    upstream = _Upstream(
        _reply('{"verdict": "supported"}'), _reply('{"verdict": "supported"}')
    )

    with _proxy(upstream, limit=2) as proxy:
        assert _judge(proxy) == _judge(proxy) == '{"verdict": "supported"}'
        with pytest.raises(openai.RateLimitError, match="judge cap reached"):
            _judge(proxy)

    # The third request never reached the model, nor earned a retry.
    assert len(upstream.requests) == 2
    assert proxy.upstream_calls() == 2
    *_forwarded, refused = proxy.exchanges()
    assert refused == {
        "sequence": 3,
        "key": judge_request_key(_MESSAGES, _MODEL),
        "model": _MODEL,
        "messages": _MESSAGES,
        "source": "refused",
        "status": 429,
        "reply": None,
        "error": None,
        "attempt": 1,
    }
    # A refused request is no judge request of the run; it is counted apart.
    assert proxy.request_count() == 2
    assert proxy.refused_count() == 1
    proxy.write_exchanges(tmp_path)
    assert refused_requests(tmp_path) == 1


def test_the_cap_refuses_a_saved_reply_too() -> None:
    saved = {judge_request_key(_MESSAGES, _MODEL): '{"verdict": "contradicted"}'}

    with _proxy(_Upstream(), saved=saved, limit=1) as proxy:
        assert _judge(proxy) == '{"verdict": "contradicted"}'
        with pytest.raises(openai.RateLimitError):
            _judge(proxy)

    assert [e["source"] for e in proxy.exchanges()] == ["replay", "refused"]


def test_a_proxy_without_a_cap_refuses_nothing(tmp_path: Path) -> None:
    upstream = _Upstream(*(_reply("{}") for _ in range(4)))

    with _proxy(upstream) as proxy:
        for _ in range(4):
            _judge(proxy)

    assert proxy.request_count() == 4 and proxy.refused_count() == 0
    assert refused_requests(tmp_path) == 0
