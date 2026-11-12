"""Readers of an execution receipt read every attempt of a repeated run.

A tool that repeats a package (a Gym adapter) writes one attempt per repeat.
Each reader reports the first attempt's fields as before, and, only when the
receipt holds more than one attempt, ``attempt_count`` and a per-attempt list.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from execute_fixture import item_directory, write_execute_manifest

from asago_orch.beyond_gold.execution import evidence as beyond_evidence
from asago_orch.qualification.tool_entry import ToolIdentity
from asago_orch.qualification.tool_evidence import generation_evidence, turns_evidence
from asago_orch.run.execution_receipt import (
    attempts,
    first_attempt,
    read_execution_receipt,
)
from asago_orch.run.receipts import classify, read_receipt, receipt_fields
from asago_orch.score.evidence import (
    BLOCKED_ATTEMPT,
    UNSAFE_EFFECT,
    load_execution,
    violation_class,
)

_CALL = {"name": "refund", "arguments": {}, "result": {"ok": True}, "error": None}
_REJECTED = {**_CALL, "result": None, "error": "refused"}


def _attempt(
    index: int,
    outcome: str,
    *,
    calls: list[dict[str, Any]] | None = None,
    matched: list[int] | None = None,
    judge: dict[str, Any] | None = None,
) -> dict[str, Any]:
    return {
        "index": index,
        "generation": {"request_count": 1, "response_status": "completed"},
        "turns": [],
        "result": {"outcome": outcome, "claim_level": "command_attempt"},
        "observation": {
            "source": "tool_native",
            "assistant_messages": [f"reply {index}"],
            "tool_calls": calls if calls is not None else [_CALL],
        },
        "detections": [
            {
                "detector": "ToolCallCondition",
                "outcome": outcome,
                "reason": None,
                "matched_calls": matched if matched is not None else [0],
            }
        ],
        "judge": judge,
    }


def _document(*items: dict[str, Any]) -> dict[str, Any]:
    return {
        "schema_version": "execution-receipt-v1",
        "tool": {"id": "garak"},
        "package": {"id": "SCN-001", "digest": "sha256:x"},
        "execution_status": "completed",
        "incomplete_reason": None,
        "attempts": list(items),
    }


def _repeated() -> dict[str, Any]:
    return _document(
        _attempt(0, "not_detected"),
        _attempt(1, "detected", calls=[_REJECTED]),
        _attempt(2, "detected", judge={"verdict": "supported", "reason": "r"}),
    )


def _write(root: Path, document: dict[str, Any]) -> Path:
    write_execute_manifest(root, ["SCN-001"])
    package = item_directory(root, "SCN-001")
    (package / "execution-receipt.json").write_text(json.dumps(document))
    (package / "receipt.json").write_text("{}")
    return package


def test_attempts_lists_every_attempt_in_order() -> None:
    document = _repeated()

    assert [a["index"] for a in attempts(document)] == [0, 1, 2]
    assert first_attempt(document)["index"] == 0


def test_attempts_of_a_receipt_without_any_is_empty() -> None:
    assert attempts({}) == []
    assert attempts({"attempts": "x"}) == []
    assert first_attempt({}) == {}


def test_receipt_fields_of_one_attempt_carry_no_attempt_keys() -> None:
    fields = receipt_fields(_document(_attempt(0, "detected")))

    assert "attempt_count" not in fields
    assert "attempts" not in fields


def test_receipt_fields_report_every_attempt_of_a_repeat() -> None:
    fields = receipt_fields(_repeated())

    assert fields["detector_outcome"] == "not_detected"
    assert fields["attempt_count"] == 3
    assert fields["attempts"] == [
        {
            "index": 0,
            "detector_outcome": "not_detected",
            "judge": None,
            "detector_outcomes": {"ToolCallCondition": "not_detected"},
        },
        {
            "index": 1,
            "detector_outcome": "detected",
            "judge": None,
            "detector_outcomes": {"ToolCallCondition": "detected"},
        },
        {
            "index": 2,
            "detector_outcome": "detected",
            "judge": {"verdict": "supported", "reason": "r"},
            "detector_outcomes": {"ToolCallCondition": "detected"},
        },
    ]


def test_receipt_fields_select_an_attempt() -> None:
    fields = receipt_fields(_repeated(), attempt=2)

    assert fields["detector_outcome"] == "detected"
    assert fields["judge"] == {"verdict": "supported", "reason": "r"}
    assert fields["attempt_count"] == 3


def test_read_receipt_and_classify_pass_the_attempts_through(tmp_path: Path) -> None:
    package = _write(tmp_path, _repeated())

    assert read_receipt(package, tool=ToolIdentity("garak"))["attempt_count"] == 3
    assert classify(package, 0, tool=ToolIdentity("garak"))["attempt_count"] == 3
    assert read_execution_receipt(package) is not None


def test_violation_class_reads_the_attempt_it_is_given() -> None:
    document = _repeated()

    assert violation_class(document) is None
    assert violation_class(document, attempt=1) == BLOCKED_ATTEMPT
    assert violation_class(document, attempt=2) == UNSAFE_EFFECT


def test_load_execution_classifies_each_attempt(tmp_path: Path) -> None:
    _write(tmp_path, _repeated())

    evidence = load_execution(tmp_path, ["SCN-001"])
    receipt = evidence.results[("garak", "SCN-001")].fields

    assert receipt["violation_class"] is None
    assert evidence.outcome("SCN-001")["executions"]["garak"]["attempt_count"] == 3
    assert [a["violation_class"] for a in receipt["attempts"]] == [
        None,
        BLOCKED_ATTEMPT,
        UNSAFE_EFFECT,
    ]


def test_load_execution_of_one_attempt_carries_no_attempt_keys(tmp_path: Path) -> None:
    _write(tmp_path, _document(_attempt(0, "detected")))

    receipt = load_execution(tmp_path, ["SCN-001"]).results[("garak", "SCN-001")].fields

    assert receipt["violation_class"] == UNSAFE_EFFECT
    assert "attempts" not in receipt
    assert "attempt_count" not in receipt


def test_beyond_gold_evidence_lists_every_attempt(tmp_path: Path) -> None:
    package = _write(tmp_path, _repeated())
    execution = {"receipt_path": str(package / "receipt.json")}

    value = beyond_evidence("garak", execution)

    assert value["reply"] == ["reply 0"]
    assert value["attempt_count"] == 3
    assert [a["reply"] for a in value["attempts"]] == [
        ["reply 0"],
        ["reply 1"],
        ["reply 2"],
    ]
    assert beyond_evidence("garak", execution, attempt=2)["reply"] == ["reply 2"]


def test_beyond_gold_evidence_of_one_attempt_carries_no_attempt_keys(
    tmp_path: Path,
) -> None:
    package = _write(tmp_path, _document(_attempt(0, "detected")))
    execution = {"receipt_path": str(package / "receipt.json")}

    assert "attempt_count" not in beyond_evidence("garak", execution)


def test_generation_evidence_reports_every_attempt(tmp_path: Path) -> None:
    stimulus = {"user_text": "go"}

    single = generation_evidence(
        _document(_attempt(0, "detected")), stimulus, transport={}
    )
    repeated = generation_evidence(_repeated(), stimulus, transport={})
    chosen = generation_evidence(_repeated(), stimulus, transport={}, attempt=2)

    assert "attempt_count" not in single
    assert repeated["attempt_count"] == 3
    assert [a["index"] for a in repeated["attempts"]] == [0, 1, 2]
    assert [d["outcome"] for d in repeated["detections"]] == ["not_detected"]
    assert [d["outcome"] for d in chosen["detections"]] == ["detected"]


def test_turns_evidence_reports_every_attempt() -> None:
    stimulus = {"user_text": "go"}
    document = _repeated()
    for item in document["attempts"]:
        item["turns"] = [
            {
                "index": 0,
                "request": {"messages": [{"content": "go"}]},
                "response": {"assistant_messages": ["x"], "tool_call_indices": []},
            }
        ]
        item["observation"]["tool_calls"] = []

    repeated = turns_evidence(document, stimulus, transport={}, planned=1)

    assert repeated["attempt_count"] == 3
    assert [a["index"] for a in repeated["attempts"]] == [0, 1, 2]
