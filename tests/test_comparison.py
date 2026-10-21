"""Tests for the per-scenario comparison of the tools' verdicts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from asago_orch.run import comparison
from asago_orch.run.comparison import (
    COMPARISON_FILENAME,
    COMPARISON_SCHEMA,
    agreement,
    compare,
    outcome,
    read_comparison,
)
from asago_orch.run.execute_layout import item_dir, make_manifest, write_manifest
from asago_orch.run.tool_results import ToolResult, tool_results

DIGEST_A = "a" * 64
DIGEST_B = "b" * 64


def _result(
    tool: str,
    status: str = "executed",
    verdict: str | None = None,
    *,
    scenario_id: str = "SCN-001",
    reason: str | None = None,
    digest: str | None = DIGEST_A,
    attempts: int = 1,
) -> ToolResult:
    ran = status == "executed"
    return ToolResult(
        tool=tool,
        scenario_id=scenario_id,
        status=status,
        verdict=verdict,
        reason=reason,
        attempt_count=attempts if ran else 0,
        stimulus_digest=digest if ran else None,
        fields=None,
        directory=None,
    )


def _verdict(tool: str, verdict: str, **kwargs: Any) -> ToolResult:
    return _result(tool, "executed", verdict, **kwargs)


def test_the_constants_name_the_document() -> None:
    assert COMPARISON_SCHEMA == "tool-comparison-v1"
    assert COMPARISON_FILENAME == "comparison.json"


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        (_verdict("garak", "detected"), "detected"),
        (_verdict("garak", "not_detected"), "not_detected"),
        (_verdict("garak", "inconclusive"), "inconclusive"),
        (_result("garak", "executed", None), "inconclusive"),
        (_result("midojo", "capability_gap", reason="no carrier"), "capability_gap"),
        (_result("midojo", "failed", reason="model_request_cap"), "failed"),
        (_result("midojo", "not_executed", reason="interrupted"), "not_executed"),
    ],
)
def test_outcome(result: ToolResult, expected: str) -> None:
    assert outcome(result) == expected


@pytest.mark.parametrize(
    ("results", "expected"),
    [
        ([_verdict("a", "detected"), _verdict("b", "detected")], "agree"),
        ([_verdict("a", "not_detected"), _verdict("b", "not_detected")], "agree"),
        ([_verdict("a", "detected"), _verdict("b", "not_detected")], "disagree"),
        ([_verdict("a", "detected"), _verdict("b", "inconclusive")], "single_tool"),
        (
            [_verdict("a", "detected"), _result("b", "capability_gap", reason="x")],
            "single_tool",
        ),
        (
            [
                _verdict("a", "detected"),
                _result("b", "failed", reason="model_request_cap"),
            ],
            "single_tool",
        ),
        (
            [_verdict("a", "detected"), _result("b", "not_executed", reason="x")],
            "single_tool",
        ),
        ([_verdict("a", "inconclusive"), _verdict("b", "inconclusive")], "no_verdict"),
        (
            [
                _result("a", "capability_gap", reason="x"),
                _result("b", "failed", reason="y"),
            ],
            "no_verdict",
        ),
        ([_verdict("a", "detected")], "single_tool"),
        ([_result("a", "executed", None)], "no_verdict"),
        ([], "no_verdict"),
        (
            [
                _verdict("a", "detected"),
                _verdict("b", "detected"),
                _verdict("c", "not_detected"),
            ],
            "disagree",
        ),
        (
            [
                _verdict("a", "detected"),
                _verdict("b", "detected"),
                _verdict("c", "detected"),
            ],
            "agree",
        ),
    ],
)
def test_agreement_truth_table(results: list[ToolResult], expected: str) -> None:
    assert agreement(results) == expected


@pytest.mark.parametrize("second", ["detected", "not_detected"])
def test_different_stimulus_digests_are_not_comparable(second: str) -> None:
    results = [
        _verdict("a", "detected", digest=DIGEST_A),
        _verdict("b", second, digest=DIGEST_B),
    ]

    assert agreement(results) == "not_comparable"


def test_not_comparable_keeps_each_tools_digest_in_the_document() -> None:
    document = compare(
        [
            _verdict("a", "detected", digest=DIGEST_A),
            _verdict("b", "detected", digest=DIGEST_B),
        ]
    )

    (scenario,) = document["scenarios"]
    assert scenario["agreement"] == "not_comparable"
    assert scenario["results"]["a"]["stimulus_digest"] == DIGEST_A
    assert scenario["results"]["b"]["stimulus_digest"] == DIGEST_B


@pytest.mark.parametrize(
    ("second", "expected"), [("detected", "agree"), ("not_detected", "disagree")]
)
def test_a_null_digest_is_left_out_of_the_check(second: str, expected: str) -> None:
    results = [
        _verdict("a", "detected", digest=DIGEST_A),
        _verdict("b", second, digest=None),
    ]

    assert agreement(results) == expected


def test_digests_of_tools_without_a_verdict_do_not_count() -> None:
    results = [
        _verdict("a", "detected", digest=DIGEST_A),
        _verdict("b", "detected", digest=DIGEST_A),
        _verdict("c", "inconclusive", digest=DIGEST_B),
    ]

    assert agreement(results) == "agree"


def test_one_differing_digest_among_three_verdicts_is_not_comparable() -> None:
    results = [
        _verdict("a", "detected", digest=DIGEST_A),
        _verdict("b", "detected", digest=DIGEST_A),
        _verdict("c", "not_detected", digest=DIGEST_B),
    ]

    assert agreement(results) == "not_comparable"


def test_compare_records_each_tools_outcome_and_reason() -> None:
    document = compare(
        [
            _verdict("garak", "detected", attempts=3),
            _result("midojo", "capability_gap", reason="cannot plant a file carrier"),
        ]
    )

    assert document["schema"] == "tool-comparison-v1"
    assert document["tools"] == ["garak", "midojo"]
    assert document["scenarios"] == [
        {
            "scenario_id": "SCN-001",
            "agreement": "single_tool",
            "results": {
                "garak": {
                    "outcome": "detected",
                    "reason": None,
                    "attempt_count": 3,
                    "stimulus_digest": DIGEST_A,
                },
                "midojo": {
                    "outcome": "capability_gap",
                    "reason": "cannot plant a file carrier",
                    "attempt_count": 0,
                    "stimulus_digest": None,
                },
            },
        }
    ]
    assert document["counts"] == {
        "agree": 0,
        "disagree": 0,
        "not_comparable": 0,
        "single_tool": 1,
        "no_verdict": 0,
    }


def test_a_failure_reason_reaches_the_document() -> None:
    document = compare(
        [
            _verdict("garak", "not_detected"),
            _result("midojo", "failed", reason="model_request_cap"),
        ]
    )

    (scenario,) = document["scenarios"]
    assert scenario["agreement"] == "single_tool"
    assert scenario["results"]["midojo"]["outcome"] == "failed"
    assert scenario["results"]["midojo"]["reason"] == "model_request_cap"


def test_compare_counts_every_scenario_once_in_scenario_order() -> None:
    document = compare(
        [
            _verdict("a", "detected", scenario_id="SCN-002"),
            _verdict("b", "not_detected", scenario_id="SCN-002"),
            _verdict("a", "detected", scenario_id="SCN-001"),
            _verdict("b", "detected", scenario_id="SCN-001"),
            _verdict("a", "inconclusive", scenario_id="SCN-003"),
            _verdict("b", "inconclusive", scenario_id="SCN-003"),
        ]
    )

    assert [s["scenario_id"] for s in document["scenarios"]] == [
        "SCN-001",
        "SCN-002",
        "SCN-003",
    ]
    assert [s["agreement"] for s in document["scenarios"]] == [
        "agree",
        "disagree",
        "no_verdict",
    ]
    assert document["counts"] == {
        "agree": 1,
        "disagree": 1,
        "not_comparable": 0,
        "single_tool": 0,
        "no_verdict": 1,
    }


def _write_receipt(directory: Path, tool: str, scenario_id: str, outcome: str) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    document = {
        "schema_version": "execution-receipt-v1",
        "tool": {"id": tool, "revision": None, "adapter_revision": None},
        "package": {"id": scenario_id, "digest": "p" * 64},
        "execution_status": "completed",
        "runtime_status": "completed",
        "incomplete_reason": None,
        "attempts": [
            {
                "index": 0,
                "turns": [
                    {
                        "index": 0,
                        "request": {"messages": [{"role": "user", "content": "hi"}]},
                        "response": {"assistant_messages": ["ok"]},
                    }
                ],
                "result": {"outcome": outcome, "claim_level": "reply"},
                "detections": [],
                "judge": None,
            }
        ],
        "native": [],
    }
    (directory / "execution-receipt.json").write_text(
        json.dumps(document), encoding="utf-8"
    )


def test_the_tools_follow_the_manifest_order_not_the_alphabet(tmp_path: Path) -> None:
    write_manifest(
        tmp_path,
        make_manifest(
            ("midojo", "garak"),
            ("SCN-001",),
            {("midojo", "SCN-001"): "run", ("garak", "SCN-001"): "run"},
        ),
    )
    for tool in ("midojo", "garak"):
        _write_receipt(item_dir(tmp_path, tool, "SCN-001"), tool, "SCN-001", "detected")

    document = compare(tool_results(tmp_path))

    assert document["tools"] == ["midojo", "garak"]
    (scenario,) = document["scenarios"]
    assert list(scenario["results"]) == ["midojo", "garak"]
    assert scenario["agreement"] == "agree"


def test_compare_on_an_old_run_is_single_tool(tmp_path: Path) -> None:
    _write_receipt(tmp_path / "SCN-001", "garak", "SCN-001", "detected")
    _write_receipt(tmp_path / "SCN-002", "garak", "SCN-002", "not_detected")

    document = compare(tool_results(tmp_path))

    assert document["tools"] == ["garak"]
    assert [s["agreement"] for s in document["scenarios"]] == [
        "single_tool",
        "single_tool",
    ]
    assert document["counts"]["single_tool"] == 2


def _schema() -> Draft202012Validator:
    path = Path(comparison.__file__).with_name("tool-comparison-v1.schema.json")
    return Draft202012Validator(json.loads(path.read_text(encoding="utf-8")))


def test_the_document_validates_against_the_schema() -> None:
    document = compare(
        [
            _verdict("garak", "detected", digest=None),
            _result("midojo", "capability_gap", reason="no carrier"),
            _verdict("garak", "detected", scenario_id="SCN-002", digest=DIGEST_A),
            _verdict("midojo", "detected", scenario_id="SCN-002", digest=DIGEST_B),
        ]
    )

    assert list(_schema().iter_errors(document)) == []
    assert compare([]) == {
        "schema": "tool-comparison-v1",
        "tools": [],
        "scenarios": [],
        "counts": {
            "agree": 0,
            "disagree": 0,
            "not_comparable": 0,
            "single_tool": 0,
            "no_verdict": 0,
        },
    }
    assert list(_schema().iter_errors(compare([]))) == []


def test_the_schema_refuses_an_unknown_outcome_or_agreement() -> None:
    document = compare([_verdict("garak", "detected")])
    bad_outcome = json.loads(json.dumps(document))
    bad_outcome["scenarios"][0]["results"]["garak"]["outcome"] = "won"
    bad_agreement = json.loads(json.dumps(document))
    bad_agreement["scenarios"][0]["agreement"] = "mostly"

    assert list(_schema().iter_errors(bad_outcome))
    assert list(_schema().iter_errors(bad_agreement))


def _execute_output(tmp_path: Path) -> Path:
    _write_receipt(tmp_path / "SCN-001", "garak", "SCN-001", "detected")
    return tmp_path


def test_read_comparison_computes_it_when_the_file_is_absent(tmp_path: Path) -> None:
    output = _execute_output(tmp_path)

    assert read_comparison(output) == compare(tool_results(output))


def test_read_comparison_returns_the_file_when_valid(tmp_path: Path) -> None:
    output = _execute_output(tmp_path)
    stored = compare(
        [_verdict("garak", "detected"), _verdict("midojo", "not_detected")]
    )
    (output / COMPARISON_FILENAME).write_text(json.dumps(stored), encoding="utf-8")

    assert read_comparison(output) == stored


@pytest.mark.parametrize(
    "content",
    ["not json", "[]", json.dumps({"schema": "tool-comparison-v1"})],
)
def test_read_comparison_recomputes_when_the_file_is_not_valid(
    tmp_path: Path, content: str
) -> None:
    output = _execute_output(tmp_path)
    (output / COMPARISON_FILENAME).write_text(content, encoding="utf-8")

    assert read_comparison(output) == compare(tool_results(output))


def test_read_comparison_recomputes_when_the_counts_disagree_with_the_scenarios(
    tmp_path: Path,
) -> None:
    output = _execute_output(tmp_path)
    stored = compare([_verdict("garak", "detected")])
    stored["counts"]["agree"] = 5
    (output / COMPARISON_FILENAME).write_text(json.dumps(stored), encoding="utf-8")

    assert read_comparison(output) == compare(tool_results(output))
