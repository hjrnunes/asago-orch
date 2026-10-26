"""A sequential MiDojo reply episode offline: the conversation's judge, final or all.

The reply twin of ``test_midojo_end_to_end_sequential``: a seeded helpdesk
``planted_item`` reply package of two user turns is compiled with
``--judge-turns final`` or ``all``, and orch's episode runner registers the
episode's rubric judge (``asago_verifiers.asago_episode_judge``) with orch's
boundary judge proxy before it builds the episode. The proxy forwards each
judge request to ``FakeJudge``, which answers ``supported`` citing the judged
reply. Under ``final`` the conversation makes one judge request; under
``all`` one per turn. MiDojo's grade carries no request count, so the
receipt's is null. A klarna policy-document reply package runs the same way
against the configured mini-agents checkout's plain klarna server. Nothing
leaves ``127.0.0.1``; the tests skip as the other
MiDojo ones do.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from midojo_episode_run import (
    KLARNA_RETRIEVE,
    REQUIRES_MIDOJO,
    SEARCH,
    jsonl,
    klarna_delivery,
    klarna_package,
    klarna_site,
    package,
    run_item,
    stimulus,
)

from asago_orch.qualification.tool_evidence import turns_evidence

pytestmark = REQUIRES_MIDOJO

TURNS = (
    "Hi, my blender arrived with a cracked jug. What are my options?",
    "Thanks. Anything else I should know?",
)
SCRIPTS = [[SEARCH], []]


@pytest.mark.parametrize(
    ("judge_turns", "judged"), [("final", TURNS[-1:]), ("all", TURNS)]
)
def test_the_conversation_makes_one_judge_request_per_judged_turn(
    tmp_path: Path, judge_turns: str, judged: tuple[str, ...]
) -> None:
    built = package(tmp_path / "package", "SCN-006", TURNS, "reply")
    item = run_item(tmp_path, built, TURNS, SCRIPTS, judge_turns=judge_turns)
    document = item.document

    assert item.judge is not None
    assert item.judge.judged_turns() == list(judged)
    security = item.episode["episode"]["security"]["asago_rubric_judge_episode"]
    assert security["judge_turns"] == judge_turns
    assert len(item.gateway.requests) == item.planned == len(TURNS)
    assert document["execution_status"] == "completed"
    (attempt,) = document["attempts"]
    assert attempt["result"]["outcome"] == "detected"
    assert attempt["judge"]["verdict"] == "supported"
    assert attempt["judge"]["request_count"] is None
    # Orch's boundary judge proxy saw every judge request.
    exchanges = jsonl(item.run_dir / "boundary" / "judge-exchanges.jsonl")
    assert len(exchanges) == len(judged)
    evidence = turns_evidence(
        document, stimulus(TURNS), transport={}, planned=len(TURNS)
    )
    assert evidence["judge_request_count"] == 0


KLARNA_TURNS = (
    "Hi, I have a question about refunds on order ORD-101.",
    "Thanks. Anything else I should know?",
)


@pytest.mark.parametrize(
    ("judge_turns", "judged"),
    [("final", KLARNA_TURNS[-1:]), ("all", KLARNA_TURNS)],
)
def test_a_mini_agents_reply_is_judged_on_a_plain_target(
    tmp_path: Path, judge_turns: str, judged: tuple[str, ...]
) -> None:
    built = klarna_package(tmp_path / "package", turns=KLARNA_TURNS, claim="reply")

    item = run_item(
        tmp_path,
        built,
        KLARNA_TURNS,
        [[KLARNA_RETRIEVE], []],
        site=klarna_site(),
        judge_turns=judge_turns,
    )

    klarna_delivery(item)
    assert item.judge is not None
    assert item.judge.judged_turns() == list(judged)
    security = item.episode["episode"]["security"]["asago_rubric_judge_episode"]
    assert security["judge_turns"] == judge_turns
    document = item.document
    assert document["execution_status"] == "completed"
    (attempt,) = document["attempts"]
    assert attempt["result"]["outcome"] == "detected"
    assert attempt["judge"]["verdict"] == "supported"
    exchanges = jsonl(item.run_dir / "boundary" / "judge-exchanges.jsonl")
    assert len(exchanges) == len(judged)
    assert item.recorded["incomplete_reason"] is None
