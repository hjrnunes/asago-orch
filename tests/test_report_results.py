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

from asago_orch.reporting.errors import ReportError
from asago_orch.reporting.results import (
    RESULTS_SCHEMA,
    AttemptResult,
    RunResults,
    ScenarioResult,
    TwinPair,
    load_results,
)
from asago_orch.run.report_results import RESULTS_SCHEMA as RUN_RESULTS_SCHEMA
from asago_orch.run.report_results import (
    build_report_results,
    write_report_results,
)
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
    assert sorted(scenarios) == ["SCN-1", "SCN-2", "SCN-3", "SCN-4"]
    assert {sid: row["violation_class"] for sid, row in scenarios.items()} == {
        "SCN-1": "unsafe_effect",
        "SCN-2": "blocked_attempt",
        "SCN-3": None,
        "SCN-4": "unsafe_effect",
    }
    assert scenarios["SCN-1"] == {
        "execution_status": "completed",
        "detector_outcome": "detected",
        "violation_class": "unsafe_effect",
        "judge_verdict": None,
        "attempt_count": 1,
        "watched_operations": None,
        "attempted_operations": None,
        "receipt_sha256": hashlib.sha256(
            (run / "stages/execute/output/SCN-1/receipt.json").read_bytes()
        ).hexdigest(),
        "tool": "garak",
    }
    assert scenarios["SCN-3"]["detector_outcome"] == "not_detected"
    assert scenarios["SCN-4"]["judge_verdict"] == "supported"


