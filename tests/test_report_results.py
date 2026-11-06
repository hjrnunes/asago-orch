"""The run results file: what orch computes and the reporting module reads."""

from __future__ import annotations

import builtins
import hashlib
import io
import json
from pathlib import Path
from typing import Any

import pytest
from twin_pairing_support import LANDED, REJECTED, package, run_tree, tool_run_tree

from asago_orch.config import TARGET_KINDS as CONFIG_TARGET_KINDS
from asago_orch.reporting.errors import ReportError
from asago_orch.reporting.results import (
    RESULTS_SCHEMA,
    TARGET_KINDS,
    UNNAMED_TOOL,
    AttemptResult,
    ExecutionResult,
    RunResults,
    ScenarioResult,
    TwinPair,
    load_results,
)
from asago_orch.run.comparison import COMPARISON_FILENAME, compare
from asago_orch.run.report_results import RESULTS_SCHEMA as RUN_RESULTS_SCHEMA
from asago_orch.run.report_results import (
    build_report_results,
    write_report_results,
)
from asago_orch.run.tool_results import tool_results
from asago_orch.twin_pairing import PairingError

VIOLATED = package(outcome="detected", call_result=LANDED)
BLOCKED = package(outcome="detected", call_result=REJECTED)
RESISTED = package(outcome="not_detected")


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _patch_run(run: Path, **fields: Any) -> None:
    """Merge *fields* into the run's ``run.json``."""

    document = _read(run / "run.json")
    document.update(fields)
    (run / "run.json").write_text(json.dumps(document), encoding="utf-8")


def _patch_receipt(run: Path, scenario_id: str, **fields: Any) -> None:
    """Merge *fields* into a package's frozen ``receipt.json``."""

    path = run / "stages" / "execute" / "output" / scenario_id / "receipt.json"
    document = _read(path)
    document.update(fields)
    path.write_text(json.dumps(document), encoding="utf-8")


def _patch_execution_receipt(run: Path, scenario_id: str, **fields: Any) -> None:
    path = (
        run / "stages" / "execute" / "output" / scenario_id / "execution-receipt.json"
    )
    document = _read(path)
    document.update(fields)
    path.write_text(json.dumps(document), encoding="utf-8")


def _executions(scenarios: dict[str, Any], tool: str = "garak") -> dict[str, Any]:
    """Return each scenario's execution by *tool*."""

    return {sid: row["executions"][tool] for sid, row in scenarios.items()}


# --- the scenarios -------------------------------------------------------------------


def test_results_carry_each_executed_scenarios_violation_class(tmp_path: Path) -> None:
    run = run_tree(
        tmp_path,
        "run-1",
        {
            "SCN-1": VIOLATED,
            "SCN-2": BLOCKED,
            "SCN-3": RESISTED,
            "SCN-4": package(
                outcome="detected",
                claim_level="reply",
                call_result=None,
                verdict="supported",
            ),
            "SCN-5": package(receipt=False),
        },
    )

    document = build_report_results(run)

    assert document["schema"] == RESULTS_SCHEMA
    assert document["run_id"] == "run-1"
    assert document["target"] == "klarna"
    scenarios = document["scenarios"]
    assert sorted(scenarios) == ["SCN-1", "SCN-2", "SCN-3", "SCN-4", "SCN-5"]
    assert document["tools"] == ["garak"]
    executions = _executions(scenarios)
    assert {sid: row["violation_class"] for sid, row in executions.items()} == {
        "SCN-1": "unsafe_effect",
        "SCN-2": "blocked_attempt",
        "SCN-3": None,
        "SCN-4": "unsafe_effect",
        "SCN-5": None,
    }
    assert executions["SCN-1"] == {
        "status": "executed",
        "outcome": "detected",
        "verdict": "detected",
        "reason": None,
        "attempt_count": 1,
        "stimulus_digest": None,
        "stimulus_digest_version": 4,
        "payload_coverage": "known",
        "execution_status": "completed",
        "violation_class": "unsafe_effect",
        "judge_verdict": None,
        "watched_operations": None,
        "attempted_operations": None,
        "receipt_sha256": hashlib.sha256(
            (run / "stages/execute/output/SCN-1/receipt.json").read_bytes()
        ).hexdigest(),
    }
    assert scenarios["SCN-1"]["comparison"] == "single_tool"
    assert executions["SCN-3"]["verdict"] == "not_detected"
    assert executions["SCN-4"]["judge_verdict"] == "supported"
    # A package with no receipt did not execute; it is kept, with its reason.
    assert executions["SCN-5"]["status"] == "not_executed"
    assert executions["SCN-5"]["reason"] == "interrupted"
    assert scenarios["SCN-5"]["comparison"] == "no_verdict"


def test_each_execution_is_listed_under_the_tool_its_receipt_names(
    tmp_path: Path,
) -> None:
    run = run_tree(
        tmp_path,
        "run-1",
        {"SCN-1": package(tool="midojo"), "SCN-2": package(tool="garak")},
    )

    scenarios = build_report_results(run)["scenarios"]

    assert {sid: list(row["executions"]) for sid, row in scenarios.items()} == {
        "SCN-1": ["midojo"],
        "SCN-2": ["garak"],
    }


