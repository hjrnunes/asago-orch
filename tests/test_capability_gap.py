"""Tests for the capability-gap item kind: neither a success nor a failure."""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace

import pytest
from run_record_builder import create_run_record
from test_execute import _ledger
from test_execute_adapt import _adapt_config, _pipeline

from asago_orch.__main__ import _print_run_result
from asago_orch.config import load_config
from asago_orch.run import RunRecord
from asago_orch.run.record import StageRecord
from asago_orch.run.status import (
    attempt_status,
    is_capability_gap,
    is_reusable_stage,
    item_counts,
    item_succeeded,
    loop_guard_signature,
)

REPO_ROOT = Path(__file__).resolve().parents[1]

OK = {"id": "SCN-1", "exit_code": 0}
GAP = {"id": "SCN-2", "kind": "capability_gap", "exit_code": 3}
EXECUTED = {"id": "SCN-1", "exit_code": 1, "executed": True}
EXECUTE_GAP = {"id": "SCN-2", "kind": "capability_gap", "executed": False}
BAD = {"id": "SCN-3", "exit_code": 1}
ITEM_FAILURES = {"kind": "item_failures"}


def test_a_gap_item_is_recognised_by_its_kind() -> None:
    assert is_capability_gap(GAP) is True
    assert is_capability_gap(OK) is False
    assert is_capability_gap({"kind": "other"}) is False


@pytest.mark.parametrize("item", [GAP, EXECUTE_GAP])
def test_a_gap_item_is_not_a_success(item: dict) -> None:
    assert item_succeeded(item) is False


@pytest.mark.parametrize(
    ("failure", "items", "expected"),
    [
        (None, [OK, GAP], "succeeded"),
        (None, [GAP], "succeeded"),
        (None, [EXECUTE_GAP, EXECUTE_GAP], "succeeded"),
        (ITEM_FAILURES, [OK, GAP, BAD], "partial"),
        (ITEM_FAILURES, [GAP, BAD], "failed"),
        (ITEM_FAILURES, [BAD], "failed"),
    ],
)
def test_gap_items_never_decide_the_stage_status(
    failure: dict | None, items: list[dict], expected: str
) -> None:
    assert attempt_status(failure, None, items, False) == expected


def test_a_gap_only_stage_leaves_no_loop_guard_signature() -> None:
    assert loop_guard_signature("succeeded", None, None, None) is None


def test_a_failed_stage_with_only_a_gap_item_is_not_reusable() -> None:
    document = {"status": "failed", "failure": ITEM_FAILURES, "items": [GAP, BAD]}

    assert is_reusable_stage(document) is False


def test_counts_are_absent_without_a_gap_item() -> None:
    assert item_counts([OK, BAD]) is None


def test_counts_split_executed_gap_and_failed() -> None:
    skipped = {"id": "SCN-4", "status": "skipped", "exit_code": None}

    assert item_counts([OK, EXECUTED, GAP, EXECUTE_GAP, BAD, skipped]) == {
        "executed": 2,
        "capability_gap": 2,
        "failed": 1,
    }


def test_a_stage_record_carries_counts_only_when_an_item_is_a_gap() -> None:
    plain = StageRecord(id="execute", owner="orch", mode="in_process", items=[OK])
    gapped = StageRecord(
        id="execute", owner="orch", mode="in_process", items=[EXECUTE_GAP]
    )

    assert "counts" not in plain.to_document()
    assert gapped.to_document()["counts"] == {
        "executed": 0,
        "capability_gap": 1,
        "failed": 0,
    }


def _run_with_execute_items(tmp_path: Path, items: list[dict]) -> RunRecord:
    config = load_config(REPO_ROOT / "config" / "projects.yaml")
    run = create_run_record(config, tmp_path, "r")
    run.record(
        StageRecord(
            id="execute",
            owner="orch",
            mode="in_process",
            status="succeeded",
            items=items,
        )
    )
    return run


