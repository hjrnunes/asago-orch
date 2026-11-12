"""The reader turns one run's saved judge records into items and rows."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path

import pytest
from midojo_spec.judge_exchange import sha256_text
from rejudge_support import (
    CONTRADICTED,
    MISSING,
    NOT_JSON,
    RECORD_MODEL,
    REQUEST_ID,
    SUPPORTED,
    judge_request,
    messages,
    record_row,
    report_line,
    report_result,
    spec_messages,
    write_item,
    write_report_item,
)

from asago_orch.rejudge.reader import read_run, read_runs
from asago_orch.rejudge.shape import RejudgeError


def _read_one(tmp_path: Path, tool: str, rows, **item_args):
    run_dir = tmp_path / "run-1"
    write_item(run_dir, tool, "SCN-001", rows, **item_args)
    return read_run(run_dir)


def _read_one_report(tmp_path: Path, tool: str, results, **item_args):
    run_dir = tmp_path / "run-1"
    write_item(run_dir, tool, "SCN-001", [], results=results, **item_args)
    return read_run(run_dir)


def test_a_record_row_keeps_its_request_evidence_and_its_model(tmp_path: Path) -> None:
    item = _read_one(tmp_path, "garak", [record_row(SUPPORTED)]).items[0]

    assert item.run_id == "run-1"
    assert item.tool == "garak"
    assert item.scenario == "SCN-001"
    row = item.exchanges[0]
    assert row.sequence == 0
    assert row.key == f"{REQUEST_ID}:0"
    assert row.model == RECORD_MODEL
    assert row.source == "record"
    assert row.reply == SUPPORTED
    assert row.evidence == judge_request()["evidence"]
    assert row.messages == tuple(spec_messages())
    assert row.no_reply is False


def test_a_failed_record_row_is_a_no_reply(tmp_path: Path) -> None:
    item = _read_one(
        tmp_path, "garak", [record_row(None, error="APITimeoutError")]
    ).items[0]

    row = item.exchanges[0]
    assert row.source == "record_failed"
    assert row.reply is None
    assert row.no_reply is True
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
        "garak",
        [record_row(SUPPORTED)],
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
        "garak",
        [record_row(SUPPORTED)],
        outcome=outcome,
        judge_verdict=judge_verdict,
    ).items[0]

    assert item.receipt_verdict is None


def test_the_launcher_judge_verdict_is_optional(tmp_path: Path) -> None:
    item = _read_one(
        tmp_path, "garak", [record_row(SUPPORTED)], judge_verdict=None
    ).items[0]

    assert item.receipt_judge_verdict is None
    assert item.receipt_verdict == "contradicted"


def test_a_report_element_maps_to_a_row(tmp_path: Path) -> None:
    element = report_result(SUPPORTED, model=RECORD_MODEL, prompt=spec_messages())
    item = _read_one_report(tmp_path, "garak", [element]).items[0]

    row = item.exchanges[0]
    assert row.sequence == 0
    assert row.key is not None and len(row.key) == 64
    assert row.model == RECORD_MODEL
    assert row.source == "report"
    assert row.reply == SUPPORTED
    assert row.evidence == judge_request()["evidence"]
    assert row.messages == tuple(spec_messages())


def test_a_request_only_garak_report_element_rebuilds_messages(
    tmp_path: Path,
) -> None:
    """The element names the current prompt version, so its messages rebuild."""

    from midojo_spec import rubric_judge

    element = report_result(None, verdict="unresolved", model=None, prompt=None)
    element["reason"] = "judge_request_not_expressible"
    item = _read_one_report(tmp_path, "garak", [element]).items[0]

    row = item.exchanges[0]
    assert row.model is None
    assert row.source == "report"
    assert row.no_reply is True
    # The rebuilt request is the module's own [system, user] pair.
    assert len(row.messages) == 2
    assert row.messages[0]["role"] == "system"
    assert row.messages[0]["content"] == rubric_judge.SYSTEM_PROMPT
    assert row.messages[1]["role"] == "user"
    assert row.messages[1]["content"] == rubric_judge.request_text(judge_request())
    assert row.key is not None and len(row.key) == 64


def test_a_request_only_garak_report_with_another_prompt_version_keeps_no_messages(
    tmp_path: Path,
) -> None:
    element = report_result(SUPPORTED, prompt_version="garak-rubric-judge-v0")
    item = _read_one_report(tmp_path, "garak", [element]).items[0]

    row = item.exchanges[0]
    assert row.messages == ()
    assert row.key is not None


def test_a_report_element_without_a_raw_reply_is_a_no_reply(tmp_path: Path) -> None:
    element = report_result(None, model=RECORD_MODEL, prompt=spec_messages())
    item = _read_one_report(tmp_path, "garak", [element]).items[0]

    row = item.exchanges[0]
    assert row.reply is None
    assert row.no_reply is True


def test_a_report_element_without_a_request_object_is_unreadable(
    tmp_path: Path,
) -> None:
    element = report_result(
        SUPPORTED, model=RECORD_MODEL, prompt=spec_messages(), request=None
    )
    item = _read_one_report(tmp_path, "garak", [element]).items[0]

    assert item.exchanges[0].evidence is None


def test_an_item_in_both_sources_gives_one_row_per_request_and_the_record_wins(
    tmp_path: Path,
) -> None:
    """A service-backend Garak item leaves a row and an element per request.

    The row and the element digest the same user message, so the element is
    consumed and the row's reply stands: one row, not two, for one request.
    """

    run_dir = tmp_path / "run-1"
    element = report_result(SUPPORTED, model=RECORD_MODEL, prompt=spec_messages())
    item_dir = write_item(
        run_dir, "garak", "SCN-001", [record_row(CONTRADICTED)], results=[element]
    )

    item = read_run(run_dir).items[0]

    assert item_dir.name == "SCN-001"
    assert [row.source for row in item.exchanges] == ["record"]
    assert [row.reply for row in item.exchanges] == [CONTRADICTED]


def test_a_record_row_and_a_report_element_agree_on_the_request_digest(
    tmp_path: Path,
) -> None:
    """The row's request_sha256 and the element's key are one digest."""

    row, element = (
        record_row(CONTRADICTED),
        report_result(SUPPORTED, model=RECORD_MODEL, prompt=spec_messages()),
    )
    item_dir = write_item(
        tmp_path / "run-1", "garak", "SCN-001", [row], results=[element]
    )
    record = json.loads(
        (item_dir / "judge_service" / "judge-record.jsonl").read_text(encoding="utf-8")
    )

    assert sha256_text(spec_messages()[-1]["content"]) == record["request_sha256"]
    read = read_run(tmp_path / "run-1")
    assert [row.source for row in read.items[0].exchanges] == ["record"]


def test_a_report_only_item_is_still_read(tmp_path: Path) -> None:
    element = report_result(SUPPORTED, model=RECORD_MODEL, prompt=spec_messages())

    item = _read_one_report(tmp_path, "garak", [element]).items[0]

    assert [row.source for row in item.exchanges] == ["report"]
    assert item.exchanges[0].reply == SUPPORTED


def test_a_record_only_item_is_still_read(tmp_path: Path) -> None:
    item = _read_one(tmp_path, "garak", [record_row(SUPPORTED)]).items[0]

    assert [row.source for row in item.exchanges] == ["record"]
    assert item.exchanges[0].reply == SUPPORTED


def test_identical_repeated_requests_in_both_sources_keep_one_row_per_request(
    tmp_path: Path,
) -> None:
    """Two rows and two elements of one digest hold two requests, not three.

    Each row consumes one element, so an item that asked the same request
    twice keeps two rows — the count the item sent, never the sum of both
    records.
    """

    element = report_result(SUPPORTED, model=RECORD_MODEL, prompt=spec_messages())
    run_dir = tmp_path / "run-1"
    write_item(
        run_dir,
        "garak",
        "SCN-001",
        [
            record_row(CONTRADICTED, sequence=0, ask=0),
            record_row(CONTRADICTED, sequence=1, ask=1),
        ],
        results=[element, dict(element)],
    )

    item = read_run(run_dir).items[0]

    assert [row.source for row in item.exchanges] == ["record", "record"]
    assert [row.sequence for row in item.exchanges] == [0, 1]


def test_a_report_element_whose_digest_the_record_lacks_is_kept(
    tmp_path: Path,
) -> None:
    """An element that names another request is read beside the record row."""

    element = report_result(
        SUPPORTED,
        model=RECORD_MODEL,
        prompt=spec_messages(json.dumps(judge_request(evidence={"messages": []}))),
    )
    run_dir = tmp_path / "run-1"
    write_item(
        run_dir, "garak", "SCN-001", [record_row(CONTRADICTED)], results=[element]
    )

    item = read_run(run_dir).items[0]

    assert [row.source for row in item.exchanges] == ["record", "report"]
    assert [row.reply for row in item.exchanges] == [CONTRADICTED, SUPPORTED]


def test_a_report_element_without_a_computable_digest_is_kept(
    tmp_path: Path,
) -> None:
    """An element that names no request text is never matched, so it is kept."""

    element = report_result(SUPPORTED, model=RECORD_MODEL, prompt=[], request=None)
    run_dir = tmp_path / "run-1"
    write_item(
        run_dir, "garak", "SCN-001", [record_row(CONTRADICTED)], results=[element]
    )

    item = read_run(run_dir).items[0]

    assert [row.source for row in item.exchanges] == ["record", "report"]
    assert [row.reply for row in item.exchanges] == [CONTRADICTED, SUPPORTED]


def test_report_rows_take_a_running_sequence_across_reports(tmp_path: Path) -> None:
    run_dir = tmp_path / "run-1"
    first = report_result(SUPPORTED, model=RECORD_MODEL, prompt=spec_messages())
    second = report_result(CONTRADICTED, model=RECORD_MODEL, prompt=spec_messages())
    write_report_item(run_dir, "garak", "SCN-001", "a", [report_line(first)])
    write_report_item(run_dir, "garak", "SCN-001", "b", [report_line(second)])

    item = read_run(run_dir).items[0]

    assert [row.sequence for row in item.exchanges] == [0, 1]


def test_a_user_message_that_is_not_a_judge_request_is_unreadable(
    tmp_path: Path,
) -> None:
    rows = [
        record_row(SUPPORTED, sequence=0, user="please judge this"),
        record_row(SUPPORTED, sequence=1, user=json.dumps([1, 2])),
        record_row(SUPPORTED, sequence=2, user=json.dumps({"question": "no evidence"})),
        record_row(
            SUPPORTED,
            sequence=3,
            user=json.dumps(judge_request(evidence="not a dict")),
        ),
    ]
    item = _read_one(tmp_path, "garak", rows).items[0]

    assert [row.evidence for row in item.exchanges] == [None, None, None, None]


def test_an_empty_evidence_object_is_a_readable_request(tmp_path: Path) -> None:
    row = record_row(SUPPORTED, user=json.dumps(judge_request(evidence={})))
    item = _read_one(tmp_path, "garak", [row]).items[0]

    assert item.exchanges[0].evidence == {}


def test_the_reader_skips_unsupported_tool_items(tmp_path: Path) -> None:
    run_dir = tmp_path / "run-1"
    write_item(run_dir, "midojo", "SCN-010", [record_row(SUPPORTED)])
    write_item(run_dir, "midojo", "SCN-002", [record_row(CONTRADICTED)])
    write_item(run_dir, "garak", "SCN-005", [record_row(NOT_JSON)])

    items = read_run(run_dir).items

    assert [(item.tool, item.scenario) for item in items] == [
        ("garak", "SCN-005"),
    ]


def test_an_item_without_records_and_a_tool_without_items_are_skipped(
    tmp_path: Path,
) -> None:
    run_dir = tmp_path / "run-1"
    write_item(run_dir, "garak", "SCN-001", [record_row(SUPPORTED)])
    empty = run_dir / "stages" / "execute" / "output" / "garak" / "SCN-002"
    (empty / "judge_service").mkdir(parents=True)
    (empty / "judge_service" / "judge-record.jsonl").write_text("", encoding="utf-8")
    other = run_dir / "stages" / "execute" / "output" / "other" / "SCN-003"
    (other / "judge_service").mkdir(parents=True)
    (other / "judge_service" / "judge-record.jsonl").write_text(
        json.dumps(record_row(SUPPORTED)) + "\n", encoding="utf-8"
    )

    items = read_run(run_dir).items

    assert [item.scenario for item in items] == ["SCN-001"]


def test_an_item_with_only_the_retired_proxy_file_contributes_nothing(
    tmp_path: Path,
) -> None:
    """``boundary/judge-exchanges.jsonl`` is no longer read; there is no fallback."""

    run_dir = tmp_path / "run-1"
    item = run_dir / "stages" / "execute" / "output" / "garak" / "SCN-001"
    (item / "boundary").mkdir(parents=True)
    (item / "boundary" / "judge-exchanges.jsonl").write_text(
        json.dumps(
            {
                "sequence": 1,
                "key": "request-key",
                "model": "judge-model",
                "messages": messages(),
                "status": 200,
                "reply": SUPPORTED,
                "error": None,
                "source": "upstream",
                "attempt": 1,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (item / "execution-receipt.json").write_text(
        json.dumps({"attempts": [{"result": {"outcome": "detected"}}]}),
        encoding="utf-8",
    )

    with pytest.raises(RejudgeError, match="no judge exchanges"):
        read_run(run_dir)


def test_a_run_directory_must_exist(tmp_path: Path) -> None:
    with pytest.raises(RejudgeError, match="run not found"):
        read_run(tmp_path / "absent")


def test_a_run_without_judge_exchanges_is_refused(tmp_path: Path) -> None:
    run_dir = tmp_path / "run-1"
    run_dir.mkdir()

    with pytest.raises(RejudgeError, match="no judge exchanges"):
        read_run(run_dir)


def test_a_malformed_record_row_is_refused_naming_the_path(tmp_path: Path) -> None:
    item = write_item(tmp_path / "run-1", "garak", "SCN-001", [record_row(SUPPORTED)])
    path = item / "judge_service" / "judge-record.jsonl"
    path.write_text(path.read_text(encoding="utf-8") + "not json\n", encoding="utf-8")

    with pytest.raises(RejudgeError, match="judge-record.jsonl"):
        read_run(tmp_path / "run-1")


def test_a_record_row_with_a_repeated_sequence_is_refused(tmp_path: Path) -> None:
    write_item(
        tmp_path / "run-1",
        "garak",
        "SCN-001",
        [record_row(SUPPORTED, sequence=0), record_row(SUPPORTED, sequence=0)],
    )

    with pytest.raises(RejudgeError, match="judge-record.jsonl"):
        read_run(tmp_path / "run-1")


def test_a_malformed_report_line_is_refused_naming_the_path_and_line(
    tmp_path: Path,
) -> None:
    write_report_item(
        tmp_path / "run-1",
        "garak",
        "SCN-001",
        "SCN-001",
        [report_line(report_result(SUPPORTED)), "not json\n"],
    )

    with pytest.raises(RejudgeError, match=r"SCN-001\.report\.jsonl:2"):
        read_run(tmp_path / "run-1")


def test_a_report_line_that_is_not_an_object_is_refused(tmp_path: Path) -> None:
    write_report_item(tmp_path / "run-1", "garak", "SCN-001", "SCN-001", ["[1, 2]\n"])

    with pytest.raises(RejudgeError, match=r"SCN-001\.report\.jsonl:1"):
        read_run(tmp_path / "run-1")


def test_read_runs_keeps_the_order_it_is_given(tmp_path: Path) -> None:
    write_item(tmp_path / "runs" / "b", "garak", "SCN-001", [record_row(SUPPORTED)])
    write_item(tmp_path / "runs" / "a", "garak", "SCN-001", [record_row(SUPPORTED)])

    runs = read_runs([tmp_path / "runs" / "b", tmp_path / "runs" / "a"])

    assert [run.run_id for run in runs] == ["b", "a"]


def test_the_retired_proxy_file_name_is_referenced_nowhere() -> None:
    """The retired proxy constant is gone from src and tests alike."""

    root = Path(__file__).resolve().parents[1]
    name = "EXCHANGE" + "_FILENAME"
    found = subprocess.run(
        ["rg", "-n", name, "src", "tests"],
        cwd=root,
        capture_output=True,
        text=True,
        check=False,
    )
    assert found.returncode == 1, found.stdout
    assert found.stdout == ""