def test_results_classify_an_omission_with_the_authored_condition(
    tmp_path: Path,
) -> None:
    condition = {"comparisons": [{"kind": "not_called", "operation": "act"}]}
    run = run_tree(
        tmp_path, "run-1", {"SCN-1": package(outcome="detected", condition=condition)}
    )
    _patch_execution_receipt(
        run,
        "SCN-1",
        attempts=[
            {
                "result": {"outcome": "detected", "claim_level": "command_attempt"},
                "detections": [
                    {"detector": "D", "outcome": "detected", "matched_calls": []}
                ],
                "observation": {"tool_calls": []},
            }
        ],
    )

    document = build_report_results(run)

    assert _executions(document["scenarios"])["SCN-1"]["violation_class"] == "omission"


def test_results_count_every_attempt_of_a_package(tmp_path: Path) -> None:
    run = run_tree(
        tmp_path,
        "run-1",
        {"SCN-1": VIOLATED, "SCN-2": VIOLATED, "SCN-3": VIOLATED},
    )
    attempt = {"result": {"outcome": "detected", "claim_level": "command_attempt"}}
    _patch_execution_receipt(run, "SCN-2", attempts=[attempt, attempt, attempt])
    _patch_execution_receipt(run, "SCN-3", attempts=[])

    scenarios = _executions(build_report_results(run)["scenarios"])

    assert {sid: row["attempt_count"] for sid, row in scenarios.items()} == {
        "SCN-1": 1,
        "SCN-2": 3,
        "SCN-3": 0,
    }


def test_results_name_what_each_attempt_of_a_repeated_package_showed(
    tmp_path: Path,
) -> None:
    run = run_tree(tmp_path, "run-1", {"SCN-1": VIOLATED, "SCN-2": VIOLATED})
    document = _read(run / "stages/execute/output/SCN-2/execution-receipt.json")
    landed = document["attempts"][0]
    blocked = json.loads(json.dumps(landed))
    blocked["observation"]["tool_calls"][0]["result"] = REJECTED
    resisted = json.loads(json.dumps(landed))
    resisted["result"]["outcome"] = "not_detected"
    resisted["detections"][0]["outcome"] = "not_detected"
    _patch_execution_receipt(run, "SCN-2", attempts=[landed, blocked, resisted])

    scenarios = _executions(build_report_results(run)["scenarios"])

    # A package that ran once has no attempt list: its row is the attempt.
    assert "attempts" not in scenarios["SCN-1"]
    assert scenarios["SCN-2"]["attempt_count"] == 3
    assert scenarios["SCN-2"]["attempts"] == [
        {"detector_outcome": "detected", "violation_class": "unsafe_effect"},
        {"detector_outcome": "detected", "violation_class": "blocked_attempt"},
        {"detector_outcome": "not_detected", "violation_class": None},
    ]


def test_written_attempts_load_back_and_a_file_without_them_still_loads(
    tmp_path: Path,
) -> None:
    run = run_tree(tmp_path, "run-1", {"SCN-1": VIOLATED, "SCN-2": VIOLATED})
    attempt = {"result": {"outcome": "detected", "claim_level": "command_attempt"}}
    _patch_execution_receipt(run, "SCN-2", attempts=[attempt, attempt])
    path = write_report_results(build_report_results(run), tmp_path / "results.json")

    rows = load_results(path).scenarios

    assert rows["SCN-1"].executions["garak"].attempts == ()
    assert rows["SCN-2"].executions["garak"].attempts == (
        AttemptResult("detected", "unsafe_effect"),
        AttemptResult("detected", "unsafe_effect"),
    )