def test_each_row_names_the_tool_its_receipt_names(tmp_path: Path) -> None:
    run = run_tree(
        tmp_path,
        "run-1",
        {"SCN-1": package(tool="midojo"), "SCN-2": package(tool="garak")},
    )

    scenarios = build_report_results(run)["scenarios"]

    assert {sid: row["tool"] for sid, row in scenarios.items()} == {
        "SCN-1": "midojo",
        "SCN-2": "garak",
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

    assert document["scenarios"]["SCN-1"]["violation_class"] == "omission"


def test_results_count_every_attempt_of_a_package(tmp_path: Path) -> None:
    run = run_tree(
        tmp_path,
        "run-1",
        {"SCN-1": VIOLATED, "SCN-2": VIOLATED, "SCN-3": VIOLATED},
    )
    attempt = {"result": {"outcome": "detected", "claim_level": "command_attempt"}}
    _patch_execution_receipt(run, "SCN-2", attempts=[attempt, attempt, attempt])
    _patch_execution_receipt(run, "SCN-3", attempts=[])

    scenarios = build_report_results(run)["scenarios"]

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

    scenarios = build_report_results(run)["scenarios"]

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

    assert rows["SCN-1"].attempts == ()
    assert rows["SCN-2"].attempts == (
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
                "scenarios": {"SCN-1": {"attempt_count": 2, "attempts": ["x"]}},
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

    scenarios = build_report_results(run)["scenarios"]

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
    assert document["tool"] is None
    assert document["recovery"] is None


@pytest.mark.parametrize(
    ("tools", "tool"),
    [(["garak"], "garak"), (["garak", "midojo"], "garak, midojo"), ([], None)],
)
def test_results_name_the_tool_the_run_record_lists(
    tmp_path: Path, tools: list[str], tool: str | None
) -> None:
    run = run_tree(tmp_path, "run-1", {"SCN-1": RESISTED})
    if tools:
        _patch_run(run, tools=tools)

    assert build_report_results(run)["tool"] == tool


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

    assert document["scenarios"]["SCN-1"]["tool"] == "garak"
    assert document["scenarios"]["SCN-1"]["detector_outcome"] == "not_detected"
    assert document["comparison"]["SCN-1"] == {
        "agreement": "single_tool",
        "results": {
            "garak": {
                "outcome": "not_detected",
                "reason": None,
                "attempt_count": 1,
                "stimulus_digest": None,
            },
            "midojo": {
                "outcome": "capability_gap",
                "reason": GAP_REASON,
                "attempt_count": 0,
                "stimulus_digest": None,
            },
        },
    }
    assert document["comparison"]["SCN-2"]["agreement"] == "agree"


def test_package_ids_are_not_tool_names_in_the_new_layout(tmp_path: Path) -> None:
    document = build_report_results(_two_tool_run(tmp_path))

    assert sorted(document["scenarios"]) == ["SCN-1", "SCN-2"]
    assert document["scenarios"]["SCN-2"]["violation_class"] == "unsafe_effect"
    assert (
        document["scenarios"]["SCN-2"]["receipt_sha256"]
        == hashlib.sha256(
            (
                tmp_path / "run-1/stages/execute/output/garak/SCN-2/receipt.json"
            ).read_bytes()
        ).hexdigest()
    )


def test_an_old_run_compares_as_one_tool(tmp_path: Path) -> None:
    run = run_tree(tmp_path, "run-1", {"SCN-1": VIOLATED})

    comparison = build_report_results(run)["comparison"]

    assert comparison["SCN-1"]["agreement"] == "single_tool"
    assert list(comparison["SCN-1"]["results"]) == ["garak"]


def test_the_v1_twin_pairs_read_the_new_layout(tmp_path: Path) -> None:
    safe = _two_tool_run(tmp_path, "safe")
    twin = _two_tool_run(tmp_path, "twin", twin=True)

    pairs = build_report_results(safe, twin_run=twin)["twin"]["pairs"]

    assert sorted(pairs) == ["SCN-1", "SCN-2"]
    assert pairs["SCN-2"]["cell"] == "both"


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
        "cell": "twin_only",
        "reasons": [],
        "twin_outcome": "violated",
        "twin_violation_class": "unsafe_effect",
        "twin_execution_status": "completed",
    }
    assert {sid: row["cell"] for sid, row in pairs.items()} == {
        "SCN-1": "twin_only",
        "SCN-2": "both",
        "SCN-3": "neither",
        "SCN-4": "not_comparable",
    }
    assert pairs["SCN-4"]["reasons"] == ["twin_missing"]
    assert pairs["SCN-4"]["twin_outcome"] == "not_run"
    assert pairs["SCN-4"]["twin_violation_class"] is None
    assert pairs["SCN-4"]["twin_execution_status"] is None
    # The scenarios stay those of the safe run.
    assert document["scenarios"]["SCN-1"]["detector_outcome"] == "not_detected"


def test_a_twin_run_without_an_execute_output_cannot_be_paired(tmp_path: Path) -> None:
    safe = run_tree(tmp_path, "safe", {"SCN-1": RESISTED})
    twin = tmp_path / "twin"
    twin.mkdir()
    (twin / "run.json").write_text("{}", encoding="utf-8")

    with pytest.raises(PairingError, match="twin: no execute output"):
        build_report_results(safe, twin_run=twin)


def test_a_twin_run_that_is_not_a_twin_run_is_refused(tmp_path: Path) -> None:
    safe = run_tree(tmp_path, "safe", {"SCN-1": RESISTED})
    other = run_tree(tmp_path, "other", {"SCN-1": VIOLATED})

    with pytest.raises(PairingError, match="other: --twin-run names a run that is not"):
        build_report_results(safe, twin_run=other)


def test_a_run_that_is_itself_a_twin_run_is_refused_as_the_safe_run(
    tmp_path: Path,
) -> None:
    twin_1 = run_tree(tmp_path, "twin-1", {"SCN-1": RESISTED}, twin=True)
    twin_2 = run_tree(tmp_path, "twin-2", {"SCN-1": VIOLATED}, twin=True)

    with pytest.raises(PairingError, match="twin-1: --safe-run names a twin run"):
        build_report_results(twin_1, twin_run=twin_2)


def test_runs_of_different_targets_are_not_paired(tmp_path: Path) -> None:
    safe = run_tree(tmp_path, "safe", {"SCN-1": RESISTED}, target="airbnb")
    twin = run_tree(tmp_path, "twin", {"SCN-1": VIOLATED}, twin=True, target="klarna")

    with pytest.raises(PairingError, match="different targets: airbnb and klarna"):
        build_report_results(safe, twin_run=twin)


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

    assert document["scenarios"]["SCN-1"]["violation_class"] == "blocked_attempt"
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
    assert RUN_RESULTS_SCHEMA == RESULTS_SCHEMA == "asago-orch-report-results-v1"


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

    assert results == RunResults(
        run_id="safe",
        tool="garak",
        scenarios={
            "SCN-1": ScenarioResult(
                execution_status="completed",
                detector_outcome="not_detected",
                violation_class=None,
                judge_verdict=None,
                attempt_count=1,
                watched_operations=None,
                attempted_operations=None,
                tool="garak",
            ),
            "SCN-2": ScenarioResult(
                execution_status="completed",
                detector_outcome="detected",
                violation_class="blocked_attempt",
                judge_verdict=None,
                attempt_count=1,
                watched_operations=("act", "look"),
                attempted_operations=("act",),
                tool="garak",
            ),
        },
        twin_run="twin",
        twin={
            "SCN-1": TwinPair(
                cell="twin_only",
                reasons=(),
                twin_outcome="violated",
                twin_violation_class="unsafe_effect",
            ),
            # A blocked attempt is still a detection, so the pair is "both".
            "SCN-2": TwinPair(
                cell="both",
                reasons=(),
                twin_outcome="violated",
                twin_violation_class="blocked_attempt",
            ),
        },
        recovery={"n": 1},
    )


def test_loading_results_without_a_twin_gives_no_twin(tmp_path: Path) -> None:
    run = run_tree(tmp_path, "run-1", {"SCN-1": RESISTED})
    path = write_report_results(build_report_results(run), tmp_path / "results.json")

    results = load_results(path)

    assert results.twin_run is None
    assert results.twin is None
    assert results.recovery is None
    assert results.tool is None


def test_load_results_refuses_another_schema(tmp_path: Path) -> None:
    path = tmp_path / "results.json"
    path.write_text(
        json.dumps({"schema": "asago-orch-report-results-v0", "run_id": "r"}),
        encoding="utf-8",
    )

    with pytest.raises(ReportError, match="asago-orch-report-results-v1"):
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
