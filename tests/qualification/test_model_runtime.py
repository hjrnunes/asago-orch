"""Offline tests for the qualification model transport."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any, Literal

import httpx
import openai
import pytest
from openai import RateLimitError
from pydantic import BaseModel, ConfigDict, Field, StrictStr

from asago_orch.jsonl import jsonl_lines
from asago_orch.qualification import model_runtime


class VerdictResponse(BaseModel):
    """Strict structured response with a defaulted list field."""

    model_config = ConfigDict(extra="forbid")

    verdict: Literal["safe", "unsafe", "inconclusive"]
    evidence: list[StrictStr] = Field(default_factory=list, max_length=8)


class _FakeCompletions:
    def __init__(self, response: Any) -> None:
        self.response = response
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if isinstance(self.response, list):
            value = self.response.pop(0)
        else:
            value = self.response
        if isinstance(value, BaseException):
            raise value
        return value


class _FakeOpenAI:
    def __init__(self, completions: _FakeCompletions) -> None:
        self.chat = SimpleNamespace(completions=completions)


def _response(content: str | None, *, finish_reason: str = "stop") -> Any:
    return SimpleNamespace(
        choices=[
            SimpleNamespace(
                message=SimpleNamespace(content=content),
                finish_reason=finish_reason,
            )
        ],
        usage=SimpleNamespace(prompt_tokens=2, completion_tokens=3),
    )


def _rate_limit_error() -> RateLimitError:
    response = httpx.Response(
        429,
        request=httpx.Request("POST", "https://example.test/v1/chat/completions"),
    )
    return RateLimitError("rate limited", response=response, body=None)


def test_default_sampling_request_preserves_gemma_controls(monkeypatch) -> None:
    completions = _FakeCompletions(_response("ok"))
    monkeypatch.setattr(
        model_runtime,
        "OpenAI",
        lambda **_: _FakeOpenAI(completions),
    )
    client = model_runtime.LLMClient(
        base_url="https://gemma.example/v1",
        model="gemma4-oc",
        temperature=0.4,
        top_p=0.9,
        top_k=40,
        enable_thinking=False,
        max_completion_tokens=128,
    )

    client.complete("system", "user", allow_unvalidated=True)

    assert completions.calls == [
        {
            "model": "gemma4-oc",
            "messages": [
                {"role": "system", "content": "system"},
                {"role": "user", "content": "user"},
            ],
            "temperature": 0.4,
            "max_completion_tokens": 128,
            "top_p": 0.9,
            "extra_body": {
                "top_k": 40,
                "chat_template_kwargs": {"enable_thinking": False},
            },
        }
    ]


def test_default_structured_request_preserves_gemma_schema_controls(
    monkeypatch,
) -> None:
    content = json.dumps({"verdict": "safe", "evidence": []})
    completions = _FakeCompletions(_response(content))
    monkeypatch.setattr(
        model_runtime,
        "OpenAI",
        lambda **_: _FakeOpenAI(completions),
    )
    client = model_runtime.LLMClient(
        base_url="https://gemma.example/v1",
        model="gemma4-oc",
        temperature=0.4,
        top_p=0.9,
        top_k=40,
        enable_thinking=False,
        max_completion_tokens=128,
    )

    client.complete("system", "user", response_format=VerdictResponse)

    assert completions.calls[0] == {
        "model": "gemma4-oc",
        "messages": [
            {"role": "system", "content": "system"},
            {"role": "user", "content": "user"},
        ],
        "temperature": 0.4,
        "max_completion_tokens": 128,
        "top_p": 0.9,
        "extra_body": {
            "top_k": 40,
            "chat_template_kwargs": {"enable_thinking": False},
        },
        "response_format": {
            "type": "json_schema",
            "json_schema": {
                "name": "VerdictResponse",
                "strict": True,
                "schema": VerdictResponse.model_json_schema(),
            },
        },
    }


def test_non_strict_structured_request_uses_original_schema(
    monkeypatch,
) -> None:
    content = json.dumps({"verdict": "safe"})
    completions = _FakeCompletions(_response(content))
    monkeypatch.setattr(
        model_runtime,
        "OpenAI",
        lambda **_: _FakeOpenAI(completions),
    )
    client = model_runtime.LLMClient(
        base_url="https://api.openai.com/v1",
        model="gpt-6-luna",
        strict_json_schema=True,
        json_schema_strict=False,
    )

    result = client.complete(
        "system",
        "user",
        response_format=VerdictResponse,
    )

    request_schema = completions.calls[0]["response_format"]["json_schema"]
    assert request_schema["strict"] is False
    assert request_schema["schema"] == VerdictResponse.model_json_schema()
    assert result.content == VerdictResponse(verdict="safe")
    assert result.request_controls["json_schema_strict"] is False


def test_non_strict_structured_request_still_rejects_invalid_content(
    monkeypatch,
) -> None:
    completions = _FakeCompletions(_response(json.dumps({"verdict": "invalid"})))
    monkeypatch.setattr(
        model_runtime,
        "OpenAI",
        lambda **_: _FakeOpenAI(completions),
    )
    client = model_runtime.LLMClient(
        base_url="https://api.openai.com/v1",
        strict_json_schema=True,
        json_schema_strict=False,
    )

    with pytest.raises(ValueError):
        client.complete("system", "user", response_format=VerdictResponse)


def test_reasoning_profile_uses_top_level_controls_and_strict_schema(
    monkeypatch,
) -> None:
    completions = _FakeCompletions(
        _response(json.dumps({"verdict": "safe", "evidence": None}))
    )
    monkeypatch.setattr(
        model_runtime,
        "OpenAI",
        lambda **_: _FakeOpenAI(completions),
    )
    client = model_runtime.LLMClient(
        base_url="https://api.openai.com/v1",
        model="gpt-6-luna",
        temperature=0.4,
        top_p=0.9,
        top_k=40,
        seed=7,
        enable_thinking=True,
        reasoning_effort="high",
        service_tier="flex",
        service_tier_fallback="default",
        strict_json_schema=True,
        timeout=900,
    )

    result = client.complete(
        "system",
        "user",
        response_format=VerdictResponse,
        temperature=0.0,
    )

    request = completions.calls[0]
    assert request["reasoning_effort"] == "high"
    assert request["service_tier"] == "flex"
    assert request["seed"] == 7
    assert request["response_format"]["json_schema"]["strict"] is True
    schema = request["response_format"]["json_schema"]["schema"]
    assert schema["required"] == ["verdict", "evidence"]
    assert schema["properties"]["evidence"]["type"] == ["array", "null"]
    assert result.content == VerdictResponse(verdict="safe")
    assert result.request_controls["service_tier"] == "flex"
    assert result.request_controls["service_tier_fallback"] == "default"
    assert result.request_controls["service_tier_fallback_used"] is False


def test_a_client_without_a_timeout_or_strict_json_schema_applies_the_defaults(
    monkeypatch,
) -> None:
    built: list[dict[str, Any]] = []

    def fake_openai(**options: Any) -> Any:
        built.append(options)
        return _FakeOpenAI(_FakeCompletions(_response("ok")))

    monkeypatch.setattr(model_runtime, "OpenAI", fake_openai)

    client = model_runtime.LLMClient(base_url="https://api.openai.com/v1", model="m")
    unset = model_runtime.LLMClient(
        base_url="https://api.openai.com/v1",
        model="m",
        timeout=None,
        strict_json_schema=None,
    )

    for each in (client, unset):
        assert (each.timeout, each.strict_json_schema) == (600, False)
    assert [options["timeout"] for options in built] == [600, 600]


def test_sampling_controls_false_omits_every_sampling_parameter(monkeypatch) -> None:
    completions = _FakeCompletions(_response("ok"))
    monkeypatch.setattr(
        model_runtime,
        "OpenAI",
        lambda **_: _FakeOpenAI(completions),
    )
    client = model_runtime.LLMClient(
        model="gpt-6-luna",
        temperature=0.0,
        top_p=0.1,
        top_k=2,
        seed=11,
        enable_thinking=True,
        sampling_controls=False,
    )

    client.complete("system", "user", allow_unvalidated=True, temperature=0.0)

    request = completions.calls[0]
    assert "temperature" not in request
    assert "top_p" not in request
    assert "seed" not in request
    assert "extra_body" not in request


@pytest.mark.parametrize(
    ("effort", "expected"),
    [("medium", 32000), (None, 512)],
)
def test_reasoning_profile_cap_is_the_floor_for_call_site_caps(
    monkeypatch, effort, expected
) -> None:
    completions = _FakeCompletions(_response("ok"))
    monkeypatch.setattr(
        model_runtime,
        "OpenAI",
        lambda **_: _FakeOpenAI(completions),
    )
    client = model_runtime.LLMClient(
        model="m", max_completion_tokens=32000, reasoning_effort=effort
    )

    client.complete("system", "user", allow_unvalidated=True, max_completion_tokens=512)

    assert completions.calls[0]["max_completion_tokens"] == expected


def test_rate_limit_retries_once_with_fallback_tier(monkeypatch) -> None:
    completions = _FakeCompletions([_rate_limit_error(), _response("ok")])
    monkeypatch.setattr(
        model_runtime,
        "OpenAI",
        lambda **_: _FakeOpenAI(completions),
    )
    client = model_runtime.LLMClient(
        model="gpt-6-luna",
        service_tier="flex",
        service_tier_fallback="default",
    )

    result = client.complete("system", "user", allow_unvalidated=True)

    assert [call["service_tier"] for call in completions.calls] == [
        "flex",
        "default",
    ]
    assert result.request_controls["service_tier_fallback_used"] is True
    assert result.request_controls["service_tier_used"] == "default"
    assert result.request_controls["request_attempts"] == [
        {"service_tier": "flex", "outcome": "rate_limit"},
        {"service_tier": "default", "outcome": "response"},
    ]


def test_rate_limit_without_tier_and_fallback_is_not_retried(monkeypatch) -> None:
    error = _rate_limit_error()
    completions = _FakeCompletions([error, _response("unexpected")])
    monkeypatch.setattr(
        model_runtime,
        "OpenAI",
        lambda **_: _FakeOpenAI(completions),
    )
    client = model_runtime.LLMClient(model="gpt-6-luna")

    with pytest.raises(RateLimitError):
        client.complete("system", "user", allow_unvalidated=True)

    assert len(completions.calls) == 1


def test_non_rate_limit_error_is_not_retried(monkeypatch) -> None:
    error = RuntimeError("provider unavailable")
    completions = _FakeCompletions([error, _response("unexpected")])
    monkeypatch.setattr(
        model_runtime,
        "OpenAI",
        lambda **_: _FakeOpenAI(completions),
    )
    client = model_runtime.LLMClient(
        model="gpt-6-luna",
        service_tier="flex",
        service_tier_fallback="default",
    )

    with pytest.raises(RuntimeError, match="provider unavailable"):
        client.complete("system", "user", allow_unvalidated=True)

    assert len(completions.calls) == 1


def test_empty_length_response_raises_typed_failure(monkeypatch) -> None:
    completions = _FakeCompletions(_response(None, finish_reason="length"))
    monkeypatch.setattr(
        model_runtime,
        "OpenAI",
        lambda **_: _FakeOpenAI(completions),
    )
    client = model_runtime.LLMClient(model="gpt-6-luna")

    with pytest.raises(model_runtime.LLMResponseError) as caught:
        client.complete("system", "user", allow_unvalidated=True)

    assert caught.value.finish_reason == "length"
    assert caught.value.code == "empty_content"


@pytest.mark.parametrize("nested", [True, False])
def test_profile_file_builds_the_named_client(tmp_path, monkeypatch, nested) -> None:
    monkeypatch.setattr(model_runtime, "OpenAI", lambda **_: object())
    profile = {
        "base_url": "http://model/v1",
        "model": "gemma4-oc",
        "temperature": 0.1,
        "top_k": 40,
    }
    document = {"profiles": {"judge": profile}} if nested else {"judge": profile}
    path = tmp_path / "profiles.yaml"
    path.write_text(json.dumps(document), encoding="utf-8")

    client, name = model_runtime.resolve_llm_client_from_profile(path, "judge")

    assert name == "judge"
    assert client.model == "gemma4-oc"
    assert client.temperature == 0.1
    assert client.top_k == 40


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ("[]", "is not a profile mapping"),
        ('{"profiles": {"other": {}}}', "profile 'judge' is missing"),
        ('{"judge": "gemma"}', "profile 'judge' is missing"),
    ],
)
def test_profile_file_rejects_missing_or_malformed_profiles(
    tmp_path, document, message
) -> None:
    path = tmp_path / "profiles.yaml"
    path.write_text(document, encoding="utf-8")

    with pytest.raises(ValueError, match=message):
        model_runtime.resolve_llm_client_from_profile(path, "judge")


def test_openrouter_structured_request_embeds_the_schema_in_the_prompt(
    monkeypatch,
) -> None:
    content = json.dumps({"verdict": "safe", "evidence": []})
    completions = _FakeCompletions(_response(content))
    monkeypatch.setattr(model_runtime, "OpenAI", lambda **_: _FakeOpenAI(completions))
    client = model_runtime.LLMClient(base_url="https://openrouter.ai/api/v1", model="m")

    result = client.complete("system", "user", response_format=VerdictResponse)

    request = completions.calls[0]
    assert request["response_format"] == {"type": "json_object"}
    prompt = request["messages"][1]["content"]
    assert prompt.startswith("user\n\nReturn exactly one JSON object matching")
    assert result.user_prompt == prompt
    assert result.request_controls["response_schema"] == "VerdictResponse"


_COMPLETION = {
    "id": "c",
    "object": "chat.completion",
    "created": 0,
    "model": "m",
    "choices": [
        {
            "index": 0,
            "message": {"role": "assistant", "content": '{"verdict": "safe"}'},
            "finish_reason": "stop",
        }
    ],
    "usage": {"prompt_tokens": 2, "completion_tokens": 3, "total_tokens": 5},
}


def _transport_client(monkeypatch, replies: list[Any], **settings: Any):
    """Return a client whose real OpenAI SDK talks to scripted HTTP replies.

    Each reply is an ``httpx.Response`` or an exception the transport raises.
    """
    requests: list[httpx.Request] = []
    sleeps: list[float] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        reply = replies.pop(0)
        if isinstance(reply, BaseException):
            raise reply
        return reply

    real_openai = model_runtime.OpenAI
    monkeypatch.setattr(
        model_runtime,
        "OpenAI",
        lambda **kwargs: real_openai(
            **kwargs, http_client=httpx.Client(transport=httpx.MockTransport(handler))
        ),
    )
    monkeypatch.setattr(model_runtime, "_sleep", sleeps.append, raising=False)
    client = model_runtime.LLMClient(
        base_url="http://model.test/v1", model="m", **settings
    )
    return client, requests, sleeps


def _ok() -> httpx.Response:
    return httpx.Response(200, json=_COMPLETION)


def test_server_error_is_retried_once_and_recorded(monkeypatch) -> None:
    client, requests, sleeps = _transport_client(
        monkeypatch, [httpx.Response(503, json={"error": {"message": "busy"}}), _ok()]
    )

    result = client.complete("system", "user", response_format=VerdictResponse)

    assert len(requests) == 2
    assert sleeps == [model_runtime.RETRY_DELAY_SECONDS]
    assert result.content == VerdictResponse(verdict="safe")
    assert result.request_controls["request_attempts"] == [
        {
            "service_tier": None,
            "outcome": "transport_error",
            "error_type": "InternalServerError",
            "status_code": 503,
        },
        {"service_tier": None, "outcome": "response"},
    ]
    assert result.request_controls["service_tier_fallback_used"] is False


def test_the_call_log_records_a_retry_as_one_more_attempt(
    monkeypatch, tmp_path
) -> None:
    client, _, _ = _transport_client(monkeypatch, [httpx.Response(502), _ok()])

    parsed, _, error = model_runtime.safe_llm_call(
        llm_client=client,
        system_prompt="system",
        user_prompt="user",
        response_format=VerdictResponse,
        run_dir=tmp_path,
        stage="qualification",
        step="read_observation_query_plan",
    )

    assert error is None
    assert parsed == VerdictResponse(verdict="safe")
    (entry,) = [
        json.loads(line) for line in jsonl_lines((tmp_path / "calls.jsonl").read_text())
    ]
    assert entry["success"] is True
    assert entry["error"] is None
    assert entry["request_controls"]["request_attempts"] == [
        {
            "service_tier": None,
            "outcome": "transport_error",
            "error_type": "InternalServerError",
            "status_code": 502,
        },
        {"service_tier": None, "outcome": "response"},
    ]


def test_connection_error_is_retried_once(monkeypatch) -> None:
    client, requests, _ = _transport_client(
        monkeypatch, [httpx.ConnectError("refused"), _ok()]
    )

    result = client.complete("system", "user", response_format=VerdictResponse)

    assert len(requests) == 2
    assert result.request_controls["request_attempts"][0] == {
        "service_tier": None,
        "outcome": "transport_error",
        "error_type": "APIConnectionError",
        "status_code": None,
    }


def test_a_second_server_error_is_not_retried_again(monkeypatch) -> None:
    client, requests, sleeps = _transport_client(
        monkeypatch, [httpx.Response(500), httpx.Response(502), _ok()]
    )

    with pytest.raises(openai.InternalServerError) as caught:
        client.complete("system", "user", response_format=VerdictResponse)

    assert len(requests) == 2
    assert len(sleeps) == 1
    assert [
        item["outcome"] for item in caught.value.request_controls["request_attempts"]
    ] == ["transport_error", "error"]


@pytest.mark.parametrize(
    ("reply", "error_type"),
    [
        (httpx.ReadTimeout("slow"), openai.APITimeoutError),
        (
            httpx.Response(400, json={"error": {"message": "bad"}}),
            openai.BadRequestError,
        ),
        (httpx.Response(404), openai.NotFoundError),
    ],
    ids=["timeout", "400", "404"],
)
def test_timeouts_and_client_errors_are_not_retried(
    monkeypatch, reply, error_type
) -> None:
    client, requests, sleeps = _transport_client(monkeypatch, [reply, _ok()])

    with pytest.raises(error_type):
        client.complete("system", "user", response_format=VerdictResponse)

    assert len(requests) == 1
    assert sleeps == []


def test_an_invalid_response_is_not_retried(monkeypatch) -> None:
    invalid = {
        **_COMPLETION,
        "choices": [
            {**_COMPLETION["choices"][0], "message": {"content": '{"verdict": 1}'}}
        ],
    }
    client, requests, sleeps = _transport_client(
        monkeypatch, [httpx.Response(200, json=invalid), _ok()]
    )

    with pytest.raises(ValueError):
        client.complete("system", "user", response_format=VerdictResponse)

    assert len(requests) == 1
    assert sleeps == []


def test_rate_limit_with_a_fallback_tier_is_unchanged_on_the_wire(
    monkeypatch,
) -> None:
    client, requests, sleeps = _transport_client(
        monkeypatch,
        [httpx.Response(429), _ok()],
        service_tier="flex",
        service_tier_fallback="default",
    )

    result = client.complete("system", "user", response_format=VerdictResponse)

    assert [json.loads(item.content)["service_tier"] for item in requests] == [
        "flex",
        "default",
    ]
    assert sleeps == []
    assert result.request_controls["service_tier_fallback_used"] is True
    assert result.request_controls["request_attempts"] == [
        {"service_tier": "flex", "outcome": "rate_limit"},
        {"service_tier": "default", "outcome": "response"},
    ]


def test_server_error_then_rate_limit_still_falls_back_once(monkeypatch) -> None:
    client, requests, _ = _transport_client(
        monkeypatch,
        [httpx.Response(500), httpx.Response(429), _ok()],
        service_tier="flex",
        service_tier_fallback="default",
    )

    result = client.complete("system", "user", response_format=VerdictResponse)

    assert len(requests) == 3
    assert result.request_controls["service_tier_fallback_used"] is True
    assert [
        item["outcome"] for item in result.request_controls["request_attempts"]
    ] == ["transport_error", "rate_limit", "response"]


def test_a_fallback_server_error_gets_no_second_retry(monkeypatch) -> None:
    client, requests, _ = _transport_client(
        monkeypatch,
        [httpx.Response(500), httpx.Response(429), httpx.Response(500), _ok()],
        service_tier="flex",
        service_tier_fallback="default",
    )

    with pytest.raises(openai.InternalServerError):
        client.complete("system", "user", response_format=VerdictResponse)

    assert len(requests) == 3


@pytest.mark.parametrize(
    ("second", "outcome"),
    [("rate_limit", "rate_limit"), ("error", "error")],
)
def test_failed_fallback_records_both_attempts_on_the_error(
    monkeypatch, second, outcome
) -> None:
    fallback_error = (
        _rate_limit_error() if second == "rate_limit" else RuntimeError("down")
    )
    completions = _FakeCompletions([_rate_limit_error(), fallback_error])
    monkeypatch.setattr(model_runtime, "OpenAI", lambda **_: _FakeOpenAI(completions))
    client = model_runtime.LLMClient(
        model="m", service_tier="flex", service_tier_fallback="default"
    )

    with pytest.raises(type(fallback_error)) as caught:
        client.complete("system", "user", allow_unvalidated=True)

    controls = caught.value.request_controls
    assert controls["service_tier_fallback_used"] is True
    assert "service_tier_used" not in controls
    assert controls["request_attempts"][-1]["outcome"] == outcome