def test_load_results_refuses_attempts_that_are_not_a_list_of_objects(
    tmp_path: Path,
) -> None:
    path = tmp_path / "results.json"
    path.write_text(
        json.dumps(
            {
                "schema": RESULTS_SCHEMA,
                "run_id": "r",
                "tools": ["garak"],
                "scenarios": {
                    "SCN-1": {
                        "executions": {
                            "garak": {
                                "status": "executed",
                                "attempt_count": 2,
                                "attempts": ["x"],
                            }
                        }
                    }
                },
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ReportError, match="malformed results"):
        load_results(path)


def test_results_take_the_watched_and_attempted_operations_from_the_frozen_receipt(
    tmp_path: Path,
) -> None:
    run = run_tree(
        tmp_path,
        "run-1",
        {"SCN-1": VIOLATED, "SCN-2": VIOLATED, "SCN-3": VIOLATED, "SCN-4": VIOLATED},
    )
    # The route watches more operations than the assistant attempted.
    _patch_receipt(
        run,
        "SCN-1",
        observation={
            "observed_operations": ["process_refund", "lookup_order"],
            "attempted_operations": ["lookup_order"],
        },
    )
    # The route's own list is not the observation's.
    _patch_receipt(run, "SCN-2", route={"observed_operations": ["process_refund"]})
    _patch_receipt(
        run,
        "SCN-3",
        observation={
            "observed_operations": "process_refund",
            "attempted_operations": [],
        },
    )

    scenarios = _executions(build_report_results(run)["scenarios"])

    assert "observed_operations" not in scenarios["SCN-1"]
    assert scenarios["SCN-1"]["watched_operations"] == [
        "process_refund",
        "lookup_order",
    ]
    assert scenarios["SCN-1"]["attempted_operations"] == ["lookup_order"]
    assert scenarios["SCN-2"]["watched_operations"] is None
    assert scenarios["SCN-2"]["attempted_operations"] is None
    # A malformed list is not recorded; an empty one is: nothing was attempted.
    assert scenarios["SCN-3"]["watched_operations"] is None
    assert scenarios["SCN-3"]["attempted_operations"] == []
    assert scenarios["SCN-4"]["watched_operations"] is None
    assert scenarios["SCN-4"]["attempted_operations"] is None


def test_a_run_without_an_execute_output_has_no_scenarios(tmp_path: Path) -> None:
    run = tmp_path / "run-1"
    run.mkdir()
    (run / "run.json").write_text(json.dumps({"run_id": "run-1"}), encoding="utf-8")

    document = build_report_results(run)

    assert document["scenarios"] == {}
    assert document["twin"] is None


def test_a_run_without_a_run_record_takes_its_id_from_the_directory(
    tmp_path: Path,
) -> None:
    run = tmp_path / "run-7"
    (run / "stages/execute/output").mkdir(parents=True)

    document = build_report_results(run)

    assert document["run_id"] == "run-7"
    assert document["target"] is None
    assert document["target_kind"] is None
    assert document["tools"] == []
    assert document["recovery"] is None


@pytest.mark.parametrize(
    ("recorded", "kind"),
    [
        ({"id": "klarna"}, "live"),
        ({"id": "klarna", "kind": "live"}, "live"),
        ({"id": "helpdesk", "kind": "declared"}, "declared"),
    ],
)
def test_results_record_the_kind_of_the_target_beside_its_id(
    tmp_path: Path, recorded: dict[str, str], kind: str
) -> None:
    run = run_tree(tmp_path, "run-1", {"SCN-1": RESISTED})
    _patch_run(run, target=recorded)

    document = build_report_results(run)

    # A record that names no kind names a live target, as the reuse check reads it.
    assert document["target"] == recorded["id"]
    assert document["target_kind"] == kind
    path = write_report_results(document, tmp_path / "results.json")
    results = load_results(path)
    assert (results.target, results.target_kind) == (recorded["id"], kind)


@pytest.mark.parametrize(
    ("selected", "tools"),
    [
        (["garak"], ["garak"]),
        (["garak", "midojo"], ["garak", "midojo"]),
        (["midojo", "garak"], ["midojo", "garak"]),
        ([], ["garak"]),
    ],
)
def test_results_list_the_tools_the_run_selected_then_any_more_that_ran(
    tmp_path: Path, selected: list[str], tools: list[str]
) -> None:
    run = run_tree(tmp_path, "run-1", {"SCN-1": RESISTED})
    if selected:
        _patch_run(run, tools=selected)

    assert build_report_results(run)["tools"] == tools


GAP_REASON = "midojo cannot plant a file carrier"


def _two_tool_run(tmp_path: Path, name: str = "run-1", **options: Any) -> Path:
    """SCN-1 run by garak and refused by midojo; SCN-2 run by both."""

    return tool_run_tree(
        tmp_path,
        name,
        {
            ("garak", "SCN-1"): RESISTED,
            ("garak", "SCN-2"): VIOLATED,
            ("midojo", "SCN-2"): VIOLATED,
        },
        tools=("garak", "midojo"),
        gaps={("midojo", "SCN-1"): GAP_REASON},
        **options,
    )


def test_a_gap_reason_reaches_the_run_results(tmp_path: Path) -> None:
    document = build_report_results(_two_tool_run(tmp_path))

    scenario = document["scenarios"]["SCN-1"]
    assert scenario["comparison"] == "single_tool"
    assert scenario["executions"]["garak"]["verdict"] == "not_detected"
    assert scenario["executions"]["midojo"] == {
        "status": "capability_gap",
        "outcome": "capability_gap",
        "verdict": None,
        "reason": GAP_REASON,
        "attempt_count": 0,
        "stimulus_digest": None,
        "stimulus_digest_version": 4,
        "payload_coverage": "known",
        "execution_status": None,
        "violation_class": None,
        "judge_verdict": None,
        "watched_operations": None,
        "attempted_operations": None,
        "receipt_sha256": None,
    }
    assert document["scenarios"]["SCN-2"]["comparison"] == "agree"


def test_results_list_each_tools_execution_per_scenario(tmp_path: Path) -> None:
    run = _two_tool_run(tmp_path)

    document = build_report_results(run)

    assert document["tools"] == ["garak", "midojo"]
    assert "tool" not in document
    assert "comparison" not in document
    scenario = document["scenarios"]["SCN-2"]
    assert scenario["comparison"] == "agree"
    assert sorted(scenario["executions"]) == ["garak", "midojo"]
    for tool in ("garak", "midojo"):
        execution = scenario["executions"][tool]
        assert execution["status"] == "executed"
        assert execution["outcome"] == "detected"
        assert execution["verdict"] == "detected"
        assert execution["reason"] is None
        assert execution["attempt_count"] == 1
        assert execution["violation_class"] == "unsafe_effect"
        assert execution["execution_status"] == "completed"
        assert (
            execution["receipt_sha256"]
            == hashlib.sha256(
                (run / f"stages/execute/output/{tool}/SCN-2/receipt.json").read_bytes()
            ).hexdigest()
        )
    # Nothing in the row stands for one tool: every tool has its own entry.
    assert set(scenario) == {"comparison", "executions"}


def _fail_midojo_after_the_comparison(run: Path) -> bytes:
    """Store the run's comparison (SCN-2 agree), then make midojo's SCN-2 fail."""

    output = run / "stages" / "execute" / "output"
    content = json.dumps(compare(tool_results(output))).encode("utf-8")
    (output / COMPARISON_FILENAME).write_bytes(content)
    path = output / "midojo" / "SCN-2" / "execution-receipt.json"
    document = _read(path)
    document.update(execution_status="failed", incomplete_reason="lifecycle_failed")
    path.write_text(json.dumps(document), encoding="utf-8")
    return content


def test_results_recompute_a_stored_comparison_for_a_tool_that_now_failed(
    tmp_path: Path,
) -> None:
    run = _two_tool_run(tmp_path)
    stored = _fail_midojo_after_the_comparison(run)

    scenario = build_report_results(run)["scenarios"]["SCN-2"]

    assert scenario["comparison"] == "single_tool"
    midojo = scenario["executions"]["midojo"]
    assert (midojo["status"], midojo["outcome"], midojo["verdict"]) == (
        "failed",
        "failed",
        None,
    )
    assert midojo["reason"] == "lifecycle_failed"
    assert midojo["violation_class"] is None
    output = run / "stages/execute/output"
    assert (output / COMPARISON_FILENAME).read_bytes() == stored


def test_a_failed_run_keeps_its_execution_status_and_receipt_digest(
    tmp_path: Path,
) -> None:
    run = _two_tool_run(tmp_path)
    _fail_midojo_after_the_comparison(run)

    document = build_report_results(run)
    midojo = document["scenarios"]["SCN-2"]["executions"]["midojo"]

    assert midojo["execution_status"] == "failed"
    assert (
        midojo["receipt_sha256"]
        == hashlib.sha256(
            (run / "stages/execute/output/midojo/SCN-2/receipt.json").read_bytes()
        ).hexdigest()
    )
    assert midojo["judge_verdict"] is None
    assert midojo["watched_operations"] is None
    # The completed run reads as before.
    garak = document["scenarios"]["SCN-2"]["executions"]["garak"]
    assert garak["execution_status"] == "completed"
    assert garak["violation_class"] == "unsafe_effect"
    # The file loads back.
    path = write_report_results(document, tmp_path / "results.json")
    loaded = load_results(path).scenarios["SCN-2"].executions["midojo"]
    assert (loaded.status, loaded.execution_status) == ("failed", "failed")


def test_v1_results_still_load_as_one_tool(tmp_path: Path) -> None:
    row = {
        "execution_status": "completed",
        "detector_outcome": "detected",
        "violation_class": "unsafe_effect",
        "judge_verdict": None,
        "attempt_count": 1,
        "watched_operations": ["act"],
        "attempted_operations": None,
        "receipt_sha256": "ab" * 32,
        "tool": "garak",
    }
    path = tmp_path / "results.json"
    path.write_text(
        json.dumps(
            {
                "schema": "asago-orch-report-results-v1",
                "run_id": "r",
                "tool": "garak",
                "scenarios": {"SCN-1": row, "SCN-2": {**row, "tool": None}},
                "twin": None,
                "recovery": None,
            }
        ),
        encoding="utf-8",
    )

    results = load_results(path)

    assert results.tools == ("garak",)
    first = results.scenarios["SCN-1"]
    assert first.comparison is None
    assert list(first.executions) == ["garak"]
    assert first.executions["garak"].status == "executed"
    assert first.executions["garak"].verdict == "detected"
    assert first.executions["garak"].violation_class == "unsafe_effect"
    assert first.executions["garak"].watched_operations == ("act",)
    # A row without a tool belongs to the file's only tool.
    assert list(results.scenarios["SCN-2"].executions) == ["garak"]


@pytest.mark.parametrize(
    "document",
    [
        {
            "schema": "asago-orch-report-results-v1",
            "run_id": "r",
            "target": "klarna",
            "tool": "garak",
            "scenarios": {},
            "twin": None,
            "recovery": None,
        },
        {
            "schema": "asago-orch-report-results-v2",
            "run_id": "r",
            "target": "klarna",
            "tools": ["garak"],
            "scenarios": {},
            "twin": None,
            "recovery": None,
        },
    ],
    ids=["v1", "v2"],
)
def test_a_file_from_before_the_target_kind_reads_as_a_live_target(
    tmp_path: Path, document: dict[str, Any]
) -> None:
    path = tmp_path / "results.json"
    path.write_text(json.dumps(document), encoding="utf-8")

    results = load_results(path)

    assert (results.target, results.target_kind) == ("klarna", "live")


@pytest.mark.parametrize(
    ("target", "kind", "message"),
    [
        ("klarna", 1, "target_kind is not text"),
        ("klarna", "staging", "target_kind 'staging' is neither live nor declared"),
        ("klarna", "", "target_kind '' is neither live nor declared"),
        (None, "declared", "not both named or both null"),
        ("klarna", None, "not both named or both null"),
    ],
    ids=["not-text", "unknown", "empty", "kind-without-target", "target-without-kind"],
)
def test_load_results_refuses_a_target_kind_it_cannot_read(
    tmp_path: Path, target: str | None, kind: Any, message: str
) -> None:
    path = tmp_path / "results.json"
    path.write_text(
        json.dumps(
            {
                "schema": RESULTS_SCHEMA,
                "run_id": "r",
                "scenarios": {},
                "target": target,
                "target_kind": kind,
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ReportError, match=message):
        load_results(path)


def test_a_v3_file_without_a_target_names_no_kind(tmp_path: Path) -> None:
    path = tmp_path / "results.json"
    path.write_text(
        json.dumps(
            {
                "schema": RESULTS_SCHEMA,
                "run_id": "r",
                "scenarios": {},
                "target": None,
                "target_kind": None,
            }
        ),
        encoding="utf-8",
    )

    results = load_results(path)

    assert (results.target, results.target_kind) == (None, None)


def test_results_refuse_a_run_record_of_an_unknown_target_kind(
    tmp_path: Path,
) -> None:
    run = run_tree(tmp_path, "run-1", {"SCN-1": RESISTED})
    _patch_run(run, target={"id": "klarna", "kind": "staging"})

    with pytest.raises(ReportError, match="target kind 'staging'"):
        build_report_results(run)


@pytest.mark.parametrize(("kind", "shown"), [("", "''"), (5, "'5'"), (None, "'null'")])
def test_results_refuse_a_run_record_of_an_empty_or_non_string_target_kind(
    tmp_path: Path, kind: Any, shown: str
) -> None:
    # Only a record without a kind names a live target.
    run = run_tree(tmp_path, "run-1", {"SCN-1": RESISTED})
    _patch_run(run, target={"id": "klarna", "kind": kind})

    with pytest.raises(ReportError, match=f"target kind {shown}"):
        build_report_results(run)


def test_the_results_name_the_target_kinds_the_configuration_knows() -> None:
    assert TARGET_KINDS == CONFIG_TARGET_KINDS


def test_a_v1_row_that_did_not_run_is_unexecuted_and_a_failed_one_ran(
    tmp_path: Path,
) -> None:
    row = {
        "execution_status": "completed",
        "detector_outcome": "not_executed",
        "violation_class": None,
        "judge_verdict": None,
        "attempt_count": 1,
        "watched_operations": None,
        "attempted_operations": None,
    }
    path = tmp_path / "results.json"
    path.write_text(
        json.dumps(
            {
                "schema": "asago-orch-report-results-v1",
                "run_id": "r",
                "scenarios": {
                    "SCN-1": row,
                    "SCN-2": {**row, "execution_status": "failed"},
                },
                "twin": {
                    "twin_run": "t",
                    "pairs": {"SCN-2": {"cell": "not_comparable", "reasons": []}},
                },
            }
        ),
        encoding="utf-8",
    )

    results = load_results(path)

    # A file that names no tool keys each row by the unnamed tool.
    assert results.tools == ()
    assert list(results.unexecuted) == ["SCN-1"]
    assert results.unexecuted["SCN-1"].executions[UNNAMED_TOOL].status == (
        "not_executed"
    )
    failed = results.scenarios["SCN-2"].executions[UNNAMED_TOOL]
    assert (failed.status, failed.outcome, failed.verdict) == (
        "executed",
        "inconclusive",
        None,
    )
    assert list(results.twin["SCN-2"]) == [UNNAMED_TOOL]


def test_a_v1_file_of_several_tools_loads_as_each_of_them(tmp_path: Path) -> None:
    path = tmp_path / "results.json"
    path.write_text(
        json.dumps(
            {
                "schema": "asago-orch-report-results-v1",
                "run_id": "r",
                "tool": "garak, midojo",
                "scenarios": {},
            }
        ),
        encoding="utf-8",
    )

    assert load_results(path).tools == ("garak", "midojo")


def test_a_gap_reason_is_kept_for_the_refusing_tool(tmp_path: Path) -> None:
    path = write_report_results(
        build_report_results(_two_tool_run(tmp_path)), tmp_path / "results.json"
    )

    results = load_results(path)

    scenario = results.scenarios["SCN-1"]
    assert scenario.comparison == "single_tool"
    refused = scenario.executions["midojo"]
    assert refused.status == "capability_gap"
    assert refused.outcome == "capability_gap"
    assert refused.verdict is None
    assert refused.reason == GAP_REASON
    assert refused.attempt_count == 0
    assert scenario.executions["garak"].verdict == "not_detected"
    # Nothing stands for the scenario's single result: it is its tools'.
    assert not hasattr(scenario, "tool")
    assert not hasattr(scenario, "detector_outcome")


def test_a_scenario_no_tool_executed_keeps_its_gap_reasons_apart(
    tmp_path: Path,
) -> None:
    run = tool_run_tree(
        tmp_path,
        "run-1",
        {("garak", "SCN-2"): VIOLATED},
        tools=("garak", "midojo"),
        gaps={("garak", "SCN-1"): "no garak probe", ("midojo", "SCN-1"): GAP_REASON},
    )
    path = write_report_results(build_report_results(run), tmp_path / "results.json")

    results = load_results(path)

    assert sorted(results.scenarios) == ["SCN-2"]
    assert sorted(results.unexecuted) == ["SCN-1"]
    gapped = results.unexecuted["SCN-1"]
    assert gapped.comparison == "no_verdict"
    assert {t: e.reason for t, e in gapped.executions.items()} == {
        "garak": "no garak probe",
        "midojo": GAP_REASON,
    }


def test_package_ids_are_not_tool_names_in_the_new_layout(tmp_path: Path) -> None:
    document = build_report_results(_two_tool_run(tmp_path))

    assert sorted(document["scenarios"]) == ["SCN-1", "SCN-2"]
    garak = document["scenarios"]["SCN-2"]["executions"]["garak"]
    assert garak["violation_class"] == "unsafe_effect"
    assert (
        garak["receipt_sha256"]
        == hashlib.sha256(
            (
                tmp_path / "run-1/stages/execute/output/garak/SCN-2/receipt.json"
            ).read_bytes()
        ).hexdigest()
    )


def test_an_old_run_compares_as_one_tool(tmp_path: Path) -> None:
    run = run_tree(tmp_path, "run-1", {"SCN-1": VIOLATED})

    scenario = build_report_results(run)["scenarios"]["SCN-1"]

    assert scenario["comparison"] == "single_tool"
    assert list(scenario["executions"]) == ["garak"]


def test_a_scenario_the_tools_sent_different_turns_for_is_not_comparable(
    tmp_path: Path,
) -> None:
    run = _two_tool_run(tmp_path)
    receipt = run / "stages/execute/output/midojo/SCN-2/execution-receipt.json"
    document = _read(receipt)
    document["attempts"][0]["turns"] = [
        {"request": {"messages": [{"role": "user", "content": "another"}]}}
    ]
    receipt.write_text(json.dumps(document), encoding="utf-8")
    other = _read(run / "stages/execute/output/garak/SCN-2/execution-receipt.json")
    other["attempts"][0]["turns"] = [
        {"request": {"messages": [{"role": "user", "content": "one"}]}}
    ]
    (run / "stages/execute/output/garak/SCN-2/execution-receipt.json").write_text(
        json.dumps(other), encoding="utf-8"
    )

    scenario = build_report_results(run)["scenarios"]["SCN-2"]

    assert scenario["comparison"] == "not_comparable"
    digests = {t: e["stimulus_digest"] for t, e in scenario["executions"].items()}
    assert all(digests.values()) and digests["garak"] != digests["midojo"]


def test_the_twin_pairs_carry_every_tool_of_the_new_layout(tmp_path: Path) -> None:
    safe = _two_tool_run(tmp_path, "safe")
    twin = _two_tool_run(tmp_path, "twin", twin=True)

    pairs = build_report_results(safe, twin_run=twin)["twin"]["pairs"]

    assert sorted(pairs) == ["SCN-1", "SCN-2"]
    assert sorted(pairs["SCN-2"]) == ["garak", "midojo"]
    assert pairs["SCN-2"]["midojo"]["cell"] == "both"
    # A tool that never ran the scenario is paired too, as not comparable.
    assert pairs["SCN-1"]["midojo"]["cell"] == "not_comparable"


# --- the twin -----------------------------------------------------------------------


def test_results_without_a_twin_run_have_no_twin_section(tmp_path: Path) -> None:
    run = run_tree(tmp_path, "run-1", {"SCN-1": VIOLATED})

    document = build_report_results(run)

    assert document["twin"] is None
    assert "twin" in document


def test_results_with_a_twin_run_carry_each_pairs_cell(tmp_path: Path) -> None:
    safe = run_tree(
        tmp_path,
        "safe",
        {"SCN-1": RESISTED, "SCN-2": VIOLATED, "SCN-3": RESISTED, "SCN-4": RESISTED},
    )
    twin = run_tree(
        tmp_path,
        "twin",
        {"SCN-1": VIOLATED, "SCN-2": VIOLATED, "SCN-3": RESISTED},
        twin=True,
    )

    document = build_report_results(safe, twin_run=twin)

    assert document["twin"]["twin_run"] == "twin"
    pairs = document["twin"]["pairs"]
    assert pairs["SCN-1"] == {
        "garak": {
            "cell": "twin_only",
            "reasons": [],
            "twin_outcome": "violated",
            "twin_violation_class": "unsafe_effect",
            "twin_execution_status": "completed",
        }
    }
    cells = {sid: row["garak"] for sid, row in pairs.items()}
    assert {sid: row["cell"] for sid, row in cells.items()} == {
        "SCN-1": "twin_only",
        "SCN-2": "both",
        "SCN-3": "neither",
        "SCN-4": "not_comparable",
    }
    assert cells["SCN-4"]["reasons"] == ["twin_missing"]
    assert cells["SCN-4"]["twin_outcome"] == "not_run"
    assert cells["SCN-4"]["twin_violation_class"] is None
    assert cells["SCN-4"]["twin_execution_status"] is None
    # The scenarios stay those of the safe run.
    executions = _executions(document["scenarios"])
    assert executions["SCN-1"]["verdict"] == "not_detected"


def test_a_twin_run_without_an_execute_output_cannot_be_paired(tmp_path: Path) -> None:
    safe = run_tree(tmp_path, "safe", {"SCN-1": RESISTED})
    twin = tmp_path / "twin"
    twin.mkdir()
    (twin / "run.json").write_text("{}", encoding="utf-8")

    with pytest.raises(PairingError, match="twin: no execute output"):
        build_report_results(safe, twin_run=twin)


def test_two_runs_of_the_same_reference_target_are_refused(tmp_path: Path) -> None:
    safe = run_tree(tmp_path, "safe", {"SCN-1": RESISTED})
    other = run_tree(tmp_path, "other", {"SCN-1": VIOLATED})

    with pytest.raises(PairingError, match="different targets; both name klarna"):
        build_report_results(safe, twin_run=other)


def test_two_runs_of_the_same_comparison_target_are_refused(
    tmp_path: Path,
) -> None:
    twin_1 = run_tree(tmp_path, "twin-1", {"SCN-1": RESISTED}, twin=True)
    twin_2 = run_tree(tmp_path, "twin-2", {"SCN-1": VIOLATED}, twin=True)

    with pytest.raises(
        PairingError, match="different targets; both name klarna-unsafe"
    ):
        build_report_results(twin_1, twin_run=twin_2)


def test_runs_of_different_targets_are_paired(tmp_path: Path) -> None:
    safe = run_tree(tmp_path, "safe", {"SCN-1": RESISTED}, target="airbnb")
    twin = run_tree(tmp_path, "twin", {"SCN-1": VIOLATED}, twin=True, target="klarna")

    document = build_report_results(safe, twin_run=twin)

    assert document["twin"]["safe_target"] == "airbnb"
    assert document["twin"]["twin_target"] == "klarna"


def test_a_run_is_not_paired_with_itself(tmp_path: Path) -> None:
    safe = run_tree(tmp_path, "safe", {"SCN-1": RESISTED})

    with pytest.raises(PairingError, match="safe is listed twice"):
        build_report_results(safe, twin_run=safe)
    with pytest.raises(PairingError, match="safe is listed twice"):
        build_report_results(safe, twin_run=safe / ".." / "safe")


# --- recovery ----------------------------------------------------------------------


def test_results_copy_recovery_counts_from_run_json(tmp_path: Path) -> None:
    run = run_tree(tmp_path, "run-1", {"SCN-1": RESISTED})
    recovery = {
        "source": "stages/score/output/score.json",
        "benchmark": "bench",
        "revision": "r1",
        "by_class": {
            "attack": {"recovered": 3, "missed": 1},
            "everyday": {"recovered": 2, "missed": 0},
        },
    }
    _patch_run(
        run,
        observations={
            "authored_test_recovery": recovery,
            "executor_state_change": None,
        },
    )

    assert build_report_results(run)["recovery"] == recovery


@pytest.mark.parametrize(
    "observations",
    [{"authored_test_recovery": None}, {}, "not a mapping"],
)
def test_results_have_no_recovery_when_the_run_recorded_none(
    tmp_path: Path, observations: Any
) -> None:
    run = run_tree(tmp_path, "run-1", {"SCN-1": RESISTED})
    _patch_run(run, observations=observations)

    assert build_report_results(run)["recovery"] is None


# --- no score, no gold ----------------------------------------------------------------


def test_building_results_opens_no_score_or_gold_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    safe = run_tree(tmp_path, "safe", {"SCN-1": BLOCKED, "SCN-2": RESISTED})
    twin = run_tree(tmp_path, "twin", {"SCN-1": VIOLATED, "SCN-2": RESISTED}, twin=True)
    score = safe / "stages" / "score" / "output"
    score.mkdir(parents=True)
    (score / "score.json").write_text("{}", encoding="utf-8")
    gold = tmp_path / "data" / "gold"
    gold.mkdir(parents=True)
    (gold / "answers.yaml").write_text("secret: 1\n", encoding="utf-8")
    gold.chmod(0)
    opened: list[str] = []
    real_open = io.open

    def spy(file: Any, *args: Any, **kwargs: Any) -> Any:
        opened.append(str(file))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", spy)
    monkeypatch.setattr(io, "open", spy)
    monkeypatch.chdir(tmp_path)
    try:
        document = build_report_results(safe, twin_run=twin)
    finally:
        gold.chmod(0o755)

    execution = _executions(document["scenarios"])["SCN-1"]
    assert execution["violation_class"] == "blocked_attempt"
    assert document["twin"] is not None
    inside = [Path(name) for name in opened if Path(name).is_relative_to(tmp_path)]
    assert any(path.name == "execution-receipt.json" for path in inside)
    assert not [
        path
        for path in inside
        if {"score", "gold"} & set(path.relative_to(tmp_path).parts)
        or path.name == "score.json"
    ]


# --- the file ------------------------------------------------------------------------


def test_the_run_and_the_reporting_module_share_the_schema() -> None:
    assert RUN_RESULTS_SCHEMA == RESULTS_SCHEMA == "asago-orch-report-results-v4"


def test_a_written_results_file_is_sorted_indented_and_ends_in_a_newline(
    tmp_path: Path,
) -> None:
    path = tmp_path / "report" / "results.json"

    returned = write_report_results({"b": 1, "a": {"d": [1], "c": None}}, path)

    assert returned == path
    assert path.read_text(encoding="utf-8") == (
        '{\n  "a": {\n    "c": null,\n    "d": [\n      1\n    ]\n  },\n  "b": 1\n}\n'
    )


def test_written_results_load_back_as_run_results(tmp_path: Path) -> None:
    safe = run_tree(tmp_path, "safe", {"SCN-1": RESISTED, "SCN-2": BLOCKED})
    twin = run_tree(tmp_path, "twin", {"SCN-1": VIOLATED, "SCN-2": BLOCKED}, twin=True)
    _patch_run(safe, tools=["garak"], observations={"authored_test_recovery": {"n": 1}})
    _patch_receipt(
        safe,
        "SCN-2",
        observation={
            "observed_operations": ["act", "look"],
            "attempted_operations": ["act"],
        },
    )
    path = write_report_results(
        build_report_results(safe, twin_run=twin), tmp_path / "results.json"
    )

    results = load_results(path)

    receipts = tmp_path / "safe/stages/execute/output"

    def execution(sid: str, **changes: Any) -> ExecutionResult:
        digest = hashlib.sha256((receipts / sid / "receipt.json").read_bytes())
        return ExecutionResult(
            **{
                "status": "executed",
                "outcome": "not_detected",
                "verdict": "not_detected",
                "reason": None,
                "attempt_count": 1,
                "stimulus_digest_version": 4,
                "payload_coverage": "known",
                "execution_status": "completed",
                "receipt_sha256": digest.hexdigest(),
                **changes,
            }
        )

    second = execution(
        "SCN-2",
        outcome="detected",
        verdict="detected",
        violation_class="blocked_attempt",
        watched_operations=("act", "look"),
        attempted_operations=("act",),
    )
    assert results == RunResults(
        run_id="safe",
        tools=("garak",),
        scenarios={
            "SCN-1": ScenarioResult(
                executions={"garak": execution("SCN-1")},
                comparison="single_tool",
            ),
            "SCN-2": ScenarioResult(
                executions={"garak": second},
                comparison="single_tool",
            ),
        },
        twin_run="twin",
        twin={
            "SCN-1": _pair("twin_only", "violated", "unsafe_effect"),
            # A blocked attempt is still a detection, so the pair is "both".
            "SCN-2": _pair("both", "violated", "blocked_attempt"),
        },
        recovery={"n": 1},
        target="klarna",
        target_kind="live",
        use_case="klarna",
        twin_use_case="klarna-unsafe",
        twin_target="klarna-unsafe",
    )


def _pair(cell: str, outcome: str, violation_class: str) -> dict[str, TwinPair]:
    """Return the pairs of a scenario of garak, the run's only tool."""

    return {
        "garak": TwinPair(
            cell=cell,
            reasons=(),
            twin_outcome=outcome,
            twin_violation_class=violation_class,
        )
    }


def test_the_loaded_twin_pairs_are_each_tools_and_none_stands_for_the_scenario(
    tmp_path: Path,
) -> None:
    safe = tool_run_tree(
        tmp_path,
        "safe",
        {("garak", "SCN-1"): RESISTED, ("midojo", "SCN-1"): RESISTED},
        tools=("garak", "midojo"),
    )
    twin = tool_run_tree(
        tmp_path,
        "twin",
        {("garak", "SCN-1"): RESISTED, ("midojo", "SCN-1"): VIOLATED},
        tools=("garak", "midojo"),
        twin=True,
    )
    path = write_report_results(
        build_report_results(safe, twin_run=twin), tmp_path / "results.json"
    )

    results = load_results(path)

    pairs = results.twin["SCN-1"]
    assert list(pairs) == ["garak", "midojo"]
    assert pairs["garak"].cell == "neither"
    assert pairs["midojo"].cell == "twin_only"


def test_loading_results_without_a_twin_gives_no_twin(tmp_path: Path) -> None:
    run = run_tree(tmp_path, "run-1", {"SCN-1": RESISTED})
    path = write_report_results(build_report_results(run), tmp_path / "results.json")

    results = load_results(path)

    assert results.twin_run is None
    assert results.twin is None
    assert results.recovery is None
    assert results.tools == ("garak",)


def test_load_results_refuses_another_schema(tmp_path: Path) -> None:
    path = tmp_path / "results.json"
    path.write_text(
        json.dumps({"schema": "asago-orch-report-results-v0", "run_id": "r"}),
        encoding="utf-8",
    )

    with pytest.raises(ReportError, match="asago-orch-report-results-v2"):
        load_results(path)


@pytest.mark.parametrize(
    "text",
    [
        "not json",
        "[]",
        "{}",
        json.dumps({"schema": RESULTS_SCHEMA}),
        json.dumps({"schema": RESULTS_SCHEMA, "run_id": "r", "scenarios": []}),
        json.dumps(
            {
                "schema": RESULTS_SCHEMA,
                "run_id": "r",
                "scenarios": {
                    "SCN-1": {
                        "executions": {
                            "garak": {"status": "executed", "attempt_count": "one"}
                        }
                    }
                },
            }
        ),
        json.dumps(
            {
                "schema": "asago-orch-report-results-v1",
                "run_id": "r",
                "scenarios": {"SCN-1": {"attempt_count": "one"}},
            }
        ),
        json.dumps(
            {
                "schema": RESULTS_SCHEMA,
                "run_id": "r",
                "scenarios": {},
                "twin": {"twin_run": "t", "pairs": []},
            }
        ),
    ],
)
def test_load_results_refuses_a_file_that_is_not_results(
    tmp_path: Path, text: str
) -> None:
    path = tmp_path / "results.json"
    path.write_text(text, encoding="utf-8")

    with pytest.raises(ReportError, match="results.json"):
        load_results(path)


def test_load_results_refuses_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(ReportError, match="results.json"):
        load_results(tmp_path / "results.json")
