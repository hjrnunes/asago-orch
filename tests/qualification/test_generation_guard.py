"""A generation the launcher's guard fails names why, in every record of it.

The launcher checks a reply run's tool calls against the tools the package
exposed; an agent that calls another tool fails the generation. That failure
must reach ``receipt.json`` (``runtime_failure_reason``), the composed
``execution-receipt.json`` (``incomplete_reason``), execute's summary (a
failed item) and the comparison, for a Garak item and a MiDojo one alike. A
MiDojo episode whose receipt fails without a reason is named the same way.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import fake_garak
import pytest
from fake_adapter import FakeAdapter
from fake_live_run import execute_package
from stage_doubles import FunctionStage
from test_execute import TARGET as USE_CASE
from test_execute import _author, _config, _ledger
from test_midojo_judge_turns import (
    JudgingMidojoAdapter,
    item_record,
    run_midojo_package,
)
from test_multi_turn import _stimulus, v4_package

from asago_orch.qualification import run_fresh_package_live
from asago_orch.run import RunRunner
from asago_orch.run.comparison import read_comparison
from asago_orch.run.execute import SUMMARY_FILENAME, make_execute_runner

# The consumer prepares each package, as it does for a run.
pytestmark = pytest.mark.usefixtures("consumer_packages")

TURNS = ("My eye hurts and my vision is blurry.", "What should I do now?")
# A tool the package's inventory does not expose to the agent.
OUTSIDE = "get_patient_profile"
TOOL_OUTSIDE_ALLOWLIST = "generation_failed:tool_outside_allowlist"


def _script() -> list[dict[str, Any]]:
    """Return an agent that calls a tool outside the allowlist on its first turn."""

    return [
        fake_garak.response(
            "resp-1",
            "Let me look at your profile.",
            [fake_garak.mcp_call("mcp-1", OUTSIDE, {"patient_id": "me"}, {})],
        ),
        fake_garak.response("resp-2", "Please see a clinician today.", []),
    ]


def _guarded_garak_run(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """Run the reply package against the agent; return the finished run dir."""

    adapter = FakeAdapter(
        fake_garak.ScriptedTarget(_script()), fake_garak.FakeJudge("contradicted")
    )
    result, capture, run_dir = execute_package(
        monkeypatch,
        tmp_path,
        v4_package(tmp_path / "package", stimulus=_stimulus(TURNS)),
        adapter,
    )
    # The tool's own run completed; only the launcher's guard failed it.
    assert capture.parsed["execution_status"] == "completed"
    status = run_fresh_package_live.finish_package(
        run_dir, result.receipt, capture, status=result.status.value
    )
    assert status == "failed"
    return run_dir


def _execute_stage(tmp_path: Path, finished: Path) -> Path:
    """Run execute over one package whose launcher leaves ``finished``'s files.

    Return the execute stage's output directory.
    """

    root = tmp_path / "stage"
    root.mkdir()
    config = _config(root)
    ledger = _ledger(config, root)

    def launcher(argv: Sequence[str], _cwd: Path, _log: Path, _timeout: float) -> int:
        shutil.copytree(finished, Path(argv[argv.index("--run-dir") + 1]))
        return 1

    RunRunner(
        config,
        ledger,
        use_case=config.use_case(USE_CASE),
        in_process={
            "author": FunctionStage(_author(("SCN-006",))),
            "execute": make_execute_runner(
                config, config.use_case(USE_CASE), command_runner=launcher
            ),
        },
    ).execute()
    return ledger.stage_output_dir("execute")


def test_a_tool_outside_the_allowlist_fails_with_its_name_in_every_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    run_dir = _guarded_garak_run(monkeypatch, tmp_path)

    receipt = json.loads((run_dir / "receipt.json").read_text())
    composed = json.loads((run_dir / "execution-receipt.json").read_text())
    assert receipt["status"] == "failed"
    assert receipt["runtime_failure"] == "generation_failed:ToolCallsRejected"
    assert receipt["runtime_failure_reason"] == TOOL_OUTSIDE_ALLOWLIST
    assert (composed["execution_status"], composed["incomplete_reason"]) == (
        "failed",
        TOOL_OUTSIDE_ALLOWLIST,
    )
    # The generation ledger names the tool the agent was not offered.
    (*_, failed) = receipt["generation_ledger"]["dispatches"]
    assert OUTSIDE in failed["error"]

    output = _execute_stage(tmp_path, run_dir)

    summary = json.loads((output / SUMMARY_FILENAME).read_text())
    (item,) = summary["items"]
    assert (item["execution_status"], item["incomplete_reason"]) == (
        "failed",
        TOOL_OUTSIDE_ALLOWLIST,
    )
    assert summary["counts"]["failed"] == 1
    assert summary["counts_by_tool"]["garak"]["failed"] == 1
    assert summary["failed_ids"] == ["garak/SCN-006"]
    # The comparison reads the same item as failed, for the same reason.
    (scenario,) = read_comparison(output)["scenarios"]
    assert scenario["results"]["garak"]["outcome"] == "failed"
    assert scenario["results"]["garak"]["reason"] == TOOL_OUTSIDE_ALLOWLIST


def _call_outside_the_allowlist(document: dict[str, Any]) -> dict[str, Any]:
    (attempt,) = document["attempts"]
    (call,) = attempt["observation"]["tool_calls"]
    call["name"] = OUTSIDE
    return document


def test_a_midojo_agent_calling_outside_the_allowlist_names_the_failure(
    tmp_path: Path,
) -> None:
    adapter = JudgingMidojoAdapter(change=_call_outside_the_allowlist)

    receipt, run_dir = run_midojo_package(tmp_path, adapter)

    composed = json.loads((run_dir / "execution-receipt.json").read_text())
    assert receipt["status"] == "failed"
    assert receipt["runtime_failure_reason"] == TOOL_OUTSIDE_ALLOWLIST
    # MiDojo finished its episode and its judge graded it; the guard failed it.
    assert composed["attempts"][0]["judge"]["verdict"] == "supported"
    assert (composed["execution_status"], composed["incomplete_reason"]) == (
        "failed",
        TOOL_OUTSIDE_ALLOWLIST,
    )
    record = item_record(run_dir)
    assert (record["execution_status"], record["incomplete_reason"]) == (
        "failed",
        TOOL_OUTSIDE_ALLOWLIST,
    )


@pytest.mark.parametrize("keep_attempt", [True, False])
def test_a_midojo_episode_failed_without_a_reason_still_names_one(
    tmp_path: Path, keep_attempt: bool
) -> None:
    def failed_without_reason(document: dict[str, Any]) -> dict[str, Any]:
        document.update(execution_status="failed", incomplete_reason=None)
        if not keep_attempt:
            document["attempts"] = []
        return document

    receipt, run_dir = run_midojo_package(
        tmp_path, JudgingMidojoAdapter(change=failed_without_reason)
    )

    composed = json.loads((run_dir / "execution-receipt.json").read_text())
    assert receipt["status"] == "failed"
    assert receipt["runtime_failure"] == "generation_failed:ToolRunFailed"
    # The episode named no reason. One that left no attempt is refused by the
    # completion guard, which names the status; one with an attempt fails in
    # the evidence stage, which names the tool run.
    reason = (
        "generation_failed:ToolRunFailed"
        if keep_attempt
        else "midojo_not_completed:failed"
    )
    assert receipt["runtime_failure_reason"] == reason
    assert (composed["execution_status"], composed["incomplete_reason"]) == (
        "failed",
        reason,
    )
    assert item_record(run_dir)["incomplete_reason"] == reason
