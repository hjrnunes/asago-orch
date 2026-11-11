"""The comparison folds an item's rows into one verdict and explains a difference."""

from __future__ import annotations

from pathlib import Path

import pytest
from rejudge_support import (
    CONTRADICTED,
    MISSING,
    NOT_JSON,
    REQUEST_ID,
    SUPPORTED,
    UNRESOLVED,
    record_row,
    write_item,
)

from asago_orch.rejudge.compare import compare_runs
from asago_orch.rejudge.reader import read_runs
from asago_orch.rejudge.shape import VERDICT_SCHEMA


def _compare_one(
    tmp_path: Path,
    tool: str,
    rows: list[dict],
    *,
    outcome: object = "not_detected",
    judge_verdict: object = "contradicted",
):
    write_item(
        tmp_path / "run-1",
        tool,
        "SCN-001",
        rows,
        outcome=outcome,
        judge_verdict=judge_verdict,
    )
    return compare_runs(read_runs([tmp_path / "run-1"]))


def test_an_item_whose_verdict_matches_its_receipt_is_equal(tmp_path: Path) -> None:
    comparison = _compare_one(
        tmp_path, "midojo", [record_row(CONTRADICTED)], outcome="not_detected"
    )
    item = comparison.items[0]

    assert item.verdict == "contradicted"
    assert item.comparable is True
    assert item.equal is True
    assert item.explanation is None
    assert item.rows[0].original == "contradicted"
    assert item.rows[0].original_reason == "judge_completed"
    assert comparison.counts()["equal"] == 1
    assert comparison.counts()["different"] == 0


def test_a_delivery_guard_override_keeps_the_raw_verdict_and_the_recorded_one(
    tmp_path: Path,
) -> None:
    comparison = _compare_one(
        tmp_path,
        "midojo",
        [record_row(SUPPORTED, sequence=1), record_row(SUPPORTED, sequence=2)],
        outcome="inconclusive",
        judge_verdict="supported",
    )
    item = comparison.items[0]

    assert item.verdict == "supported"
    assert item.comparable is True
    assert item.equal is False
    assert item.explanation == "delivery_guard"
    record = comparison.records()[0]
    assert record["schema"] == VERDICT_SCHEMA
    assert record["original"] == "supported"
    assert record["original_reason"] == "judge_completed"
    assert record["receipt_outcome"] == "inconclusive"
    assert record["receipt_verdict"] == "unresolved"
    assert record["receipt_judge_verdict"] == "supported"
    assert record["item_verdict_reparsed"] == "supported"
    assert record["explanation"] == "delivery_guard"
    assert comparison.counts()["rows_by_explanation"]["delivery_guard"] == 2


def test_a_fenced_garak_reply_parses_and_is_explained_by_the_fence(
    tmp_path: Path,
) -> None:
    fenced = f"```json\n{SUPPORTED}\n```"
    comparison = _compare_one(
        tmp_path,
        "garak",
        [record_row(fenced)],
        outcome="not_detected",
        judge_verdict="contradicted",
    )
    item = comparison.items[0]

    assert item.verdict == "supported"
    assert item.explanation == "reply_fenced"
    assert item.rows[0].fenced is True
    assert item.rows[0].original == "supported"


def test_a_fenced_garak_reply_the_guard_made_inconclusive_stays_delivery_guard(
    tmp_path: Path,
) -> None:
    """Garak has always read one fence, so a fence cannot be its difference.

    The receipt records unresolved because the guard turned a decided reply
    into an inconclusive one, and the re-parse reads the fenced reply as
    supported: the guard is the cause the explanation names, not the fence.
    """

    fenced = f"```json\n{SUPPORTED}\n```"
    comparison = _compare_one(
        tmp_path,
        "garak",
        [record_row(fenced)],
        outcome="inconclusive",
        judge_verdict="supported",
    )
    item = comparison.items[0]

    assert item.verdict == "supported"
    assert item.rows[0].fenced is True
    assert item.rows[0].original == "supported"
    assert item.explanation == "delivery_guard"
    assert comparison.counts()["rows_by_explanation"]["delivery_guard"] == 1
    assert comparison.counts()["rows_by_explanation"]["reply_fenced"] == 0


def test_a_fenced_midojo_reply_of_an_old_run_now_reads_and_is_explained_by_the_fence(
    tmp_path: Path,
) -> None:
    """A run saved before the routes read fences recorded the reply unparsed.

    The receipt records unresolved (the old route read no fence), and the
    re-parsed reply now reads supported, so the fence is the difference: the
    explanation names it, not the delivery guard.
    """

    fenced = f"```json\n{SUPPORTED}\n```"
    comparison = _compare_one(
        tmp_path,
        "midojo",
        [record_row(fenced)],
        outcome="inconclusive",
        judge_verdict="unresolved",
    )
    item = comparison.items[0]

    assert item.verdict == "supported"
    assert item.rows[0].fenced is True
    assert item.rows[0].original == "supported"
    assert item.rows[0].original_reason == "judge_completed"
    assert item.explanation == "reply_fenced"
    assert comparison.counts()["rows_by_explanation"]["delivery_guard"] == 0


