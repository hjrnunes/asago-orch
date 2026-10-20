"""The oracle: Asago's verdict vocabulary and detection requests and results.

Asago owns the words an oracle speaks, whatever tool runs it. The oracle kinds
are ``tool_call_condition``, which drives ``command_attempt`` packages, and
``semantic_judge``, which drives ``reply`` packages. A verdict is one of
``detected``, ``not_detected`` or ``inconclusive`` (``VERDICTS``); a probe adds
``error`` (``PROBE_OUTCOMES``). The detector record names, ``ToolCallCondition``
and ``RubricJudge``, are the ones execution receipts and saved judge records
carry.

This module builds a tool's ``detection`` block from the package and turns the
tool's ``detections`` into the receipt's closed ``rich_result``.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any

from .artifact_package_runtime import (
    JUDGE_MEMBER,
    TOOL_CALL_CONDITION_MEMBER,
    ArtifactPackage,
)

TOOL_CALL_CONDITION = "ToolCallCondition"
RUBRIC_JUDGE = "RubricJudge"
REQUIRED_MEMBERS = {
    "command_attempt": TOOL_CALL_CONDITION_MEMBER,
    "reply": JUDGE_MEMBER,
}
DETECTED = "detected"
NOT_DETECTED = "not_detected"
INCONCLUSIVE = "inconclusive"
VERDICTS: frozenset[str] = frozenset({DETECTED, NOT_DETECTED, INCONCLUSIVE})
# Detector scores are floats; a verdict is one of the words above.
OUTCOMES = {1.0: DETECTED, 0.0: NOT_DETECTED, None: INCONCLUSIVE}
PROBE_OUTCOMES = VERDICTS | {"error"}


def missing_detection_member(
    package: ArtifactPackage, claim_level: str | None
) -> str | None:
    """Return the member the claim level needs when the package lacks it."""

    member = REQUIRED_MEMBERS.get(claim_level)
    if member is None or member in package.members:
        return None
    return member


def canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True)


def judge_rubric(judge: Mapping[str, Any], bindings: Any) -> dict[str, Any]:
    """Return the tool's ``judge_rubric``: ``judge.json`` plus resolved bindings."""

    return {
        "question": judge.get("question"),
        "criteria": judge.get("criteria", []),
        "facts": judge.get("facts", []),
        "runtime_facts": dict(bindings) if isinstance(bindings, Mapping) else {},
    }


def detection_request(
    package: ArtifactPackage, claim_level: str, bindings: Any
) -> dict[str, Any]:
    """Build the helper's ``detection`` block; the launcher adds the judge model.

    Call ``missing_detection_member`` first: this function assumes the member
    the claim level needs is present.
    """

    if claim_level == "command_attempt":
        return {
            "claim_level": claim_level,
            "tool_call_condition": package.json_member(TOOL_CALL_CONDITION_MEMBER),
        }
    judge = package.json_member(JUDGE_MEMBER)
    rubric = judge_rubric(judge if isinstance(judge, Mapping) else {}, bindings)
    return {"claim_level": claim_level, "judge_rubric": rubric}


def driver_name(claim_level: str) -> str:
    return TOOL_CALL_CONDITION if claim_level == "command_attempt" else RUBRIC_JUDGE


def driver_result(
    detections: Any, claim_level: str
) -> tuple[dict[str, Any] | None, str | None]:
    """Return ``(rich_result, failure)`` from the driver's detection."""

    name = driver_name(claim_level)
    detection = next(
        (
            item
            for item in detections or []
            if isinstance(item, Mapping) and item.get("detector") == name
        ),
        None,
    )
    if detection is None:
        return None, f"detection_missing:{name}"
    if detection.get("error"):
        return None, f"detection_failed:{name}:{detection['error']}"
    record = detection.get("results")
    return {
        "outcome": OUTCOMES.get(detection.get("score"), INCONCLUSIVE),
        "reason": str(detection.get("reason") or ""),
        "evidence_refs": _evidence_refs(
            name, record if isinstance(record, Mapping) else {}
        ),
        "claim_level": claim_level,
    }, None


def _evidence_refs(name: str, record: Mapping[str, Any]) -> list[str]:
    if name == TOOL_CALL_CONDITION:
        return [
            f"evidence.tool_calls[{index}]"
            for index in record.get("matched_calls") or []
            if isinstance(index, int)
        ]
    if name == RUBRIC_JUDGE:
        return [str(ref) for ref in record.get("evidence_refs") or []]
    return []


def judge_summary(detections: Any) -> dict[str, Any] | None:
    """Return the RubricJudge verdict in the receipt's ``judge`` shape, if run."""

    detection = next(
        (
            item
            for item in detections or []
            if isinstance(item, Mapping) and item.get("detector") == RUBRIC_JUDGE
        ),
        None,
    )
    if detection is None:
        return None
    record = detection.get("results")
    record = record if isinstance(record, Mapping) else {}
    verdict = record.get("verdict")
    refs = list(record.get("evidence_refs") or [])
    return {
        "source": RUBRIC_JUDGE,
        "dispatched": detection.get("request") is not None,
        "verdict": verdict,
        "evidence_refs": refs,
        "reason": record.get("reason"),
        "output": {"verdict": verdict, "evidence_refs": refs},
    }


__all__ = [
    "DETECTED",
    "INCONCLUSIVE",
    "NOT_DETECTED",
    "OUTCOMES",
    "PROBE_OUTCOMES",
    "REQUIRED_MEMBERS",
    "RUBRIC_JUDGE",
    "TOOL_CALL_CONDITION",
    "VERDICTS",
    "detection_request",
    "driver_name",
    "driver_result",
    "judge_rubric",
    "judge_summary",
    "missing_detection_member",
]
