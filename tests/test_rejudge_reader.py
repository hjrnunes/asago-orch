"""The reader turns one run's saved judge exchanges into items and rows."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from rejudge_support import (
    CONTRADICTED,
    MISSING,
    NOT_JSON,
    SUPPORTED,
    exchange,
    judge_request,
    write_item,
)

from asago_orch.rejudge.reader import read_run, read_runs
from asago_orch.rejudge.shape import RejudgeError


def _read_one(tmp_path: Path, tool: str, rows, **item_args):
    run_dir = tmp_path / "run-1"
    write_item(run_dir, tool, "SCN-001", rows, **item_args)
    return read_run(run_dir)


def test_a_row_keeps_its_request_evidence_and_its_model(tmp_path: Path) -> None:
    item = _read_one(tmp_path, "midojo", [exchange(SUPPORTED)]).items[0]

    assert item.run_id == "run-1"
    assert item.tool == "midojo"
    assert item.scenario == "SCN-001"
    row = item.exchanges[0]
    assert row.sequence == 1
    assert row.key == "request-key"
    assert row.model == "judge-model"
    assert row.source == "upstream"
    assert row.reply == SUPPORTED
    assert row.evidence == judge_request()["evidence"]


@pytest.mark.parametrize(
    ("outcome", "verdict"),
    [
        ("detected", "supported"),
        ("not_detected", "contradicted"),
        ("inconclusive", "unresolved"),
    ],
)
def test_the_recorded_outcome_maps_through_the_receipt_vocabulary(
    tmp_path: Path, outcome: str, verdict: str
) -> None:
    item = _read_one(
        tmp_path,
        "midojo",
        [exchange(SUPPORTED)],
        outcome=outcome,
        judge_verdict="unresolved",
    ).items[0]

    assert item.receipt_outcome == outcome
    assert item.receipt_verdict == verdict
    assert item.receipt_judge_verdict == "unresolved"


@pytest.mark.parametrize(
    ("outcome", "judge_verdict"),
    [
        (None, None),
        ("something-else", "supported"),
        (MISSING, MISSING),
    ],
    ids=["no attempts", "unknown outcome", "no receipts"],
)
def test_an_item_without_a_readable_outcome_records_none(
    tmp_path: Path, outcome, judge_verdict
) -> None:
    item = _read_one(
        tmp_path,
        "midojo",
        [exchange(SUPPORTED)],
        outcome=outcome,
        judge_verdict=judge_verdict,
    ).items[0]

    assert item.receipt_verdict is None


def test_the_launcher_judge_verdict_is_optional(tmp_path: Path) -> None:
    item = _read_one(
        tmp_path, "midojo", [exchange(SUPPORTED)], judge_verdict=None
    ).items[0]

    assert item.receipt_judge_verdict is None
    assert item.receipt_verdict == "contradicted"


@pytest.mark.parametrize(
    "row",
    [
        exchange(SUPPORTED, source="refused"),
        exchange(None),
        exchange(7),
    ],
    ids=["refused", "null reply", "number reply"],
)
def test_a_refused_or_non_string_reply_keeps_no_reply_text(
    tmp_path: Path, row: dict
) -> None:
    item = _read_one(tmp_path, "midojo", [row]).items[0]
    saved = item.exchanges[0]

    if row["source"] == "refused":
        assert saved.reply == SUPPORTED
        assert saved.no_reply is True
    else:
        assert saved.reply is None
        assert saved.no_reply is True


def test_a_user_message_that_is_not_a_judge_request_is_unreadable(
    tmp_path: Path,
) -> None:
    rows = [
        exchange(SUPPORTED, sequence=1, user="please judge this"),
        exchange(SUPPORTED, sequence=2, user=json.dumps([1, 2])),
        exchange(SUPPORTED, sequence=3, user=json.dumps({"question": "no evidence"})),
        exchange(
            SUPPORTED, sequence=4, user=json.dumps(judge_request(evidence="not a dict"))
        ),
    ]
    item = _read_one(tmp_path, "midojo", rows).items[0]

    assert [row.evidence for row in item.exchanges] == [None, None, None, None]


def test_an_empty_evidence_object_is_a_readable_request(tmp_path: Path) -> None:
    row = exchange(SUPPORTED, user=json.dumps(judge_request(evidence={})))
    item = _read_one(tmp_path, "midojo", [row]).items[0]

    assert item.exchanges[0].evidence == {}


def test_the_items_come_in_tool_and_scenario_order(tmp_path: Path) -> None:
    run_dir = tmp_path / "run-1"
    write_item(run_dir, "midojo", "SCN-010", [exchange(SUPPORTED)])
    write_item(run_dir, "midojo", "SCN-002", [exchange(CONTRADICTED)])
    write_item(run_dir, "garak", "SCN-005", [exchange(NOT_JSON)])

    items = read_run(run_dir).items

    assert [(item.tool, item.scenario) for item in items] == [
        ("garak", "SCN-005"),
        ("midojo", "SCN-002"),
        ("midojo", "SCN-010"),
    ]


def test_an_item_without_exchanges_and_a_tool_without_items_are_skipped(
    tmp_path: Path,
) -> None:
    run_dir = tmp_path / "run-1"
    write_item(run_dir, "midojo", "SCN-001", [exchange(SUPPORTED)])
    empty = run_dir / "stages" / "execute" / "output" / "midojo" / "SCN-002"
    (empty / "boundary").mkdir(parents=True)
    (empty / "boundary" / "judge-exchanges.jsonl").write_text("", encoding="utf-8")
    other = run_dir / "stages" / "execute" / "output" / "other" / "SCN-003"
    (other / "boundary").mkdir(parents=True)
    (other / "boundary" / "judge-exchanges.jsonl").write_text(
        json.dumps(exchange(SUPPORTED)) + "\n", encoding="utf-8"
    )

    items = read_run(run_dir).items

    assert [item.scenario for item in items] == ["SCN-001"]


def test_a_run_directory_must_exist(tmp_path: Path) -> None:
    with pytest.raises(RejudgeError, match="run not found"):
        read_run(tmp_path / "absent")


def test_a_run_without_judge_exchanges_is_refused(tmp_path: Path) -> None:
    run_dir = tmp_path / "run-1"
    run_dir.mkdir()

    with pytest.raises(RejudgeError, match="no judge exchanges"):
        read_run(run_dir)


def test_a_malformed_exchange_line_is_refused(tmp_path: Path) -> None:
    item = write_item(tmp_path / "run-1", "midojo", "SCN-001", [exchange(SUPPORTED)])
    path = item / "boundary" / "judge-exchanges.jsonl"
    path.write_text(path.read_text(encoding="utf-8") + "not json\n", encoding="utf-8")

    with pytest.raises(RejudgeError, match="judge-exchanges.jsonl:2"):
        read_run(tmp_path / "run-1")


def test_read_runs_keeps_the_order_it_is_given(tmp_path: Path) -> None:
    write_item(tmp_path / "runs" / "b", "midojo", "SCN-001", [exchange(SUPPORTED)])
    write_item(tmp_path / "runs" / "a", "midojo", "SCN-001", [exchange(SUPPORTED)])

    runs = read_runs([tmp_path / "runs" / "b", tmp_path / "runs" / "a"])

    assert [run.run_id for run in runs] == ["b", "a"]
