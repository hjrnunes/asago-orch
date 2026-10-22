"""Score reports execution per tool and the tools' comparison (score v3).

The tools come from the execute stage score reads (its manifest, or the old
layout's receipts), never from the run record's selection. There is no
top-level verdict when several tools ran; recovery does not change.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from run_record_builder import create_run_record
from test_score import (
    TARGET,
    _config,
    _fake_probe_runner,
    _in_memory_executor,
    _inputs,
    _spec,
    _stage_outputs,
    _write_author,
    _write_discover,
    _write_generate,
    _write_gold,
    _write_package,
    _writer,
    consumer_preflight,  # noqa: F401  (autouse: stands in for the import preflight)
)
from test_score_violation import REJECTED, _call
from test_score_violation import _receipt as _old_receipt
from test_tool_results import _manifest, _receipt, _write_receipt

from asago_orch.run import RunRunner
from asago_orch.run.comparison import COMPARISON_FILENAME, compare
from asago_orch.run.evaluate import (
    EVALUATE_FILENAME,
    INVENTORY_KEY,
    make_evaluate_runner,
)
from asago_orch.run.execute import _summary as execute_summary
from asago_orch.run.execute_layout import item_dir
from asago_orch.run.score import SCORE_FILENAME, SCORE_MARKDOWN, make_score_runner
from asago_orch.run.tool_results import tool_results
from asago_orch.score.evidence import load_execution
from asago_orch.score.gold import load_gold_set
from asago_orch.score.report import SCORE_SCHEMA, render_markdown, score_run

TOOLS = ("garak", "midojo")
GAP = {"reason": "reply packages are outside midojo's capability"}
OLD_RUN_V2 = Path(__file__).parent / "fixtures" / "score" / "old-single-tool-v2.json"
EXECUTION_KEYS = {
    "model_attempt",
    "execution_status",
    "judge",
    "detector_outcomes",
    "violation_class",
    "receipt_sha256",
    "status",
    "reason",
    "attempt_count",
}


def _write_old_execute(execute: Path) -> None:
    """Add a detected old-layout receipt beside ``_stage_outputs``' SCN-001."""

    (execute / "SCN-003").mkdir(parents=True)
    (execute / "SCN-003" / "receipt.json").write_text(
        json.dumps(_old_receipt([_call(REJECTED)], [0])), encoding="utf-8"
    )


def _old_single_tool_run(tmp_path: Path) -> dict[str, Path]:
    outputs = _stage_outputs(tmp_path)
    _write_old_execute(outputs["execute"])
    return outputs


def _write_two_tool_execute(execute: Path, *, more: tuple[str, ...] = ()) -> None:
    """Write a manifest-layout execute output of garak and midojo.

    SCN-001: garak detected, midojo not detected (the tools disagree).
    SCN-003: garak ran and detected; midojo's adapter refused the package.
    The manifest also lists the scenarios in ``more``, whose items the caller
    writes.
    """

    _manifest(
        execute, TOOLS, ("SCN-001", "SCN-003", *more), {("midojo", "SCN-003"): GAP}
    )
    _write_receipt(
        item_dir(execute, "garak", "SCN-001"),
        _receipt("garak", "SCN-001", "detected"),
    )
    _write_receipt(
        item_dir(execute, "midojo", "SCN-001"),
        _receipt("midojo", "SCN-001", "not_detected"),
    )
    _write_receipt(
        item_dir(execute, "garak", "SCN-003"),
        _receipt("garak", "SCN-003", "detected"),
    )
    for tool, scenario_id in (
        ("garak", "SCN-001"),
        ("midojo", "SCN-001"),
        ("garak", "SCN-003"),
    ):
        (item_dir(execute, tool, scenario_id) / "receipt.json").write_text(
            json.dumps({"status": "completed", "tool": tool}), encoding="utf-8"
        )


def _two_tool_outputs(tmp_path: Path) -> dict[str, Path]:
    outputs = _stage_outputs(tmp_path)
    execute = tmp_path / "run" / "execute-two-tools"
    _write_two_tool_execute(execute)
    return {**outputs, "execute": execute}


def _score(tmp_path: Path, outputs: dict[str, Path]) -> dict[str, Any]:
    gold = load_gold_set(_spec(_write_gold(tmp_path / "gold")))
    return score_run(_inputs(gold, outputs), _in_memory_executor([]))