def test_the_run_result_shows_the_executed_and_gap_counts(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = _run_with_execute_items(tmp_path, [EXECUTE_GAP, EXECUTE_GAP])

    _print_run_result(SimpleNamespace(ledger=run))

    assert (
        "  succeeded    execute (0 executed, 2 capability gaps)\n"
        in capsys.readouterr().out
    )


def test_the_run_result_adds_failures_to_the_counts_when_there_are_some(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = _run_with_execute_items(tmp_path, [EXECUTED, EXECUTE_GAP, BAD])

    _print_run_result(SimpleNamespace(ledger=run))

    assert (
        "execute (1 executed, 1 capability gaps, 1 failed)\n" in capsys.readouterr().out
    )


def test_the_run_result_stays_as_it_was_without_a_gap(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = _run_with_execute_items(tmp_path, [OK])

    _print_run_result(SimpleNamespace(ledger=run))

    assert "  succeeded    execute\n" in capsys.readouterr().out


def test_an_invalid_gap_record_fails_the_item(tmp_path: Path) -> None:
    config = _adapt_config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []

    result = _pipeline(
        config, ledger, ("SCN-1", "SCN-2"), calls, {"SCN-2": "gap-invalid"}
    ).execute()

    assert result.partial == ("execute",)
    assert [Path(argv[argv.index("--package") + 1]).name for argv in calls] == ["SCN-1"]
    executed, refused = ledger.stage("execute").items
    assert executed["executed"] is True
    assert refused["id"] == "garak/SCN-2"
    assert refused["tool"] == "garak"
    assert refused["executed"] is False
    assert "kind" not in refused
    assert refused["failure_reason"] == (
        "capability gap record is invalid: / fails required: "
        "'delivery' is a required property"
    )
    assert ledger.stage("execute").failure["failed_ids"] == ["garak/SCN-2"]


def test_a_gap_record_that_passes_the_contract_is_still_a_gap(tmp_path: Path) -> None:
    config = _adapt_config(tmp_path)
    ledger = _ledger(config, tmp_path)

    result = _pipeline(config, ledger, ("SCN-2",), [], {"SCN-2": "gap"}).execute()

    assert result.succeeded == ("author", "adapt", "execute")
    (gap,) = ledger.stage("execute").items
    assert gap["kind"] == "capability_gap"


def _tooled(tool: str, item: dict) -> dict:
    return {**item, "id": f"{tool}/{item['id']}", "tool": tool}


def test_a_single_tool_run_prints_one_count_line(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = _run_with_execute_items(
        tmp_path, [_tooled("garak", EXECUTED), _tooled("garak", EXECUTE_GAP)]
    )

    _print_run_result(SimpleNamespace(ledger=run))

    counted = [
        line for line in capsys.readouterr().out.splitlines() if "executed" in line
    ]
    assert counted == ["  succeeded    execute (1 executed, 1 capability gaps)"]


def test_a_run_of_several_tools_prints_one_count_line_per_tool(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = _run_with_execute_items(
        tmp_path,
        [
            _tooled("garak", EXECUTED),
            _tooled("midojo", EXECUTE_GAP),
            _tooled("garak", BAD),
            _tooled("midojo", EXECUTED),
        ],
    )

    _print_run_result(SimpleNamespace(ledger=run))

    lines = capsys.readouterr().out.splitlines()
    start = lines.index(
        "  succeeded    execute (2 executed, 1 capability gaps, 1 failed)"
    )
    assert lines[start + 1 : start + 3] == [
        "    garak: 1 executed, 0 capability gaps, 1 failed",
        "    midojo: 1 executed, 1 capability gaps",
    ]
    assert lines[start + 3].startswith("  not_attempted")


def test_several_tools_without_a_gap_still_print_a_line_each(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    run = _run_with_execute_items(
        tmp_path, [_tooled("garak", EXECUTED), _tooled("midojo", EXECUTED)]
    )

    _print_run_result(SimpleNamespace(ledger=run))

    out = capsys.readouterr().out
    assert "  succeeded    execute\n" in out
    assert "    garak: 1 executed, 0 capability gaps\n" in out
    assert "    midojo: 1 executed, 0 capability gaps\n" in out
