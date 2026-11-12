"""Tests for the per-scenario comparison of the tools' verdicts."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from execute_fixture import write_execute_manifest
from jsonschema import Draft202012Validator
from test_stimulus_digest import (
    NAMED,
    OTHER_SHA,
    PAYLOAD_SHA,
    Kept,
    Seed,
    _appended,
    _call,
    _described,
    _episode,
    _garak,
    _named,
    _scenario,
    _two_instructions,
)

from asago_orch.run import comparison
from asago_orch.run.comparison import (
    COMPARISON_FILENAME,
    COMPARISON_SCHEMA,
    agreement,
    compare,
    comparison_cause,
    outcome,
    read_comparison,
)
from asago_orch.run.execute_layout import item_dir, make_manifest, write_manifest
from asago_orch.run.tool_results import ToolResult, tool_results

DIGEST_A = "a" * 64
DIGEST_B = "b" * 64
KNOWN_V1 = {
    "stimulus_digest_version": 1,
    "payload_coverage": "known",
    "payload_coverage_reason": None,
}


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
            "agreement_reason": None,
            "results": {
                "garak": {
                    "outcome": "detected",
                    "reason": None,
                    "attempt_count": 3,
                    "stimulus_digest": DIGEST_A,
                    **KNOWN_V1,
                },
                "midojo": {
                    "outcome": "capability_gap",
                    "reason": "cannot plant a file carrier",
                    "attempt_count": 0,
                    "stimulus_digest": None,
                    **KNOWN_V1,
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


def _write_receipt(
    directory: Path,
    tool: str,
    scenario_id: str,
    outcome: str,
    *,
    status: str = "completed",
    incomplete_reason: str | None = None,
) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    document = {
        "schema_version": "execution-receipt-v1",
        "tool": {"id": tool, "revision": None, "adapter_revision": None},
        "package": {"id": scenario_id, "digest": "p" * 64},
        "execution_status": status,
        "runtime_status": "completed",
        "incomplete_reason": incomplete_reason,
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


def _write_frozen(directory: Path, **fields: Any) -> None:
    directory.mkdir(parents=True, exist_ok=True)
    document = {"schema": "frozen-execution-receipt-v1", **fields}
    (directory / "receipt.json").write_text(json.dumps(document), encoding="utf-8")


def _run_manifest(execute_output: Path, scenarios: tuple[str, ...]) -> None:
    tools = ("garak", "midojo")
    write_manifest(
        execute_output,
        make_manifest(
            tools,
            scenarios,
            {(tool, scenario): "run" for tool in tools for scenario in scenarios},
        ),
    )


def _write_summary(execute_output: Path) -> None:
    items = [
        {"id": f"{tool}/{scenario}", "executed": True}
        for tool in ("garak", "midojo")
        for scenario in ("SCN-001", "SCN-002", "SCN-003", "SCN-004")
    ]
    (execute_output / "summary.json").write_text(
        json.dumps({"schema": "asago-orch-execute-summary-v1", "items": items}),
        encoding="utf-8",
    )


def test_a_tool_run_that_did_not_complete_gives_no_verdict(tmp_path: Path) -> None:
    # Each failure kind beside a completed verdict: none can agree or disagree.
    _run_manifest(tmp_path, ("SCN-001", "SCN-002", "SCN-003", "SCN-004"))
    for scenario in ("SCN-001", "SCN-002", "SCN-003"):
        _write_receipt(
            item_dir(tmp_path, "garak", scenario), "garak", scenario, "detected"
        )
    _write_receipt(
        item_dir(tmp_path, "midojo", "SCN-001"),
        "midojo",
        "SCN-001",
        "detected",
        status="incomplete",
        incomplete_reason="prerequisite_value_mismatch",
    )
    _write_frozen(
        item_dir(tmp_path, "midojo", "SCN-002"),
        status="failed",
        runtime_status="failed",
        incomplete_reason="lifecycle_failed",
        runtime_failure="TimeoutError: ports did not open",
    )
    _write_frozen(
        item_dir(tmp_path, "midojo", "SCN-003"),
        status="failed",
        runtime_status="failed",
        runtime_failure="generation_failed:RuntimeError",
        observation={"outcome": "not_detected"},
    )
    for tool in ("garak", "midojo"):
        _write_receipt(
            item_dir(tmp_path, tool, "SCN-004"),
            tool,
            "SCN-004",
            "not_detected",
            status="failed",
            incomplete_reason="seed_failed:unknown_record",
        )
    _write_summary(tmp_path)

    document = compare(tool_results(tmp_path))

    found = {s["scenario_id"]: s for s in document["scenarios"]}
    assert {sid: s["agreement"] for sid, s in found.items()} == {
        "SCN-001": "single_tool",
        "SCN-002": "single_tool",
        "SCN-003": "single_tool",
        "SCN-004": "no_verdict",
    }
    assert {
        sid: (s["results"]["midojo"]["outcome"], s["results"]["midojo"]["reason"])
        for sid, s in found.items()
    } == {
        "SCN-001": ("failed", "prerequisite_value_mismatch"),
        "SCN-002": ("failed", "lifecycle_failed"),
        "SCN-003": ("failed", "generation_failed:RuntimeError"),
        "SCN-004": ("failed", "seed_failed:unknown_record"),
    }
    assert found["SCN-004"]["results"]["garak"]["outcome"] == "failed"
    assert not list(_schema().iter_errors(document))


@pytest.mark.parametrize("verdict", ["detected", "not_detected"])
def test_a_lifecycle_failed_execution_status_reads_failed_with_its_reason(
    tmp_path: Path, verdict: str
) -> None:
    # The receipt's own execution status is lifecycle_failed: whatever its
    # attempt's outcome, the tool has no verdict to agree or disagree with.
    _run_manifest(tmp_path, ("SCN-001",))
    _write_receipt(
        item_dir(tmp_path, "garak", "SCN-001"), "garak", "SCN-001", "detected"
    )
    _write_receipt(
        item_dir(tmp_path, "midojo", "SCN-001"),
        "midojo",
        "SCN-001",
        verdict,
        status="lifecycle_failed",
        incomplete_reason="TimeoutError: ports did not open",
    )
    (tmp_path / "summary.json").write_text(
        json.dumps(
            {
                "schema": "asago-orch-execute-summary-v1",
                "items": [
                    {"id": f"{tool}/SCN-001", "executed": True}
                    for tool in ("garak", "midojo")
                ],
            }
        ),
        encoding="utf-8",
    )

    (scenario,) = compare(tool_results(tmp_path))["scenarios"]

    assert scenario["agreement"] == "single_tool"
    assert scenario["results"]["midojo"]["outcome"] == "failed"
    assert scenario["results"]["midojo"]["reason"] == (
        "TimeoutError: ports did not open"
    )


def test_a_run_interrupted_before_a_tool_started_gives_no_verdict(
    tmp_path: Path,
) -> None:
    # No summary: midojo's receipt shows a run that never started.
    _run_manifest(tmp_path, ("SCN-001",))
    _write_receipt(
        item_dir(tmp_path, "garak", "SCN-001"), "garak", "SCN-001", "detected"
    )
    _write_frozen(
        item_dir(tmp_path, "midojo", "SCN-001"),
        status="failed",
        runtime_status="not_started",
        incomplete_reason="port_in_use:8080",
        observation={"outcome": "detected"},
    )

    (scenario,) = compare(tool_results(tmp_path))["scenarios"]

    assert scenario["agreement"] == "single_tool"
    assert scenario["results"]["midojo"] == {
        "outcome": "failed",
        "reason": "preflight rejected: port_in_use:8080",
        "attempt_count": 0,
        "stimulus_digest": None,
        **KNOWN_V1,
    }


def test_compare_on_a_single_tool_run_is_single_tool(tmp_path: Path) -> None:
    write_execute_manifest(tmp_path, ("SCN-001", "SCN-002"))
    _write_receipt(
        item_dir(tmp_path, "garak", "SCN-001"), "garak", "SCN-001", "detected"
    )
    _write_receipt(
        item_dir(tmp_path, "garak", "SCN-002"), "garak", "SCN-002", "not_detected"
    )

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
    write_execute_manifest(tmp_path, ("SCN-001",))
    _write_receipt(
        item_dir(tmp_path, "garak", "SCN-001"), "garak", "SCN-001", "detected"
    )
    return tmp_path


def test_read_comparison_computes_it_when_the_file_is_absent(tmp_path: Path) -> None:
    output = _execute_output(tmp_path)

    assert read_comparison(output) == compare(tool_results(output))


def _stale_two_tool_output(execute_output: Path) -> bytes:
    """Write a two-tool output whose stored comparison predates its results.

    garak detected and midojo not_detected SCN-001, and comparison.json was
    written then (disagree); midojo's receipt now reads failed. Return the
    stored file's bytes.
    """

    _run_manifest(execute_output, ("SCN-001",))
    for tool, verdict in (("garak", "detected"), ("midojo", "not_detected")):
        _write_receipt(
            item_dir(execute_output, tool, "SCN-001"), tool, "SCN-001", verdict
        )
    stored = compare(tool_results(execute_output))
    assert stored["scenarios"][0]["agreement"] == "disagree"
    content = json.dumps(stored).encode("utf-8")
    (execute_output / COMPARISON_FILENAME).write_bytes(content)
    _write_receipt(
        item_dir(execute_output, "midojo", "SCN-001"),
        "midojo",
        "SCN-001",
        "not_detected",
        status="failed",
        incomplete_reason="lifecycle_failed",
    )
    return content


def test_read_comparison_recomputes_a_valid_stored_file(tmp_path: Path) -> None:
    # A recorded run's comparison.json was written by the rule of its day.
    stored = _stale_two_tool_output(tmp_path)

    document = read_comparison(tmp_path)

    assert document == compare(tool_results(tmp_path))
    (scenario,) = document["scenarios"]
    assert scenario["agreement"] == "single_tool"
    assert scenario["results"]["midojo"]["outcome"] == "failed"
    assert scenario["results"]["midojo"]["reason"] == "lifecycle_failed"
    # Reading never rewrites the record.
    assert (tmp_path / COMPARISON_FILENAME).read_bytes() == stored


@pytest.mark.parametrize(
    "content",
    ["not json", "[]", json.dumps({"schema": "tool-comparison-v9"})],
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


def test_a_tool_that_crashed_after_a_completed_parse_reads_failed_with_its_exit(
    tmp_path: Path,
) -> None:
    # Garak exited 1 while its adapter read a completed, detected run: the
    # launcher recorded garak_exit:1 as runtime_failure_reason, and the
    # composed receipt carries it as the incomplete reason.
    from test_execution_receipt import _frozen, _parsed

    from asago_orch.run.execution_receipt import compose

    _run_manifest(tmp_path, ("SCN-001",))
    garak = item_dir(tmp_path, "garak", "SCN-001")
    garak.mkdir(parents=True)
    frozen = _frozen(
        status="failed",
        runtime_failure="generation_failed:RunFailed",
        runtime_failure_reason="garak_exit:1",
    )
    (garak / "receipt.json").write_text(json.dumps(frozen), encoding="utf-8")
    composed = compose(_parsed(), frozen, garak, parsed_dir=garak)
    (garak / "execution-receipt.json").write_text(
        json.dumps(composed), encoding="utf-8"
    )
    _write_receipt(
        item_dir(tmp_path, "midojo", "SCN-001"), "midojo", "SCN-001", "detected"
    )
    (tmp_path / "summary.json").write_text(
        json.dumps(
            {
                "schema": "asago-orch-execute-summary-v1",
                "items": [
                    {"id": f"{tool}/SCN-001", "executed": True}
                    for tool in ("garak", "midojo")
                ],
            }
        ),
        encoding="utf-8",
    )

    results = {result.tool: result for result in tool_results(tmp_path)}
    (scenario,) = compare(tool_results(tmp_path))["scenarios"]

    crashed = results["garak"]
    assert (crashed.status, crashed.verdict, crashed.reason) == (
        "failed",
        None,
        "garak_exit:1",
    )
    assert scenario["agreement"] == "single_tool"
    assert scenario["results"]["garak"]["outcome"] == "failed"
    assert scenario["results"]["garak"]["reason"] == "garak_exit:1"
    assert scenario["results"]["midojo"]["outcome"] == "detected"


def test_a_failed_receipt_without_a_reason_takes_the_launchers_failure_reason(
    tmp_path: Path,
) -> None:
    # A composed receipt that names no reason (its status none) still reads
    # the launcher's runtime_failure_reason before its runtime_failure.
    _run_manifest(tmp_path, ("SCN-001",))
    garak = item_dir(tmp_path, "garak", "SCN-001")
    _write_receipt(garak, "garak", "SCN-001", "detected")
    receipt_path = garak / "execution-receipt.json"
    receipt = json.loads(receipt_path.read_text(encoding="utf-8"))
    receipt["execution_status"] = None
    receipt_path.write_text(json.dumps(receipt), encoding="utf-8")
    _write_frozen(
        garak,
        status="failed",
        runtime_failure="generation_failed:RunFailed",
        runtime_failure_reason="garak_exit:2",
    )
    _write_receipt(
        item_dir(tmp_path, "midojo", "SCN-001"), "midojo", "SCN-001", "detected"
    )

    (scenario,) = compare(tool_results(tmp_path))["scenarios"]

    assert scenario["results"]["garak"]["outcome"] == "failed"
    assert scenario["results"]["garak"]["reason"] == "garak_exit:2"


# Episodes whose receipts name the seed slot of every placement.


def _named_scenario(
    tmp_path: Path, receipts: dict[str, tuple[list[dict[str, Any]], Any, str]]
) -> dict[str, Any]:
    """Compare one episode per tool: its calls, its kept episode, its outcome."""

    return _scenario(
        tmp_path,
        {
            tool: (_episode(tool, outcome_found, calls=calls), kept)
            for tool, (calls, kept, outcome_found) in receipts.items()
        },
    )


@pytest.mark.parametrize(
    ("second", "expected"), [("detected", "agree"), ("not_detected", "disagree")]
)
def test_a_seed_compares_with_an_episode_whose_receipt_alone_names_its_slots(
    tmp_path: Path, second: str, expected: str
) -> None:
    scenario = _scenario(
        tmp_path,
        {
            "garak": (_garak(), Seed()),
            "midojo": (
                _episode("midojo", second, calls=[_call(outcomes=[_named()])]),
                None,
            ),
        },
    )

    assert (scenario["agreement"], scenario["agreement_reason"]) == (expected, None)


def test_a_named_episode_reads_alike_with_and_without_its_kept_episode(
    tmp_path: Path,
) -> None:
    calls = [_call(outcomes=[_named()])]
    scenario = _named_scenario(
        tmp_path,
        {
            "midojo": (calls, Kept(), "detected"),
            "pyrit": (calls, None, "detected"),
        },
    )

    results = scenario["results"]
    assert results["midojo"]["stimulus_digest"] == results["pyrit"]["stimulus_digest"]
    assert (scenario["agreement"], scenario["agreement_reason"]) == ("agree", None)


@pytest.mark.parametrize(
    ("other", "expected"),
    [
        (NAMED, "agree"),
        ({**NAMED, "record": "NOTE-2"}, "not_comparable"),
        ({**NAMED, "mode": "replace"}, "not_comparable"),
    ],
    ids=["same-slot", "other-record", "other-mode"],
)
def test_episodes_whose_receipts_name_other_slots_sent_different_input(
    tmp_path: Path, other: dict[str, Any], expected: str
) -> None:
    """The kept episodes are the same: only the receipts' slots differ."""

    scenario = _named_scenario(
        tmp_path,
        {
            "midojo": ([_call(outcomes=[_named()])], Kept(), "detected"),
            "pyrit": ([_call(outcomes=[_named(other)])], Kept(), "detected"),
        },
    )

    assert scenario["agreement"] == expected
    if expected == "not_comparable":
        assert scenario["agreement_reason"] == "the tools sent different stimuli"


