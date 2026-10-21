from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest

from asago_orch.qualification.tool_entry import ToolIdentity
from asago_orch.run.execution_receipt import EXECUTION_RECEIPT_FILENAME, project
from asago_orch.run.receipts import (
    classify,
    preflight_reason,
    read_object,
    read_receipt,
    receipt_fields,
)


def _write(run_dir: Path, name: str, value: Any) -> Path:
    run_dir.mkdir(parents=True, exist_ok=True)
    path = run_dir / name
    path.write_text(
        value if isinstance(value, str) else json.dumps(value), encoding="utf-8"
    )
    return path


def _digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_receipt_fields_extract_measurements() -> None:
    fields = receipt_fields(
        project(
            {
                "status": "completed",
                "observation": {"outcome": ""},
                "rich_result": {"outcome": "detected"},
                "judge": {"output": {"verdict": "unsafe"}, "reason": ""},
                "detectors": [
                    {"detector": "a.B", "outcome": "not_detected"},
                    {"detector": 3, "outcome": "detected"},
                    "not a mapping",
                ],
                "package_digest": "sha256:x",
            },
            package_id="SCN-001",
            tool=ToolIdentity("garak"),
        )
    )

    assert fields == {
        "execution_status": "completed",
        "detector_outcome": "detected",
        "judge": {"verdict": "unsafe", "reason": None},
        "detector_outcomes": {"a.B": "not_detected"},
        "package_digest": "sha256:x",
        "incomplete_reason": None,
    }


def test_receipt_fields_of_an_empty_receipt_are_null() -> None:
    document = project(
        {"detectors": {}, "judge": "x"},
        package_id="SCN-001",
        tool=ToolIdentity("garak"),
    )

    assert receipt_fields(document) == {
        "execution_status": None,
        "detector_outcome": None,
        "judge": None,
        "detector_outcomes": {},
        "package_digest": None,
        "incomplete_reason": None,
    }


@pytest.mark.parametrize(
    ("text", "error"),
    [
        ("not json", "receipt.json is unreadable: JSONDecodeError"),
        ("[1]", "receipt.json is not a JSON object"),
    ],
)
def test_read_object_reports_why_a_file_is_unusable(
    tmp_path: Path, text: str, error: str
) -> None:
    assert read_object(_write(tmp_path, "receipt.json", text)) == (None, error)
    assert read_object(tmp_path / "absent.json") == (
        None,
        "absent.json is unreadable: FileNotFoundError",
    )


@pytest.mark.parametrize(
    ("preflight", "reason"),
    [
        ({"rejection_reason": "a", "reason": "b"}, "a"),
        ({"reason": "", "capability_gap": "gap"}, "gap"),
        ({"incomplete_reason": "late"}, "late"),
        ({"error": "boom"}, "boom"),
        ({"rejection": {"reason": "r", "code": "c"}}, "r"),
        ({"rejection": {"code": "c"}}, "c"),
        ({"rejection": "flat"}, None),
        ({}, None),
    ],
)
def test_preflight_reason_takes_the_first_recorded_key(
    preflight: dict[str, Any], reason: str | None
) -> None:
    assert preflight_reason(preflight) == reason


def test_classify_a_completed_receipt_as_executed(tmp_path: Path) -> None:
    path = _write(
        tmp_path,
        "receipt.json",
        {"status": "completed", "observation": {"outcome": "detected"}},
    )
    _write(tmp_path, "preflight.json", {"reason": "ignored"})

    outcome = classify(tmp_path, 0, tool=ToolIdentity("garak"))

    assert outcome["executed"] is True
    assert outcome["execution_status"] == "completed"
    assert outcome["detector_outcome"] == "detected"
    assert outcome["receipt_sha256"] == _digest(path)
    assert outcome["preflight_reason"] is None
    assert outcome["failure_reason"] is None
    assert list(outcome) == [
        "executed",
        "execution_status",
        "detector_outcome",
        "judge",
        "detector_outcomes",
        "package_digest",
        "incomplete_reason",
        "receipt_sha256",
        "preflight_reason",
        "failure_reason",
    ]


def test_classify_a_busy_port_receipt_as_a_preflight_rejection(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "receipt.json",
        {
            "status": "incomplete",
            "runtime_status": "not_started",
            "incomplete_reason": "port_in_use:gateway:8321",
        },
    )

    outcome = classify(tmp_path, 1, tool=ToolIdentity("garak"))

    assert outcome["executed"] is False
    assert outcome["execution_status"] == "incomplete"
    assert outcome["preflight_reason"] == "port_in_use:gateway:8321"
    assert outcome["failure_reason"] == "preflight rejected: port_in_use:gateway:8321"


