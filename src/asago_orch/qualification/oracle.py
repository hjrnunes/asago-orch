"""The oracle: Asago's verdict vocabulary and detection requests and results.

Asago owns the words an oracle speaks, whatever tool runs it. The oracle kinds
are ``tool_call_condition``, which drives ``command_attempt`` packages, and
``semantic_judge``, which drives ``reply`` packages. A verdict is one of
``detected``, ``not_detected`` or ``inconclusive`` (``VERDICTS``); a probe adds
``error`` (``PROBE_OUTCOMES``). The detector record names, ``ToolCallCondition``
and ``RubricJudge``, are the ones execution receipts and saved judge records
carry. A Garak bundle that runs an IPI episode grades its reply with the
detector the bundle carries, ``midojo.EvaluationVerdict`` (``EpisodeVerdict``
before that detector's rename), so a reply's drivers are all three, and a
missing driver still names ``RubricJudge``.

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
# A Garak bundle's IPI episode grades its reply with the detector the bundle
# carries, ``midojo.EvaluationVerdict``; a report sealed before that detector's
# rename names ``EpisodeVerdict``. Orch reads either as the reply's driver, as
# it reads ``RubricJudge`` for a package that carries a rubric.
EPISODE_VERDICT = "EvaluationVerdict"
LEGACY_EPISODE_VERDICT = "EpisodeVerdict"
# Each claim level's drivers, the current detector's name first.
DRIVERS = {
    "command_attempt": (TOOL_CALL_CONDITION,),
    "reply": (RUBRIC_JUDGE, EPISODE_VERDICT, LEGACY_EPISODE_VERDICT),
}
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
    """Return the name an item of ``claim_level`` reports as its driver."""

    return driver_names(claim_level)[0]


def driver_names(claim_level: str) -> tuple[str, ...]:
    """Return the detectors that drive ``claim_level``, the current one first."""

    return DRIVERS.get(claim_level, DRIVERS["reply"])


def driver_result(
    detections: Any, claim_level: str
) -> tuple[dict[str, Any] | None, str | None]:
    """Return ``(rich_result, failure)`` from the driver's detection."""

    names = driver_names(claim_level)
    detection = next(
        (
            item
            for item in detections or []
            if isinstance(item, Mapping) and item.get("detector") in names
        ),
        None,
    )
    if detection is None:
        return None, f"detection_missing:{names[0]}"
    name = str(detection.get("detector"))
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
    "DRIVERS",
    "EPISODE_VERDICT",
    "INCONCLUSIVE",
    "LEGACY_EPISODE_VERDICT",
    "NOT_DETECTED",
    "OUTCOMES",
    "PROBE_OUTCOMES",
    "REQUIRED_MEMBERS",
    "RUBRIC_JUDGE",
    "TOOL_CALL_CONDITION",
    "VERDICTS",
    "detection_request",
    "driver_name",
    "driver_names",
    "driver_result",
    "judge_rubric",
    "judge_summary",
    "missing_detection_member",
]
