"""A tool that exits non-zero keeps its reason in both receipts.

The launcher fails a generation whose tool exited non-zero even when the
adapter read a completed run from the tool's output; ``receipt.json`` and the
composed ``execution-receipt.json`` must both say why. A bundle compiled from
another package fails the same way, before the tool runs.
"""

from __future__ import annotations

import json
from pathlib import Path

import fake_garak
import pytest
from fake_adapter import FakeAdapter
from fake_live_run import execute_package
from test_multi_turn import _stimulus, _three_turn_script, live_package

from asago_orch.qualification import run_fresh_package_live
from asago_orch.qualification.tool_entry import ToolIdentity
from asago_orch.run.receipts import classify

# The consumer prepares each package, as it does for a run.
pytestmark = pytest.mark.usefixtures("consumer_packages")

TURNS = ("first", "second", "third")


def test_a_nonzero_exit_with_a_completed_adapter_receipt_fails_with_its_reason(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    adapter = FakeAdapter(
        fake_garak.ScriptedTarget(_three_turn_script()),
        fake_garak.FakeJudge("contradicted"),
        garak_exit=3,
    )
    result, capture, run_dir = execute_package(
        monkeypatch,
        tmp_path,
        live_package(tmp_path / "package", stimulus=_stimulus(TURNS)),
        adapter,
    )
    assert capture.parsed["execution_status"] == "completed"

    status = run_fresh_package_live.finish_package(
        run_dir, result.receipt, capture, status=result.status.value
    )

    receipt = json.loads((run_dir / "receipt.json").read_text())
    composed = json.loads((run_dir / "execution-receipt.json").read_text())
    assert status == "failed"
    # The existing fields keep their meaning; the reason sits beside them.
    assert receipt["status"] == "failed"
    assert receipt["runtime_failure"] == "generation_failed:GarakRunFailed"
    assert "incomplete_reason" not in receipt
    assert receipt["runtime_failure_reason"] == "garak_exit:3"
    assert (composed["execution_status"], composed["incomplete_reason"]) == (
        "failed",
        "garak_exit:3",
    )


def test_a_bundle_of_another_package_fails_the_item_before_garak_runs(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    adapter = FakeAdapter(
        fake_garak.ScriptedTarget(_three_turn_script()),
        fake_garak.FakeJudge("contradicted"),
        bundle_package_digest="f" * 64,
    )
    result, capture, run_dir = execute_package(
        monkeypatch,
        tmp_path,
        live_package(tmp_path / "package", stimulus=_stimulus(TURNS)),
        adapter,
    )

    status = run_fresh_package_live.finish_package(
        run_dir, result.receipt, capture, status=result.status.value
    )

    reason = run_fresh_package_live.BUNDLE_DIGEST_MISMATCH
    receipt = json.loads((run_dir / "receipt.json").read_text())
    composed = json.loads((run_dir / "execution-receipt.json").read_text())
    assert status == "failed"
    assert receipt["runtime_failure"] == "generation_failed:GarakRunFailed"
    assert receipt["runtime_failure_reason"] == reason
    assert (composed["execution_status"], composed["incomplete_reason"]) == (
        "failed",
        reason,
    )
    # Garak never ran, so no model request was made and nothing was parsed.
    assert [argv[1] for argv in adapter.commands] == ["compile", "instantiate"]
    assert capture.parsed is None
    assert capture.generation_capture["bundle_package_digest"] == "f" * 64
    # Execute reads the item as a failed run, with the reason the comparison shows.
    item = classify(run_dir, 1, tool=ToolIdentity("garak"))
    assert (item["execution_status"], item["incomplete_reason"]) == ("failed", reason)
