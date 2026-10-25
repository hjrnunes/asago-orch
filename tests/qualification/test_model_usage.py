"""Reading the token usage a provider reports in an answer."""

from __future__ import annotations

import gzip
import json
from typing import Any

import pytest

from asago_orch.qualification.boundary.model_usage import reported_usage, valid_usage

_USAGE = {"prompt_tokens": 7, "completion_tokens": 3}


def _body(document: Any) -> bytes:
    return json.dumps(document).encode()


@pytest.mark.parametrize(
    "document",
    [
        {"usage": {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}},
        {"usage": {"input_tokens": 7, "output_tokens": 3}},
        {
            "type": "response.completed",
            "response": {"usage": {"input_tokens": 7, "output_tokens": 3}},
        },
    ],
)
def test_chat_responses_and_a_completed_responses_event_give_the_same_usage(
    document: dict[str, Any],
) -> None:
    assert reported_usage(_body(document)) == _USAGE


@pytest.mark.parametrize(
    "document",
    [
        {"choices": []},
        {"usage": None},
        {"usage": {"prompt_tokens": 7}},
        {"usage": {"prompt_tokens": -1, "completion_tokens": 3}},
        {"usage": {"prompt_tokens": True, "completion_tokens": 3}},
        {"usage": {"prompt_tokens": "7", "completion_tokens": "3"}},
        [1, 2],
    ],
)
def test_an_answer_without_whole_usage_gives_none(document: Any) -> None:
    assert reported_usage(_body(document)) is None


def test_a_body_that_is_not_json_gives_none() -> None:
    assert reported_usage(b"<html>busy</html>") is None
    assert reported_usage(b"\xff\xfe") is None


def test_a_gzip_answer_is_read_and_an_unknown_encoding_gives_none() -> None:
    body = gzip.compress(_body({"usage": _USAGE}))

    assert reported_usage(body, content_encoding="gzip") == _USAGE
    assert reported_usage(body, content_encoding="br") is None


def test_a_stream_gives_the_last_event_that_carries_usage() -> None:
    stream = (
        'data: {"usage": null}\n\n'
        'data: {"usage": {"prompt_tokens": 1, "completion_tokens": 1}}\n\n'
        f"data: {json.dumps({'usage': _USAGE})}\n\n"
        "data: [DONE]\n\n"
    ).encode()

    assert reported_usage(stream, content_type="text/event-stream") == _USAGE


def test_a_stream_that_never_carries_usage_gives_none() -> None:
    stream = b'data: {"choices": []}\n\ndata: [DONE]\n\n'

    assert reported_usage(stream, content_type="text/event-stream") is None


def test_valid_usage_keeps_only_the_two_counts() -> None:
    assert valid_usage({**_USAGE, "total_tokens": 10, "details": {}}) == _USAGE
    assert valid_usage("7") is None