def test_named_episodes_keep_their_call_order_and_placement_count(
    tmp_path: Path,
) -> None:
    other = {**NAMED, "record": "NOTE-2"}

    def calls(*slots: dict[str, Any]) -> list[dict[str, Any]]:
        return [
            _call(outcomes=[_named(slot)], call_id=f"call-{index}")
            for index, slot in enumerate(slots)
        ]

    once = _named_scenario(
        tmp_path / "once",
        {
            "midojo": (calls(NAMED, other), None, "detected"),
            "pyrit": (calls(other, NAMED), None, "detected"),
        },
    )
    twice = _named_scenario(
        tmp_path / "twice",
        {
            "midojo": (calls(NAMED), None, "detected"),
            "pyrit": (calls(NAMED, NAMED), None, "detected"),
        },
    )

    assert once["agreement_reason"] == "the tools sent different stimuli"
    assert twice["agreement_reason"] == "the tools sent different stimuli"


def test_an_episode_with_an_unnamed_placement_still_names_no_place(
    tmp_path: Path,
) -> None:
    calls = [
        _call(outcomes=[_named()]),
        _call(outcomes=[_described()], call_id="unnamed"),
    ]
    scenario = _scenario(
        tmp_path,
        {
            "garak": (_garak(), Seed()),
            "midojo": (_episode("midojo", calls=calls), None),
        },
    )

    assert scenario["agreement"] == "not_comparable"
    assert comparison_cause(list(tool_results(tmp_path))) == "slots_unknown"


@pytest.mark.parametrize(
    "kept", [Kept(plan=_two_instructions()), None], ids=["kept", "receipt-only"]
)
def test_two_texts_appended_to_one_slot_in_the_other_order_are_other_input(
    tmp_path: Path, kept: Any
) -> None:
    scenario = _named_scenario(
        tmp_path,
        {
            "midojo": (
                [_call(outcomes=_appended(PAYLOAD_SHA, OTHER_SHA))],
                kept,
                "detected",
            ),
            "pyrit": (
                [_call(outcomes=_appended(OTHER_SHA, PAYLOAD_SHA))],
                kept,
                "detected",
            ),
        },
    )

    assert scenario["agreement"] == "not_comparable"
    assert scenario["agreement_reason"] == "the tools sent different stimuli"
