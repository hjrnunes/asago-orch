"""Offline tests for the gold-free evaluate stage."""

from __future__ import annotations

import json
from pathlib import Path

from evaluate_support import SNAPSHOT_DIRECTORY, WRITERS, normalized, read_json
from run_record_builder import create_run_record
from test_score import (  # noqa: F401  # consumer_preflight is an autouse fixture
    TARGET,
    _config,
    _fake_probe_runner,
    _writer,
    consumer_preflight,
)

from asago_orch.run import RunRunner
from asago_orch.run.evaluate import (
    EVALUATE_FILENAME,
    EVALUATE_SCHEMA,
    INVENTORY_FIELDS,
    INVENTORY_KEY,
    MODEL_ATTEMPT_KEY,
    ORACLE_CHECK_COUNTS_KEY,
    make_evaluate_runner,
)
from asago_orch.run.score import SCORE_FILENAME, SCORE_MARKDOWN, make_score_runner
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
        "all_packages": document[MODEL_ATTEMPT_KEY]["by_tool"],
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
