"""Offline tests for the gold-free evaluate stage."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from evaluate_support import SNAPSHOT_DIRECTORY, WRITERS, normalized, read_json
from run_record_builder import create_run_record
from test_score import (  # noqa: F401  # consumer_preflight is an autouse fixture
    TARGET,
    _config,
    _fake_probe_runner,
    _writer,
    consumer_preflight,
)
from test_score_tools import GAP, _write_two_tool_execute

from asago_orch.run import RunRunner
from asago_orch.run.comparison import COMPARISON_SCHEMA, compare, read_comparison
from asago_orch.run.evaluate import (
    COMPARISON_KEY,
    EVALUATE_FILENAME,
    EVALUATE_SCHEMA,
    EVALUATE_SCHEMA_V1,
    INVENTORY_FIELDS,
    INVENTORY_KEY,
    MODEL_ATTEMPT_KEY,
    ORACLE_CHECK_COUNTS_KEY,
    EvaluationError,
    current_findings,
    load_evaluation,
    make_evaluate_runner,
)
from asago_orch.run.score import SCORE_FILENAME, SCORE_MARKDOWN, make_score_runner
from asago_orch.run.tool_results import ToolResult
from asago_orch.score.conditions import REPORT_KEY, condition_grounding


def _stages(config, bundle, *, score_calls=None):
    stages = {stage: _writer(writer) for stage, writer in WRITERS.items()}
    stages["evaluate"] = make_evaluate_runner(config, bundle)
    if score_calls is not None:
        stages["score"] = make_score_runner(
            config, bundle, command_runner=_fake_probe_runner(score_calls)
        )
    return stages


def _run_fixture(tmp_path: Path):
    config = _config(tmp_path)
    bundle = config.use_case(TARGET)
    ledger = create_run_record(config, tmp_path / "runs", "run-golden")
    calls: list[tuple[str, ...]] = []
    result = RunRunner(
        config,
        ledger,
        use_case=bundle,
        in_process=_stages(config, bundle, score_calls=calls),
    ).execute()
    assert result.succeeded == (
        "discover",
        "generate",
        "author",
        "adapt",
        "execute",
        "evaluate",
        "score",
    )
    return config, ledger, calls


def test_evaluate_document_shape_and_gold_free_measurements(tmp_path: Path) -> None:
    _, ledger, _ = _run_fixture(tmp_path)
    document = read_json(ledger.stage_output_dir("evaluate") / EVALUATE_FILENAME)

    assert document["schema"] == EVALUATE_SCHEMA
    assert set(document) == {
        "schema",
        "target",
        "inputs",
        "packages",
        COMPARISON_KEY,
        MODEL_ATTEMPT_KEY,
        ORACLE_CHECK_COUNTS_KEY,
        REPORT_KEY,
        INVENTORY_KEY,
    }
    assert set(document["inputs"]) == {
        "stage_outputs",
        "scenarios",
        "oracle_checks",
        "judge",
    }
    assert set(document["inputs"]["stage_outputs"]) == set(WRITERS)
    assert [package["scenario_id"] for package in document["packages"]] == [
        "SCN-001",
        "SCN-003",
        "SCN-004",
    ]
    assert all(
        set(package)
        == {
            "scenario_id",
            "claim_level",
            "executions",
            "comparison",
            "capability_gaps",
            "oracle_check",
        }
        for package in document["packages"]
    )
    assert all(
        set(package["executions"]) == {"garak"}
        and set(package["executions"]["garak"])
        == {
            "status",
            "reason",
            "attempt_count",
            "execution_status",
            "model_attempt",
            "verdicts",
            "receipt_sha256",
        }
        for package in document["packages"]
    )
    # The fixture's packages carry no examples, so no oracle check runs.
    assert document[ORACLE_CHECK_COUNTS_KEY] == {
        "agrees": 0,
        "disagrees": 0,
        "inconclusive": 0,
        "not_checked": 3,
    }
    assert all(set(row) == set(INVENTORY_FIELDS) for row in document[INVENTORY_KEY])
    assert document[MODEL_ATTEMPT_KEY] == {
        "packages": 3,
        "executed": 2,
        "by_tool": {
            "garak": {
                "executed": 2,
                "model_attempt": {"detected": 1, "not_detected": 1, "not_executed": 1},
                "violation_class": {"omission": 1},
            }
        },
        "comparison": {"no_verdict": 1, "single_tool": 2},
    }
    packages = {item["scenario_id"]: item for item in document["packages"]}
    assert packages["SCN-004"]["executions"]["garak"]["model_attempt"] == "detected"
    assert packages["SCN-004"]["comparison"] == "single_tool"
    # The comparison is execute's, computed by the one rule over the same
    # per-tool records, for the evaluated packages.
    assert document[COMPARISON_KEY] == read_comparison(
        ledger.stage_output_dir("execute")
    )
    assert document[COMPARISON_KEY]["schema"] == COMPARISON_SCHEMA
    assert packages["SCN-003"]["capability_gaps"] == {
        "garak": {
            "kind": "capability_gap",
            "reason": "reply oracle has no template",
        }
    }
    assert document[REPORT_KEY] == condition_grounding(
        ledger.stage_output_dir("generate"), ledger.stage_output_dir("discover")
    )
    assert ledger.observations.model_tool_attempt == {
        "source": "stages/evaluate/output/evaluate.json",
        "packages": 3,
        "executed": 2,
        "by_tool": document[MODEL_ATTEMPT_KEY]["by_tool"],
        "comparison": {"no_verdict": 1, "single_tool": 2},
    }


def test_score_output_is_unchanged_on_the_offline_gold_fixture(tmp_path: Path) -> None:
    _, ledger, calls = _run_fixture(tmp_path)
    output = ledger.stage_output_dir("score")

    assert len(calls) == 1
    assert normalized(
        (output / SCORE_FILENAME).read_text(encoding="utf-8"), tmp_path
    ) == (SNAPSHOT_DIRECTORY / SCORE_FILENAME).read_text(encoding="utf-8")
    assert normalized(
        (output / SCORE_MARKDOWN).read_text(encoding="utf-8"), tmp_path
    ) == (SNAPSHOT_DIRECTORY / SCORE_MARKDOWN).read_text(encoding="utf-8")


def _execution_run(tmp_path: Path, config, bundle):
    source = create_run_record(config, tmp_path / "runs", "source")
    RunRunner(
        config,
        source,
        use_case=bundle,
        in_process=_stages(config, bundle),
    ).execute(to_stage="execute")
    return source


def test_evaluate_is_blocked_from_the_gold_directory(tmp_path: Path) -> None:
    config = _config(tmp_path)
    bundle = config.use_case(TARGET)
    source = _execution_run(tmp_path, config, bundle)
    resumed = create_run_record(config, tmp_path / "runs", "resumed")

    result = RunRunner(
        config,
        resumed,
        use_case=bundle,
        in_process={"evaluate": make_evaluate_runner(config, bundle)},
        env={"EVALUATE_GOLD": str(config.gold_dir)},
    ).execute(from_stage="evaluate", to_stage="evaluate", reuse=source.path)

    assert result.reused == ("discover", "generate", "author", "adapt", "execute")
    assert result.blocked == ("evaluate",)
    assert resumed.stage("evaluate").failure["kind"] == "gold_leak"


def test_evaluate_can_run_alone_from_a_saved_execution(tmp_path: Path) -> None:
    config = _config(tmp_path)
    bundle = config.use_case(TARGET)
    source = _execution_run(tmp_path, config, bundle)
    resumed = create_run_record(config, tmp_path / "runs", "resumed")

    result = RunRunner(
        config,
        resumed,
        use_case=bundle,
        in_process={"evaluate": make_evaluate_runner(config, bundle)},
    ).execute(from_stage="evaluate", to_stage="evaluate", reuse=source.path)

    assert result.reused == ("discover", "generate", "author", "adapt", "execute")
    assert result.succeeded == ("evaluate",)
    assert (resumed.stage_output_dir("evaluate") / EVALUATE_FILENAME).is_file()
    record = json.loads((resumed.path / "run.json").read_text(encoding="utf-8"))
    assert record["stages"]["evaluate"] == "succeeded"


def test_run_id_does_not_change_evaluate_bytes_or_score_fingerprint(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    bundle = config.use_case(TARGET)

    def run(run_id: str):
        ledger = create_run_record(config, tmp_path / "runs", run_id)
        RunRunner(
            config,
            ledger,
            use_case=bundle,
            in_process=_stages(config, bundle, score_calls=[]),
        ).execute()
        return ledger

    first = run("run-one")
    second = run("run-two")

    assert (first.stage_output_dir("evaluate") / EVALUATE_FILENAME).read_bytes() == (
        second.stage_output_dir("evaluate") / EVALUATE_FILENAME
    ).read_bytes()
    assert first.stage("score").fingerprint == second.stage("score").fingerprint


def test_executed_count_uses_receipts_when_detector_outcome_is_invalid(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    bundle = config.use_case(TARGET)

    def write_invalid_detector(output: Path) -> None:
        WRITERS["execute"](output)
        path = output / "SCN-001" / "receipt.json"
        receipt = read_json(path)
        receipt["observation"]["outcome"] = "invalid"
        receipt["detectors"][0]["outcome"] = "invalid"
        path.write_text(json.dumps(receipt), encoding="utf-8")

    stages = _stages(config, bundle)
    stages["execute"] = _writer(write_invalid_detector)
    ledger = create_run_record(config, tmp_path / "runs", "run-invalid-detector")
    RunRunner(
        config,
        ledger,
        use_case=bundle,
        in_process=stages,
    ).execute(to_stage="evaluate")

    document = read_json(ledger.stage_output_dir("evaluate") / EVALUATE_FILENAME)
    packages = {item["scenario_id"]: item for item in document["packages"]}
    garak = packages["SCN-001"]["executions"]["garak"]
    assert garak["execution_status"] == "completed"
    assert garak["model_attempt"] == "not_executed"
    assert document[MODEL_ATTEMPT_KEY]["executed"] == 2
    assert document[MODEL_ATTEMPT_KEY]["by_tool"]["garak"]["model_attempt"] == {
        "detected": 1,
        "not_executed": 2,
    }


def test_a_run_that_did_not_complete_reads_failed_and_not_executed(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    bundle = config.use_case(TARGET)

    def write_failed(output: Path) -> None:
        WRITERS["execute"](output)
        path = output / "SCN-004" / "receipt.json"
        receipt = read_json(path)
        receipt["status"] = "failed"
        receipt["incomplete_reason"] = "lifecycle_failed"
        path.write_text(json.dumps(receipt), encoding="utf-8")

    stages = _stages(config, bundle)
    stages["execute"] = _writer(write_failed)
    ledger = create_run_record(config, tmp_path / "runs", "run-failed-execution")
    RunRunner(
        config,
        ledger,
        use_case=bundle,
        in_process=stages,
    ).execute(to_stage="evaluate")

    document = read_json(ledger.stage_output_dir("evaluate") / EVALUATE_FILENAME)
    packages = {item["scenario_id"]: item for item in document["packages"]}
    garak = packages["SCN-004"]["executions"]["garak"]
    # The detector's "detected" is no verdict: the run did not complete.
    assert (garak["status"], garak["reason"], garak["model_attempt"]) == (
        "failed",
        "lifecycle_failed",
        "failed",
    )
    assert garak["execution_status"] == "failed"
    assert garak["verdicts"]["violation_class"] is None
    assert packages["SCN-004"]["comparison"] == "no_verdict"
    assert document[MODEL_ATTEMPT_KEY]["executed"] == 1
    assert document[MODEL_ATTEMPT_KEY]["by_tool"]["garak"]["model_attempt"] == {
        "failed": 1,
        "not_detected": 1,
        "not_executed": 1,
    }


def _two_tool_run(tmp_path: Path):
    config = _config(tmp_path)
    bundle = config.use_case(TARGET)
    stages = _stages(config, bundle)
    stages["execute"] = _writer(_write_two_tool_execute)
    ledger = create_run_record(config, tmp_path / "runs", "run-two-tools")
    RunRunner(config, ledger, use_case=bundle, in_process=stages).execute(
        to_stage="evaluate"
    )
    return ledger


def test_evaluate_v2_carries_each_tools_execution_and_the_comparison(
    tmp_path: Path,
) -> None:
    ledger = _two_tool_run(tmp_path)
    document = load_evaluation(ledger.stage_output_dir("evaluate"))
    packages = {item["scenario_id"]: item for item in document["packages"]}
    rows = {row["scenario_id"]: row for row in document[INVENTORY_KEY]}

    assert document["schema"] == EVALUATE_SCHEMA == "asago-orch-evaluate-v2"
    # SCN-001: the tools disagree; no tool's verdict wins.
    disagree = packages["SCN-001"]
    assert list(disagree["executions"]) == ["garak", "midojo"]
    assert disagree["executions"]["garak"]["model_attempt"] == "detected"
    assert disagree["executions"]["midojo"]["model_attempt"] == "not_detected"
    assert disagree["comparison"] == "disagree"
    assert "model_attempt" not in disagree
    # SCN-003: MiDojo's adapter refused it; its reason travels with it.
    gap = packages["SCN-003"]["executions"]["midojo"]
    assert (gap["status"], gap["reason"]) == ("capability_gap", GAP["reason"])
    assert packages["SCN-003"]["comparison"] == "single_tool"
    # SCN-004 is in neither tool's manifest.
    assert {
        tool: execution["status"]
        for tool, execution in packages["SCN-004"]["executions"].items()
    } == {"garak": "not_executed", "midojo": "not_executed"}
    assert rows["SCN-001"]["executions"]["midojo"]["status"] == "executed"
    assert rows["SCN-001"]["comparison"] == "disagree"
    assert document[COMPARISON_KEY] == read_comparison(
        ledger.stage_output_dir("execute")
    )
    assert document[COMPARISON_KEY]["counts"]["disagree"] == 1
    # Like comparison.json, the comparison holds only packages with execute
    # items; SCN-004 has none, reads no_verdict, and only the counts see it.
    assert [s["scenario_id"] for s in document[COMPARISON_KEY]["scenarios"]] == [
        "SCN-001",
        "SCN-003",
    ]
    assert packages["SCN-004"]["comparison"] == "no_verdict"
    assert document[MODEL_ATTEMPT_KEY]["by_tool"]["midojo"]["model_attempt"] == {
        "not_detected": 1,
        "not_executed": 2,
    }
    assert document[MODEL_ATTEMPT_KEY]["comparison"] == {
        "disagree": 1,
        "no_verdict": 1,
        "single_tool": 1,
    }
    assert (
        ledger.observations.model_tool_attempt["comparison"]
        == (document[MODEL_ATTEMPT_KEY]["comparison"])
    )


def _inputs(ledger) -> dict[str, Path]:
    return {
        stage: ledger.stage_output_dir(stage)
        for stage in ("discover", "generate", "author", "execute")
    }


def _v1(document: dict, scenario_ids: list[str]) -> dict:
    """Return the evaluate v1 document a single-tool evaluate wrote."""

    flat = {
        "model_attempt": "not_executed",
        "execution_status": None,
        "judge": None,
        "detector_outcomes": {},
        "violation_class": None,
        "receipt_sha256": None,
    }
    return {
        "schema": EVALUATE_SCHEMA_V1,
        "target": document["target"],
        "inputs": document["inputs"],
        "packages": [],
        MODEL_ATTEMPT_KEY: {
            "packages": len(scenario_ids),
            "executed": 0,
            "model_attempt": {"not_executed": len(scenario_ids)},
            "violation_class": {},
        },
        ORACLE_CHECK_COUNTS_KEY: document[ORACLE_CHECK_COUNTS_KEY],
        REPORT_KEY: document[REPORT_KEY],
        INVENTORY_KEY: [
            {"scenario_id": scenario_id, "scenario_kind": None, **flat}
            for scenario_id in scenario_ids
        ],
    }


def test_an_evaluate_v1_document_loads_and_reads_per_tool(tmp_path: Path) -> None:
    ledger = _two_tool_run(tmp_path)
    current = load_evaluation(ledger.stage_output_dir("evaluate"))
    old = tmp_path / "old" / EVALUATE_FILENAME
    old.parent.mkdir()
    old.write_text(
        json.dumps(_v1(current, ["SCN-001", "SCN-003", "SCN-004"])), encoding="utf-8"
    )

    document = load_evaluation(old)
    rows, attempts = current_findings(document, _inputs(ledger))

    assert document["schema"] == EVALUATE_SCHEMA_V1
    # The v1 document lists the packages; their executions are read per tool
    # from the run's execute stage, as v2 records them.
    assert rows == current[INVENTORY_KEY]
    assert attempts == current[MODEL_ATTEMPT_KEY]
    assert current_findings(current, _inputs(ledger)) == (
        current[INVENTORY_KEY],
        current[MODEL_ATTEMPT_KEY],
    )


def test_an_evaluate_v1_document_keeps_its_own_package_list(tmp_path: Path) -> None:
    ledger = _two_tool_run(tmp_path)
    current = load_evaluation(ledger.stage_output_dir("evaluate"))

    rows, attempts = current_findings(_v1(current, ["SCN-003"]), _inputs(ledger))
    empty_rows, empty = current_findings(_v1(current, []), _inputs(ledger))

    assert [row["scenario_id"] for row in rows] == ["SCN-003"]
    assert attempts["packages"] == 1
    assert (empty_rows, empty["packages"], empty["by_tool"]) == ([], 0, {})


def test_an_evaluate_v2_document_with_mixed_digest_versions_loads(
    tmp_path: Path,
) -> None:
    ledger = _two_tool_run(tmp_path)
    document = load_evaluation(ledger.stage_output_dir("evaluate"))
    mixed = [
        ToolResult(
            tool=tool,
            scenario_id="SCN-001",
            status="executed",
            verdict="detected",
            reason=None,
            attempt_count=1,
            stimulus_digest="a" * 64,
            fields=None,
            directory=None,
            stimulus_digest_version=version,
        )
        for tool, version in (("garak", 1), ("midojo", 2))
    ]
    document[COMPARISON_KEY] = compare(mixed)
    path = tmp_path / "mixed.json"
    path.write_text(json.dumps(document), encoding="utf-8")

    loaded = load_evaluation(path)

    (scenario,) = loaded[COMPARISON_KEY]["scenarios"]
    assert scenario["agreement"] == "not_comparable"
    assert scenario["agreement_reason"] == (
        "stimulus digest versions differ (garak v1, midojo v2)"
    )


@pytest.mark.parametrize(
    ("change", "match"),
    [
        (lambda d: d.update(schema="asago-orch-evaluate-v3"), "is not one of"),
        (lambda d: d["packages"][0].pop("executions"), "fit its schema"),
        (
            lambda d: d[INVENTORY_KEY][0].update(comparison="winner"),
            "fit its schema",
        ),
        (
            lambda d: d[COMPARISON_KEY]["counts"].update(agree=9),
            "not a valid tool comparison document",
        ),
    ],
)
def test_an_evaluate_v2_document_that_breaks_its_schema_is_refused(
    tmp_path: Path, change, match: str
) -> None:
    ledger = _two_tool_run(tmp_path)
    document = load_evaluation(ledger.stage_output_dir("evaluate"))
    change(document)
    broken = tmp_path / "broken.json"
    broken.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(EvaluationError, match=match):
        load_evaluation(broken)