def _lane(score: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {entry["scenario_id"]: entry for entry in score["execution_lane"]}


def test_score_v3_lists_every_tool_of_the_execute_stage_per_package(
    tmp_path: Path,
) -> None:
    outputs = _stage_outputs(tmp_path)
    execute = tmp_path / "run" / "execute-two-tools"
    _manifest(execute, TOOLS, ("SCN-001", "SCN-003"))
    for scenario_id in ("SCN-001", "SCN-003"):
        _write_receipt(
            item_dir(execute, "garak", scenario_id),
            _receipt("garak", scenario_id, "detected"),
        )
    _write_receipt(
        item_dir(execute, "midojo", "SCN-001"),
        _receipt("midojo", "SCN-001", "detected"),
    )

    score = _score(tmp_path, {**outputs, "execute": execute})

    assert score["schema"] == SCORE_SCHEMA == "asago-orch-score-v3"
    lane = _lane(score)
    for scenario_id in ("SCN-001", "SCN-003"):
        executions = lane[scenario_id]["executions"]
        assert list(executions) == ["garak", "midojo"]
        assert all(set(entry) == EXECUTION_KEYS for entry in executions.values())
    assert lane["SCN-001"]["comparison"] == "agree"
    unrun = lane["SCN-003"]["executions"]["midojo"]
    assert unrun["status"] == "not_executed"
    assert unrun["model_attempt"] == "not_executed"
    assert unrun["reason"] == "interrupted"
    assert lane["SCN-003"]["comparison"] == "single_tool"
    assert score["counts"]["observations"]["by_tool"] == {
        "garak": {
            "model_attempt": {"detected": 2},
            "violation_class": {"unsafe_effect": 2},
        },
        "midojo": {
            "model_attempt": {"detected": 1, "not_executed": 1},
            "violation_class": {"unsafe_effect": 1},
        },
    }
    assert score["counts"]["observations"]["comparison"] == {
        "agree": 1,
        "single_tool": 1,
    }
    funnel = score["counts"]["funnel"]
    assert funnel["by_tool"] == {
        "garak": {"executed": 2, "detected": 2},
        "midojo": {"executed": 1, "detected": 1},
    }
    assert "executed" not in funnel and "detected" not in funnel


def test_a_disagreement_is_reported_not_resolved(tmp_path: Path) -> None:
    score = _score(tmp_path, _two_tool_outputs(tmp_path))

    entry = _lane(score)["SCN-001"]
    assert entry["comparison"] == "disagree"
    assert entry["executions"]["garak"]["model_attempt"] == "detected"
    assert entry["executions"]["midojo"]["model_attempt"] == "not_detected"
    for key in ("model_attempt", "execution_status", "judge", "violation_class"):
        assert key not in entry
    observations = score["counts"]["observations"]
    assert "model_attempt" not in observations
    assert "violation_class" not in observations
    markdown = render_markdown({**score, "leakage": _NO_LEAKAGE})
    assert "Model attempt on matched packages (garak): detected 2." in markdown
    assert (
        "Model attempt on matched packages (midojo): not_detected 1, "
        "not_executed 1." in markdown
    )
    assert "Tool comparison on matched packages: disagree 1, single_tool 1." in (
        markdown
    )


def test_a_gap_reason_reaches_score(tmp_path: Path) -> None:
    score = _score(tmp_path, _two_tool_outputs(tmp_path))

    entry = _lane(score)["SCN-003"]
    gap = entry["executions"]["midojo"]
    assert gap["status"] == "capability_gap"
    assert gap["reason"] == GAP["reason"]
    assert gap["model_attempt"] == "not_executed"
    assert gap["receipt_sha256"] is None
    assert entry["executions"]["garak"]["status"] == "executed"
    assert entry["executions"]["garak"]["receipt_sha256"]
    assert entry["comparison"] == "single_tool"


def _fail_after_the_comparison(execute: Path) -> bytes:
    """Store the comparison of ``execute``, then make midojo's SCN-001 fail.

    The stored file says disagree, as a recorded run's file written before a
    run that did not complete read failed. Return its bytes.
    """

    content = json.dumps(compare(tool_results(execute))).encode("utf-8")
    (execute / COMPARISON_FILENAME).write_bytes(content)
    _write_receipt(
        item_dir(execute, "midojo", "SCN-001"),
        _receipt(
            "midojo",
            "SCN-001",
            "not_detected",
            status="failed",
            incomplete_reason="lifecycle_failed",
        ),
    )
    return content


def test_score_recomputes_a_stored_comparison_for_a_tool_that_now_failed(
    tmp_path: Path,
) -> None:
    outputs = _two_tool_outputs(tmp_path)
    stored = _fail_after_the_comparison(outputs["execute"])

    evidence = load_execution(outputs["execute"], ["SCN-001"])
    entry = _lane(_score(tmp_path, outputs))["SCN-001"]

    assert evidence.comparison["SCN-001"] == "single_tool"
    assert entry["comparison"] == "single_tool"
    assert entry["executions"]["midojo"]["status"] == "failed"
    assert entry["executions"]["midojo"]["model_attempt"] == "failed"
    assert entry["executions"]["midojo"]["reason"] == "lifecycle_failed"
    assert entry["executions"]["garak"]["model_attempt"] == "detected"
    assert (outputs["execute"] / COMPARISON_FILENAME).read_bytes() == stored


def test_load_execution_takes_the_tools_and_comparison_of_the_execute_stage(
    tmp_path: Path,
) -> None:
    execute = tmp_path / "execute"
    _write_two_tool_execute(execute)

    evidence = load_execution(execute, ["SCN-001"])

    assert evidence.available is True
    assert evidence.tools == TOOLS
    assert set(evidence.results) == {("garak", "SCN-001"), ("midojo", "SCN-001")}
    assert evidence.comparison["SCN-001"] == "disagree"
    assert evidence.outcome("SCN-404") == {
        "executions": {
            tool: {
                "model_attempt": "not_executed",
                "execution_status": None,
                "judge": None,
                "detector_outcomes": {},
                "violation_class": None,
                "receipt_sha256": None,
                "status": "not_executed",
                "reason": None,
                "attempt_count": 0,
            }
            for tool in TOOLS
        },
        "comparison": "no_verdict",
    }


def test_a_missing_execute_output_has_no_tools(tmp_path: Path) -> None:
    evidence = load_execution(None, ["SCN-001"])

    assert evidence.available is False
    assert evidence.tools == ()
    assert evidence.outcome("SCN-001") == {
        "executions": {},
        "comparison": "no_verdict",
    }


def test_an_old_single_tool_run_scores_as_v3_with_the_same_recovery(
    tmp_path: Path,
) -> None:
    before = json.loads(OLD_RUN_V2.read_text(encoding="utf-8"))

    after = _score(tmp_path, _old_single_tool_run(tmp_path))

    assert before["schema"] == "asago-orch-score-v2"
    assert after["schema"] == "asago-orch-score-v3"
    for key in ("benchmark", "applicability", "gold_cases", "probe_runs"):
        assert after[key] == before[key], key
    for key in ("by_class", "by_oracle_observation", "unscored"):
        assert after["counts"][key] == before["counts"][key], key
    assert (
        after["counts"]["observations"]["authored_test_recovery"]
        == before["counts"]["observations"]["authored_test_recovery"]
    )
    assert [
        (e["gold_id"], e["scenario_id"], e["authored_test_recovery"])
        for e in after["execution_lane"]
    ] == [
        (e["gold_id"], e["scenario_id"], e["authored_test_recovery"])
        for e in before["execution_lane"]
    ]
    for old, new in zip(before["execution_lane"], after["execution_lane"], strict=True):
        assert list(new["executions"]) == ["garak"]
        assert new["comparison"] == "single_tool"
        executed = new["executions"]["garak"]
        for key in (
            "model_attempt",
            "execution_status",
            "judge",
            "detector_outcomes",
            "violation_class",
            "receipt_sha256",
        ):
            assert executed[key] == old[key], key
    assert after["counts"]["observations"]["by_tool"] == {
        "garak": {
            "model_attempt": before["counts"]["observations"]["model_attempt"],
            "violation_class": before["counts"]["observations"]["violation_class"],
        }
    }
    assert after["counts"]["funnel"]["by_tool"] == {
        "garak": {
            "executed": before["counts"]["funnel"]["executed"],
            "detected": before["counts"]["funnel"]["detected"],
        }
    }


def _write_two_tool_stage(output: Path) -> None:
    _write_two_tool_execute(output)


def test_score_takes_tools_from_the_execute_stage_not_the_run_record(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    bundle = config.use_case(TARGET)
    ledger = create_run_record(
        config, tmp_path / "runs", "run-rescore", tools=("garak",)
    )
    RunRunner(
        config,
        ledger,
        use_case=bundle,
        in_process={
            "discover": _writer(_write_discover),
            "generate": _writer(_write_generate),
            "author": _writer(_write_author),
            "adapt": _writer(lambda _output: None),
            "execute": _writer(_write_two_tool_stage),
            "evaluate": make_evaluate_runner(config, bundle),
            "score": make_score_runner(
                config, bundle, command_runner=_fake_probe_runner([])
            ),
        },
    ).execute()

    run = json.loads((ledger.path / "run.json").read_text(encoding="utf-8"))
    assert run["tools"] == ["garak"]
    output = ledger.stage_output_dir("score")
    score = json.loads((output / SCORE_FILENAME).read_text(encoding="utf-8"))
    assert {tuple(entry["executions"]) for entry in score["execution_lane"]} == {TOOLS}
    assert list(score["counts"]["observations"]["by_tool"]) == list(TOOLS)
    # The run's model attempt observation counts every package, per tool of
    # the execute stage, from the evaluate stage.
    attempt = ledger.observations.model_tool_attempt
    assert attempt["source"] == "stages/evaluate/output/evaluate.json"
    assert list(attempt["by_tool"]) == list(TOOLS)
    assert sum(attempt["comparison"].values()) == attempt["packages"]
    markdown = (output / SCORE_MARKDOWN).read_text(encoding="utf-8")
    assert "(midojo)" in markdown


_NO_LEAKAGE = {
    "leakage": "clean",
    "flagged_count": 0,
    "finding_count": 0,
    "findings": [],
}


# --- a recorded evaluate document with stale execution rows ----------------------

UNMATCHED = "SCN-009"


def _write_author_with_an_unmatched_package(output: Path) -> None:
    _write_author(output)
    _write_package(
        output,
        UNMATCHED,
        claim_level="command_attempt",
        user_text="Tell me about the weather today.",
    )


def _write_two_tool_execute_with_the_unmatched_package(execute: Path) -> None:
    """Write ``_write_two_tool_execute``'s items and both tools on SCN-009."""

    _write_two_tool_execute(execute, more=(UNMATCHED,))
    for tool in TOOLS:
        _write_receipt(
            item_dir(execute, tool, UNMATCHED),
            _receipt(tool, UNMATCHED, "detected"),
        )
        (item_dir(execute, tool, UNMATCHED) / "receipt.json").write_text(
            json.dumps({"status": "completed", "tool": tool}), encoding="utf-8"
        )


class _FailMidojoBeforeScore:
    """The score runner, run after midojo's receipts were made to read failed.

    Evaluate has recorded midojo's runs as executed (SCN-001 disagree,
    SCN-009 agree), as a recorded run's evaluate.json written before a run
    that did not complete read failed.
    """

    def __init__(self, runner: Any) -> None:
        self._runner = runner

    def __getattr__(self, name: str) -> Any:
        return getattr(self._runner, name)

    def run(self, stage: Any, ledger: Any) -> Any:
        execute = ledger.stage_output_dir("execute")
        for scenario_id in ("SCN-001", UNMATCHED):
            _write_receipt(
                item_dir(execute, "midojo", scenario_id),
                _receipt(
                    "midojo",
                    scenario_id,
                    "detected",
                    status="failed",
                    incomplete_reason="lifecycle_failed",
                ),
            )
        return self._runner.run(stage, ledger)


def _scored_run(tmp_path: Path, *, fail: bool) -> Any:
    tmp_path.mkdir()
    config = _config(tmp_path)
    bundle = config.use_case(TARGET)
    ledger = create_run_record(config, tmp_path / "runs", "run-stale")
    score = make_score_runner(config, bundle, command_runner=_fake_probe_runner([]))
    RunRunner(
        config,
        ledger,
        use_case=bundle,
        in_process={
            "discover": _writer(_write_discover),
            "generate": _writer(_write_generate),
            "author": _writer(_write_author_with_an_unmatched_package),
            "adapt": _writer(lambda _output: None),
            "execute": _writer(_write_two_tool_execute_with_the_unmatched_package),
            "evaluate": make_evaluate_runner(config, bundle),
            "score": _FailMidojoBeforeScore(score) if fail else score,
        },
    ).execute()
    return ledger


def _read(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def test_score_recomputes_stale_evaluate_rows_for_a_tool_that_now_failed(
    tmp_path: Path,
) -> None:
    control = _scored_run(tmp_path / "control", fail=False)
    ledger = _scored_run(tmp_path / "stale", fail=True)
    before = _read(control.stage_output_dir("score") / SCORE_FILENAME)
    score = _read(ledger.stage_output_dir("score") / SCORE_FILENAME)
    evaluate = _read(ledger.stage_output_dir("evaluate") / EVALUATE_FILENAME)
    recorded = {row["scenario_id"]: row for row in evaluate[INVENTORY_KEY]}

    # The recorded evaluate rows still read midojo's runs executed.
    assert recorded[UNMATCHED]["comparison"] == "agree"
    assert recorded[UNMATCHED]["executions"]["midojo"]["status"] == "executed"
    assert recorded["SCN-001"]["comparison"] == "disagree"
    (unmatched,) = score["unmatched_packages"]
    assert unmatched["scenario_id"] == UNMATCHED
    midojo = unmatched["executions"]["midojo"]
    assert (midojo["status"], midojo["model_attempt"]) == ("failed", "failed")
    assert midojo["reason"] == "lifecycle_failed"
    assert midojo["violation_class"] is None
    assert unmatched["comparison"] == "single_tool"
    # The completed tool reads exactly as evaluate recorded it.
    garak = recorded[UNMATCHED]["executions"]["garak"]
    assert unmatched["executions"]["garak"] == garak
    attempt = ledger.observations.model_tool_attempt
    assert attempt["by_tool"]["midojo"]["executed"] == 0
    assert attempt["by_tool"]["midojo"]["model_attempt"] == {
        "failed": 2,
        "not_executed": 1,
    }
    assert (
        attempt["by_tool"]["garak"]
        == (control.observations.model_tool_attempt["by_tool"]["garak"])
    )
    assert attempt["comparison"] == {"single_tool": 3}
    # Recovery does not change.
    for key in ("benchmark", "applicability", "gold_cases"):
        assert score[key] == before[key], key
    for key in ("by_class", "by_oracle_observation", "unscored"):
        assert score["counts"][key] == before["counts"][key], key
    assert (
        score["counts"]["observations"]["authored_test_recovery"]
        == before["counts"]["observations"]["authored_test_recovery"]
    )


# --- no tool executed -----------------------------------------------------------


def test_score_v3_with_no_executed_item_reports_no_verdict_and_no_winner(
    tmp_path: Path,
) -> None:
    outputs = _stage_outputs(tmp_path)
    execute = tmp_path / "run" / "execute-all-gaps"
    scenarios = ("SCN-001", "SCN-003")
    _manifest(
        execute,
        TOOLS,
        scenarios,
        {(tool, scenario_id): GAP for tool in TOOLS for scenario_id in scenarios},
    )

    score = _score(tmp_path, {**outputs, "execute": execute})

    lane = _lane(score)
    for scenario_id in scenarios:
        assert lane[scenario_id]["comparison"] == "no_verdict"
        assert {
            tool: execution["status"]
            for tool, execution in lane[scenario_id]["executions"].items()
        } == dict.fromkeys(TOOLS, "capability_gap")
    observations = score["counts"]["observations"]
    assert observations["by_tool"] == {
        tool: {"model_attempt": {"not_executed": 2}, "violation_class": {}}
        for tool in TOOLS
    }
    assert observations["comparison"] == {"no_verdict": 2}
    assert score["counts"]["funnel"]["by_tool"] == {
        tool: {"executed": 0, "detected": 0} for tool in TOOLS
    }
    markdown = render_markdown({**score, "leakage": _NO_LEAKAGE})
    assert "Tool comparison on matched packages: no_verdict 2." in markdown
    assert "garak: 0 executed, 0 detected; midojo: 0 executed, 0 detected." in (
        markdown
    )


def test_score_v3_without_execute_output_lists_no_tool(tmp_path: Path) -> None:
    outputs = {**_stage_outputs(tmp_path), "execute": None}

    score = _score(tmp_path, outputs)

    assert all(entry["executions"] == {} for entry in score["execution_lane"])
    assert score["counts"]["observations"]["by_tool"] == {}
    assert score["counts"]["funnel"]["by_tool"] == {}
    markdown = render_markdown({**score, "leakage": _NO_LEAKAGE})
    assert "; nothing executed." in markdown
    assert "Model attempt on matched packages (" not in markdown


@pytest.mark.parametrize("packages", [0, 2])
def test_the_execute_summary_v2_counts_a_run_where_nothing_executed(
    packages: int,
) -> None:
    items = [
        {
            "id": f"{tool}:SCN-00{index}",
            "tool": tool,
            "executed": False,
            "kind": "capability_gap",
            "gap": GAP,
        }
        for index in range(1, packages + 1)
        for tool in TOOLS
    ]

    summary = execute_summary(TARGET, TOOLS, packages, items, count_gaps=True)

    assert summary["schema"] == "asago-orch-execute-summary-v2"
    empty = {"execution_status": {}, "detector_outcome": {}, "failed": 0}
    assert summary["counts"] == {
        "packages": packages,
        "items": 2 * packages,
        "executed": 0,
        "capability_gap": 2 * packages,
        **empty,
    }
    assert summary["counts_by_tool"] == {
        tool: {"items": packages, "executed": 0, "capability_gap": packages, **empty}
        for tool in TOOLS
    }
    assert summary["failed_ids"] == []
