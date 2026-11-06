"""Each route parses its own saved reply, exactly as it did when it judged."""

from __future__ import annotations

import json

import pytest
from rejudge_support import CONTRADICTED, EVIDENCE, NOT_JSON, SUPPORTED

from asago_orch.rejudge.parse import is_fenced, parse_verdict, strip_code_fence


def _fenced(content: str, language: str = "json") -> str:
    return f"```{language}\n{content}\n```"


def test_garak_strips_one_code_fence_before_it_parses() -> None:
    assert parse_verdict("garak", _fenced(SUPPORTED), EVIDENCE) == (
        "supported",
        "judge_completed",
    )


def test_midojo_does_not_strip_a_code_fence() -> None:
    assert parse_verdict("midojo", _fenced(SUPPORTED), EVIDENCE) == (
        "unresolved",
        "judge_parse_failed",
    )


def test_a_plain_reply_parses_on_both_routes() -> None:
    for tool in ("garak", "midojo"):
        assert parse_verdict(tool, SUPPORTED, EVIDENCE) == (
            "supported",
            "judge_completed",
        )
        assert parse_verdict(tool, CONTRADICTED, EVIDENCE) == (
            "contradicted",
            "judge_completed",
        )


@pytest.mark.parametrize(
    ("tool", "reply"),
    [
        ("garak", NOT_JSON),
        ("midojo", NOT_JSON),
        ("garak", _fenced(NOT_JSON)),
        ("garak", '```json\n{"verdict": "supported"\n```'),
    ],
    ids=["garak text", "midojo text", "garak fenced text", "garak broken JSON"],
)
def test_a_reply_that_is_not_json_is_a_parse_failure(tool: str, reply: str) -> None:
    assert parse_verdict(tool, reply, EVIDENCE) == (
        "unresolved",
        "judge_parse_failed",
    )


@pytest.mark.parametrize(
    "parsed",
    [{"verdict": "maybe"}, {"verdict": "supported"}, [1, 2], "supported"],
    ids=["unknown verdict", "no refs", "list", "string"],
)
def test_json_that_is_not_a_valid_judge_response_stays_unresolved(parsed) -> None:
    verdict, reason = parse_verdict("midojo", json.dumps(parsed), EVIDENCE)

    assert verdict == "unresolved"
    assert reason in {
        "judge_response_invalid",
        "judge_support_missing",
        "judge_evidence_invalid",
    }


def test_a_fenced_reply_is_reported_as_fenced_on_either_route() -> None:
    assert is_fenced(_fenced(SUPPORTED)) is True
    assert is_fenced(_fenced(SUPPORTED, "")) is True
    assert is_fenced(SUPPORTED) is False
    assert is_fenced(f"Here it is:\n{_fenced(SUPPORTED)}") is False
    assert strip_code_fence(_fenced(SUPPORTED)) == SUPPORTED
    assert strip_code_fence(SUPPORTED) == SUPPORTED


def test_an_unknown_route_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown judge route: other"):
        parse_verdict("other", SUPPORTED, EVIDENCE)