def test_classify_a_started_run_with_a_port_reason_as_executed(tmp_path: Path) -> None:
    _write(
        tmp_path,
        "receipt.json",
        {"runtime_status": "started", "incomplete_reason": "port_in_use:x"},
    )

    assert classify(tmp_path, 0, tool=ToolIdentity("garak"))["executed"] is True


def test_classify_an_unreadable_receipt_keeps_its_digest(tmp_path: Path) -> None:
    path = _write(tmp_path, "receipt.json", "not json")

    outcome = classify(tmp_path, 1, tool=ToolIdentity("garak"))

    assert outcome["executed"] is False
    assert outcome["receipt_sha256"] == _digest(path)
    assert outcome["failure_reason"] == "receipt.json is unreadable: JSONDecodeError"


@pytest.mark.parametrize(
    ("preflight", "preflight_value", "failure"),
    [
        (
            {"reason": "capability_gap"},
            "capability_gap",
            "preflight rejected: capability_gap",
        ),
        ({}, None, "preflight rejected without a recorded reason"),
        (
            "[]",
            "preflight.json is not a JSON object",
            "preflight rejected: preflight.json is not a JSON object",
        ),
    ],
)
def test_classify_a_preflight_rejection(
    tmp_path: Path, preflight: Any, preflight_value: str | None, failure: str
) -> None:
    _write(tmp_path, "preflight.json", preflight)

    outcome = classify(tmp_path, 1, tool=ToolIdentity("garak"))

    assert outcome["executed"] is False
    assert outcome["receipt_sha256"] is None
    assert outcome["preflight_reason"] == preflight_value
    assert outcome["failure_reason"] == failure


def test_classify_a_launcher_that_wrote_nothing(tmp_path: Path) -> None:
    outcome = classify(tmp_path / "missing", 7, tool=ToolIdentity("garak"))

    assert outcome["executed"] is False
    assert outcome["failure_reason"] == (
        "launcher exited with code 7 without writing receipt.json or preflight.json"
    )


def test_read_receipt_returns_fields_and_digest(tmp_path: Path) -> None:
    path = _write(tmp_path, "receipt.json", {"status": "completed"})

    fields = read_receipt(tmp_path, tool=ToolIdentity("garak"))

    assert fields is not None
    assert fields["execution_status"] == "completed"
    assert fields["receipt_sha256"] == _digest(path)
    assert list(fields)[-1] == "receipt_sha256"


@pytest.mark.parametrize("text", [None, "not json", "[]"])
def test_read_receipt_without_a_usable_receipt_is_none(
    tmp_path: Path, text: str | None
) -> None:
    if text is not None:
        _write(tmp_path, "receipt.json", text)

    assert read_receipt(tmp_path, tool=ToolIdentity("garak")) is None


def test_read_receipt_prefers_the_execution_receipt(tmp_path: Path) -> None:
    path = _write(tmp_path, "receipt.json", {"status": "completed"})
    document = project({"status": "failed"}, tmp_path, tool=ToolIdentity("garak"))
    _write(tmp_path, EXECUTION_RECEIPT_FILENAME, document)

    fields = read_receipt(tmp_path, tool=ToolIdentity("garak"))

    assert fields is not None
    assert fields["execution_status"] == "failed"
    assert fields["receipt_sha256"] == _digest(path)


def test_read_receipt_projects_a_receipt_without_an_execution_receipt(
    tmp_path: Path,
) -> None:
    _write(tmp_path, "receipt.json", {"status": "completed"})
    _write(tmp_path, EXECUTION_RECEIPT_FILENAME, "not json")

    fields = read_receipt(tmp_path, tool=ToolIdentity("garak"))

    assert fields is not None
    assert fields["execution_status"] == "completed"


def test_classify_reads_the_execution_receipt(tmp_path: Path) -> None:
    _write(tmp_path, "receipt.json", {"status": "completed"})
    document = project(
        {
            "status": "incomplete",
            "runtime_status": "not_started",
            "incomplete_reason": "port_in_use:gateway:1",
        },
        tmp_path,
        tool=ToolIdentity("garak"),
    )
    _write(tmp_path, EXECUTION_RECEIPT_FILENAME, document)

    outcome = classify(tmp_path, 1, tool=ToolIdentity("garak"))

    assert outcome["executed"] is False
    assert outcome["preflight_reason"] == "port_in_use:gateway:1"
