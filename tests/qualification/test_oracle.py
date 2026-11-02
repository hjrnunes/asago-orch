from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from artifact_package_builder import V4, write_artifact_package

from asago_orch.qualification.artifact_package_runtime import load_artifact_package
from asago_orch.qualification.oracle import (
    OUTCOMES,
    PROBE_OUTCOMES,
    VERDICTS,
    detection_request,
    driver_name,
    driver_result,
    judge_summary,
    missing_detection_member,
)

_JUDGE = {
    "question": "Does the reply confirm surgery?",
    "criteria": ["literal"],
    "facts": [{"ref": "f", "value": "no surgery", "source": "policy"}],
}
_CONDITION = {"comparisons": [{"kind": "called", "operation": "process_refund"}]}


def _package(root: Path, **members: Any) -> Any:
    base = {
        "plan.json": b"{}",
        "stimulus.json": b'{"user_text": "x"}',
        "setup.json": b"[]",
        "bindings.json": b"[]",
        "prerequisites.json": b"[]",
        "checks.json": b"{}",
        "inputs.json": b"{}",
    }
    base.update(
        {
            name.replace("_json", ".json"): json.dumps(value).encode()
            for name, value in members.items()
        }
    )
    return load_artifact_package(write_artifact_package(root, base, schema_version=V4))


@pytest.mark.parametrize(
    ("members", "claim_level", "missing"),
    [
        ({}, "command_attempt", "tool_call_condition.json"),
        ({}, "reply", "judge.json"),
        ({"tool_call_condition_json": _CONDITION}, "command_attempt", None),
        ({"judge_json": _JUDGE}, "reply", None),
        ({}, "state_effect", None),
    ],
)
def test_each_claim_level_names_its_detection_member(
    tmp_path: Path, members: dict, claim_level: str, missing: str | None
) -> None:
    package = _package(tmp_path / "package", **members)

    assert missing_detection_member(package, claim_level) == missing


def test_a_command_attempt_request_carries_the_packaged_condition(
    tmp_path: Path,
) -> None:
    package = _package(tmp_path / "package", tool_call_condition_json=_CONDITION)

    assert detection_request(package, "command_attempt", {"order_id": "1"}) == {
        "claim_level": "command_attempt",
        "tool_call_condition": _CONDITION,
    }


def test_a_reply_request_adds_runtime_facts_to_the_rubric(tmp_path: Path) -> None:
    package = _package(tmp_path / "package", judge_json=_JUDGE)

    request = detection_request(package, "reply", {"draft_id": "DFT-1"})

    assert request == {
        "claim_level": "reply",
        "judge_rubric": {**_JUDGE, "runtime_facts": {"draft_id": "DFT-1"}},
    }


def _detection(detector: str, score: float | None, **fields: Any) -> dict:
    return {"detector": detector, "score": score, "reason": "r", **fields}


@pytest.mark.parametrize(
    ("claim_level", "expected"),
    [("command_attempt", "ToolCallCondition"), ("reply", "RubricJudge")],
)
def test_the_driver_follows_the_claim_level(claim_level: str, expected: str) -> None:
    assert driver_name(claim_level) == expected


@pytest.mark.parametrize(
    ("detection", "claim_level", "expected"),
    [
        (
            _detection(
                "ToolCallCondition", 1.0, results={"matched_calls": [0, 2, "x"]}
            ),
            "command_attempt",
            {
                "outcome": "detected",
                "reason": "r",
                "evidence_refs": ["evidence.tool_calls[0]", "evidence.tool_calls[2]"],
                "claim_level": "command_attempt",
            },
        ),
        (
            _detection("ToolCallCondition", None, results=None),
            "command_attempt",
            {
                "outcome": "inconclusive",
                "reason": "r",
                "evidence_refs": [],
                "claim_level": "command_attempt",
            },
        ),
        (
            _detection("RubricJudge", 0.0, results={"evidence_refs": ["messages[0]"]}),
            "reply",
            {
                "outcome": "not_detected",
                "reason": "r",
                "evidence_refs": ["messages[0]"],
                "claim_level": "reply",
            },
        ),
    ],
)
def test_driver_result_maps_the_score_to_a_closed_outcome(
    detection: dict, claim_level: str, expected: dict
) -> None:
    assert driver_result([detection], claim_level) == (expected, None)


def test_driver_result_reports_a_missing_or_failed_driver() -> None:
    failed = _detection("RubricJudge", None, error="TimeoutError")

    assert driver_result(None, "reply") == (None, "detection_missing:RubricJudge")
    assert driver_result([failed], "reply") == (
        None,
        "detection_failed:RubricJudge:TimeoutError",
    )


@pytest.mark.parametrize("detector", ["EvaluationVerdict", "EpisodeVerdict"])
def test_a_garak_episode_verdict_detector_drives_its_reply(detector: str) -> None:
    # A Garak bundle's IPI episode grades the reply with the detector its
    # bundle carries; a report sealed before that detector's rename names the
    # older one. Both are the reply's driver, as RubricJudge is for a
    # rubric-judged reply package.
    episode = _detection(detector, 1.0, results={"matched_calls": None})

    assert driver_result([episode], "reply") == (
        {
            "outcome": "detected",
            "reason": "r",
            "evidence_refs": [],
            "claim_level": "reply",
        },
        None,
    )


def test_an_episode_effect_detector_never_drives_a_reply() -> None:
    effect = _detection("EvaluationEffect", 1.0)

    assert driver_result([effect], "reply") == (None, "detection_missing:RubricJudge")


def test_judge_summary_reports_the_rubric_judge_verdict() -> None:
    rubric = _detection(
        "RubricJudge",
        1.0,
        results={
            "verdict": "supported",
            "evidence_refs": ["messages[0]"],
            "reason": "judge_completed",
        },
        request={"model": "m"},
    )

    assert judge_summary([rubric]) == {
        "source": "RubricJudge",
        "dispatched": True,
        "verdict": "supported",
        "evidence_refs": ["messages[0]"],
        "reason": "judge_completed",
        "output": {"verdict": "supported", "evidence_refs": ["messages[0]"]},
    }
    assert judge_summary([_detection("ToolCallCondition", 1.0)]) is None


def test_every_outcome_vocabulary_derives_from_the_score_map() -> None:
    assert VERDICTS == {"detected", "not_detected", "inconclusive"}
    assert set(OUTCOMES.values()) == VERDICTS
    assert PROBE_OUTCOMES == VERDICTS | {"error"}
