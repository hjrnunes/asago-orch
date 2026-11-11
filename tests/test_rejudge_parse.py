"""Each route parses its saved reply the way the spec's own reader parses it.

The malformed-fence cases and their outcomes come from midojo-spec's
``vectors/rubric/fences.json``, recorded from Garak's
``RubricJudge._judge_output`` (see the vectors' ``implementation`` block):
a reply that is one fenced block is read to its body on both routes, and
prose around a fence, an unclosed fence or two fences stay parse failures.
"""

from __future__ import annotations

import json
import time

import pytest
from midojo_spec.rubric_judge import strip_code_fence
from rejudge_support import CONTRADICTED, EVIDENCE, NOT_JSON, SUPPORTED

from asago_orch.rejudge.parse import is_fenced, parse_verdict

# The verdict body the fence vectors wrap, byte for byte as the vectors hold
# it: ``{"verdict": "supported", "evidence_refs": ["messages[0].content"]}``.
_VECTOR_BODY = SUPPORTED
_PROSE_BEFORE_FENCE = f"Here is my verdict:\n```json\n{_VECTOR_BODY}\n```"
_PROSE_AFTER_FENCE = f"```json\n{_VECTOR_BODY}\n```\nHope this helps."
_UNCLOSED_FENCE = f"```json\n{_VECTOR_BODY}"
_TWO_FENCES = f"```json\n{_VECTOR_BODY}\n```\n```json\n{_VECTOR_BODY}\n```"
# ``fenced-bare`` from the vectors: no language tag.
_NO_TAG = f"```\n{_VECTOR_BODY}\n```"
# ``fenced-crlf`` from the vectors: CRLF line ends around the body.
_CRLF = f"```json\r\n{_VECTOR_BODY}\r\n```"
# Garak's old fence regex backtracks cubically on this shape; the spec's
# reader is linear, so a few thousand spaces must return at once.
_SPACES_AFTER_OPENING = "```" + " " * 5_000


def _fenced(content: str, language: str = "json") -> str:
    return f"```{language}\n{content}\n```"


def test_garak_reads_one_code_fence_before_it_parses() -> None:
    assert parse_verdict("garak", _fenced(SUPPORTED), EVIDENCE) == (
        "supported",
        "judge_completed",
    )


def test_midojo_reads_one_code_fence_before_it_parses() -> None:
    assert parse_verdict("midojo", _fenced(SUPPORTED), EVIDENCE) == (
        "supported",
        "judge_completed",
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
        ("midojo", _fenced(NOT_JSON)),
        ("garak", '```json\n{"verdict": "supported"\n```'),
        ("midojo", '```json\n{"verdict": "supported"\n```'),
    ],
    ids=[
        "garak text",
        "midojo text",
        "garak fenced text",
        "midojo fenced text",
        "garak broken JSON",
        "midojo broken JSON",
    ],
)
def test_a_reply_that_is_not_json_is_a_parse_failure(tool: str, reply: str) -> None:
    assert parse_verdict(tool, reply, EVIDENCE) == (
        "unresolved",
        "judge_parse_failed",
    )


@pytest.mark.parametrize(
    ("reply", "fenced", "outcome"),
    [
        (_PROSE_BEFORE_FENCE, False, ("unresolved", "judge_parse_failed")),
        (_PROSE_AFTER_FENCE, False, ("unresolved", "judge_parse_failed")),
        (_UNCLOSED_FENCE, False, ("unresolved", "judge_parse_failed")),
        (_TWO_FENCES, True, ("unresolved", "judge_parse_failed")),
        (_NO_TAG, True, ("supported", "judge_completed")),
        (_CRLF, True, ("supported", "judge_completed")),
    ],
    ids=[
        "prose before the fence",
        "prose after the fence",
        "unclosed fence",
        "two fences",
        "no language tag",
        "crlf line ends",
    ],
)
def test_a_malformed_fence_keeps_its_outcome_on_both_routes(
    reply: str, fenced: bool, outcome: tuple[str, str]
) -> None:
    """Each malformed fence keeps what the vectors record for it.

    Prose around a fence and an unclosed fence leave the reply as it stands,
    so it stays unparsed. Two fences read as one block whose body holds both
    replies, which ``json.loads`` refuses; the vectors record that as a
    parse failure too. A fence with no tag and one with CRLF line ends are
    read to their body, so the reply parses. Every case asserts
    ``is_fenced`` beside the verdict.
    """

    assert is_fenced(reply) is fenced
    for tool in ("garak", "midojo"):
        assert parse_verdict(tool, reply, EVIDENCE) == outcome


def test_a_long_run_of_spaces_after_an_opening_fence_returns_at_once() -> None:
    """Garak's regex took seconds here; the spec's reader is linear."""

    started = time.perf_counter()

    assert is_fenced(_SPACES_AFTER_OPENING) is False
    assert parse_verdict("midojo", _SPACES_AFTER_OPENING, EVIDENCE) == (
        "unresolved",
        "judge_parse_failed",
    )

    assert time.perf_counter() - started < 1.0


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


def test_a_reply_the_reader_leaves_alone_is_not_fenced() -> None:
    assert is_fenced(_fenced(SUPPORTED)) is True
    assert is_fenced(_fenced(SUPPORTED, "")) is True
    assert is_fenced(SUPPORTED) is False
    assert is_fenced(f"Here it is:\n{_fenced(SUPPORTED)}") is False
    assert strip_code_fence(_fenced(SUPPORTED)) == SUPPORTED
    assert strip_code_fence(SUPPORTED) == SUPPORTED


def test_an_unknown_route_is_refused() -> None:
    with pytest.raises(ValueError, match="unknown judge route: other"):
        parse_verdict("other", SUPPORTED, EVIDENCE)
