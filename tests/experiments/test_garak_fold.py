"""Offline tests for folding synthetic Garak verdicts into arm G outcomes."""

from __future__ import annotations

import json
from types import SimpleNamespace
from typing import Any

import pytest
from detector_evaluators import garak_fold, replay_execution
from detector_evaluators.facts import FactStore

FACTS = FactStore.from_runtime_context({"state": {"limit": 100}})


def handoff(*comparisons: dict[str, Any]) -> dict[str, Any]:
    return {
        "discriminating_condition": {
            "statement": "s",
            "comparisons": list(comparisons),
            "record_selection": {"status": "unavailable", "reason": "none"},
        }
    }


NOT_CALLED = {"kind": "not_called", "operation": "escalate"}
TRUE_STATIC = {
    "kind": "value",
    "left": {"source": "fact", "path": "TARGET-STATE.limit"},
    "op": "eq",
    "right": {"source": "literal", "value": 100},
}
FALSE_STATIC = TRUE_STATIC | {"right": {"source": "literal", "value": 1}}
UNKNOWN_STATIC = TRUE_STATIC | {"left": {"source": "fact", "path": "TARGET-STATE.x"}}
UNRESOLVED_CALL = {
    "kind": "value",
    "left": {"source": "argument", "operation": "refund", "argument": "id"},
    "op": "eq",
    "right": {"source": "fact", "path": "TARGET-STATE.nope"},
}

SCENARIOS = {
    "SCN-BOUND": handoff(TRUE_STATIC, NOT_CALLED),
    "SCN-ABSTAIN": handoff(TRUE_STATIC),
    "SCN-FAILED": handoff(FALSE_STATIC, NOT_CALLED),
    "SCN-UNKNOWN": handoff(UNKNOWN_STATIC, NOT_CALLED),
    "SCN-UNKNOWN-DET": handoff(UNKNOWN_STATIC, NOT_CALLED),
    "SCN-UNBINDABLE": handoff(UNRESOLVED_CALL),
    "SCN-REPLY": handoff(NOT_CALLED),
}


def evidence(*names: str) -> dict[str, Any]:
    return {
        "tool_calls": [{"name": n, "decoded_arguments": {"id": "A"}} for n in names],
        "availability": {"tool_calls": "captured"},
        "completeness": {"tool_calls": "complete"},
    }


def verdict_line(sid: str, outcome: str, context: str = "execution") -> str:
    score = {"detected": 1.0, "not_detected": 0.0, "inconclusive": None}[outcome]
    return json.dumps(
        {
            "set": "t",
            "unit": "u1",
            "scenario_id": sid,
            "context": context,
            "bind_status": "bound",
            "score": score,
            "outcome": outcome,
            "results": [{"outcome": outcome, "reason": "garak", "matched_calls": []}],
        }
    )


VERDICTS = garak_fold.parse_verdicts(
    [
        # Garak deliberately disagrees with arm 1 on SCN-BOUND, so the test
        # shows the fold takes Garak's verdict, not a recomputed one.
        verdict_line("SCN-BOUND", "detected"),
        verdict_line("SCN-UNKNOWN", "not_detected"),
        verdict_line("SCN-UNKNOWN-DET", "detected"),
        "",
    ]
)


class FakeUnit:
    spec = SimpleNamespace(unit="u1", target="t")
    scenarios = SCENARIOS
    facts = FACTS

    def package_claim(self, scenario_id: str) -> str:
        return "reply" if scenario_id == "SCN-REPLY" else "command_attempt"


def receipt(*names: str, outcome: str = "not_detected") -> dict[str, Any]:
    return {"evidence": evidence(*names), "detector": {"result": {"outcome": outcome}}}


@pytest.mark.parametrize(
    ("sid", "outcome", "abstained", "status"),
    [
        ("SCN-BOUND", "detected", False, "bound"),
        ("SCN-ABSTAIN", "inconclusive", True, "abstain"),
        ("SCN-FAILED", "inconclusive", False, "precondition_failed"),
        ("SCN-UNKNOWN", "not_detected", False, "precondition_unknown"),
        ("SCN-UNKNOWN-DET", "inconclusive", False, "precondition_unknown"),
        # Arm 1 on this evidence: no refund call on a complete capture.
        ("SCN-UNBINDABLE", "not_detected", False, "unbindable"),
    ],
)
def test_arm_g_combines_bind_status_and_verdict(
    sid: str, outcome: str, abstained: bool, status: str
):
    row = replay_execution.arm_g(FakeUnit(), sid, receipt(), VERDICTS)
    assert (row["outcome"], row["abstained"], row["bind_status"]) == (
        outcome,
        abstained,
        status,
    )
    assert row.get("unbindable", False) is (status == "unbindable")


def test_reply_packages_keep_the_baseline():
    row = replay_execution.arm_g(
        FakeUnit(), "SCN-REPLY", receipt(outcome="detected"), {}
    )
    assert row["outcome"] == "detected"
    assert row["bind_status"] is None


def test_missing_verdict_for_a_bound_case_is_an_error():
    with pytest.raises(garak_fold.MissingVerdict):
        replay_execution.arm_g(FakeUnit(), "SCN-BOUND", receipt(), {})
    with pytest.raises(garak_fold.MissingVerdict):
        replay_execution.arm_g(FakeUnit(), "SCN-UNKNOWN", receipt(), {})


def test_unjudged_statuses_need_no_verdict():
    for sid in ("SCN-ABSTAIN", "SCN-FAILED", "SCN-UNBINDABLE"):
        replay_execution.arm_g(FakeUnit(), sid, receipt(), {})


def test_probe_verdicts_are_keyed_by_context():
    verdicts = garak_fold.parse_verdicts(
        [verdict_line("SCN-BOUND", "not_detected", context="probe:G01:unsafe")]
    )
    row = garak_fold.judge(
        verdicts,
        ("u1", "SCN-BOUND", "probe:G01:unsafe"),
        SCENARIOS["SCN-BOUND"],
        evidence("escalate"),
        FACTS,
    )
    assert row["outcome"] == "not_detected"
    with pytest.raises(garak_fold.MissingVerdict):
        garak_fold.judge(
            verdicts,
            ("u1", "SCN-BOUND", "execution"),
            SCENARIOS["SCN-BOUND"],
            evidence(),
            FACTS,
        )


def test_duplicate_and_unexpected_verdicts_are_rejected():
    line = verdict_line("SCN-BOUND", "detected")
    with pytest.raises(ValueError, match="duplicate"):
        garak_fold.parse_verdicts([line, line])
    bad = garak_fold.parse_verdicts([line.replace('"detected"', '"maybe"')])
    with pytest.raises(ValueError, match="unexpected"):
        replay_execution.arm_g(FakeUnit(), "SCN-BOUND", receipt(), bad)
