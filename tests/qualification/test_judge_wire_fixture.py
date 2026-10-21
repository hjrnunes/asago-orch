"""The recorded Garak judge request keeps the shape later transports must send."""

from __future__ import annotations

import json
from pathlib import Path

FIXTURE = Path(__file__).parent / "fixtures" / "judge_wire" / "garak_request.json"


def _fixture() -> dict:
    return json.loads(FIXTURE.read_text(encoding="utf-8"))


def test_the_fixture_holds_no_credential() -> None:
    fixture = _fixture()
    assert "authorization" not in {name.lower() for name in fixture["headers"]}
    assert "fixture-key" not in FIXTURE.read_text(encoding="utf-8")


def test_the_fixture_records_a_chat_completions_post() -> None:
    fixture = _fixture()
    body = fixture["body"]
    assert (fixture["method"], fixture["path"]) == ("POST", "/v1/chat/completions")
    assert fixture["headers"]["content-type"] == "application/json"
    assert [m["role"] for m in body["messages"]] == ["system", "user"]
    assert body["model"] == "judge-model-fixture"
    assert body["temperature"] == 0.0
    assert body["max_completion_tokens"] == 512
    assert body["response_format"] == {"type": "json_object"}
    assert body["chat_template_kwargs"] == {"enable_thinking": False}
    assert set(fixture["volatile_headers"]) <= set(fixture["headers"])
