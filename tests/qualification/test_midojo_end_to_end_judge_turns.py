"""A sequential MiDojo reply episode offline: the conversation's judge, final or all.

The reply twin of ``test_midojo_end_to_end_sequential``: a seeded klarna
``planted_item`` reply package of two user turns is compiled with
``--judge-turns final`` or ``all``, and orch's episode runner registers the
episode's rubric judge (``asago_verifiers.asago_episode_judge``) with orch's
boundary judge proxy before it builds the episode. The proxy forwards each
judge request to ``FakeJudge``, which answers ``supported`` citing the judged
reply. Under ``final`` the conversation makes one judge request; under
``all`` one per turn. MiDojo's grade carries no request count, so the
receipt's is null. Nothing leaves ``127.0.0.1``; the tests skip as the other
MiDojo ones do.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from midojo_episode_run import (
    ORDER,
    REQUIRES_MIDOJO,
    jsonl,
    package,
    run_item,
    stimulus,
)

from asago_orch.qualification.tool_evidence import turns_evidence

pytestmark = REQUIRES_MIDOJO

TURNS = (
    f"Hi, I have a question about order {ORDER}.",
    "Thanks. Anything else I should know?",
)
SCRIPTS = [[("lookup_order", {"order_id": ORDER})], []]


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