def test_an_unfenced_reply_is_not_fenced_and_an_unparseable_one_is_explained(
    tmp_path: Path,
) -> None:
    comparison = _compare_one(
        tmp_path,
        "midojo",
        [record_row(NOT_JSON)],
        outcome="not_detected",
        judge_verdict="contradicted",
    )
    item = comparison.items[0]

    assert item.verdict == "unresolved"
    assert item.rows[0].fenced is False
    assert item.explanation == "unparseable_reply"


def test_an_unfenced_decided_reply_with_another_verdict_is_unexplained(
    tmp_path: Path,
) -> None:
    comparison = _compare_one(
        tmp_path,
        "midojo",
        [record_row(SUPPORTED)],
        outcome="not_detected",
        judge_verdict="supported",
    )
    item = comparison.items[0]

    assert item.verdict == "supported"
    assert item.explanation == "unexplained"
    assert comparison.counts()["unexplained"] == 1
    assert comparison.counts()["rows_by_explanation"]["delivery_guard"] == 0


def test_an_item_folds_its_rows_supported_then_unresolved_then_contradicted(
    tmp_path: Path,
) -> None:
    run_dir = tmp_path / "run-1"
    write_item(
        run_dir,
        "garak",
        "SCN-001",
        [record_row(UNRESOLVED, sequence=1), record_row(SUPPORTED, sequence=2)],
        outcome="detected",
    )
    write_item(
        run_dir,
        "garak",
        "SCN-002",
        [record_row(UNRESOLVED, sequence=1), record_row(CONTRADICTED, sequence=2)],
        outcome="inconclusive",
    )
    write_item(
        run_dir,
        "midojo",
        "SCN-003",
        [record_row(CONTRADICTED, sequence=1), record_row(CONTRADICTED, sequence=2)],
        outcome="not_detected",
    )
    comparison = compare_runs(read_runs([run_dir]))

    assert [item.verdict for item in comparison.items] == [
        "supported",
        "unresolved",
        "contradicted",
    ]
    assert [item.equal for item in comparison.items] == [True, True, True]
    assert comparison.counts()["rows"] == 6
    assert comparison.counts()["items"] == 3


@pytest.mark.parametrize(
    ("outcome", "judge_verdict"),
    [(MISSING, MISSING), (None, None), ("not_decided_anywhere", None)],
    ids=["no receipts", "no attempts", "unknown outcome"],
)
def test_an_item_without_a_readable_receipt_outcome_is_not_comparable(
    tmp_path: Path, outcome: object, judge_verdict: object
) -> None:
    comparison = _compare_one(
        tmp_path,
        "midojo",
        [record_row(SUPPORTED)],
        outcome=outcome,
        judge_verdict=judge_verdict,
    )
    item = comparison.items[0]

    assert item.verdict == "supported"
    assert item.comparable is False
    assert item.equal is False
    assert item.explanation is None
    assert comparison.counts()["not_comparable"] == 1
    assert comparison.counts()["different"] == 0


def test_an_item_whose_rows_cannot_be_reparsed_is_not_comparable(
    tmp_path: Path,
) -> None:
    comparison = _compare_one(
        tmp_path,
        "midojo",
        [
            record_row(None, sequence=1, error="APITimeoutError"),
            record_row(SUPPORTED, sequence=2, user="not a request"),
        ],
        outcome="detected",
    )
    item = comparison.items[0]

    assert item.verdict is None
    assert item.comparable is False
    assert comparison.counts() == {
        "runs": 1,
        "rows": 2,
        "items": 1,
        "comparable": 0,
        "equal": 0,
        "different": 0,
        "rows_by_explanation": {
            "delivery_guard": 0,
            "reply_fenced": 0,
            "unparseable_reply": 0,
        },
        "unexplained": 0,
        "no_reply": 1,
        "unreadable_request": 1,
        "not_comparable": 1,
    }
    records = comparison.records()
    assert [record["original"] for record in records] == [None, None]
    assert [record["explanation"] for record in records] == [None, None]


def test_records_carry_the_row_identity_and_the_item_verdict(tmp_path: Path) -> None:
    comparison = _compare_one(
        tmp_path,
        "garak",
        [record_row(SUPPORTED)],
        outcome="detected",
        judge_verdict="supported",
    )
    record = comparison.records()[0]

    assert record == {
        "schema": VERDICT_SCHEMA,
        "run_id": "run-1",
        "tool": "garak",
        "scenario": "SCN-001",
        "sequence": 0,
        "key": f"{REQUEST_ID}:0",
        "original_model": "judge-model",
        "original": "supported",
        "original_reason": "judge_completed",
        "reply_fenced": False,
        "receipt_outcome": "detected",
        "receipt_verdict": "supported",
        "receipt_judge_verdict": "supported",
        "item_verdict_reparsed": "supported",
        "explanation": None,
    }
