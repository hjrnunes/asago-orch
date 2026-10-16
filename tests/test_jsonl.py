"""Tests for the JSONL record splitter."""

from __future__ import annotations

import json

import pytest

from asago_orch.jsonl import jsonl_lines

# The characters str.splitlines() splits on that json.dumps(ensure_ascii=False)
# leaves raw inside a string.
SEPARATORS = "\x85\u2028\u2029"


def test_a_record_holding_unicode_line_separators_is_one_line() -> None:
    record = {"text": f"before{SEPARATORS}after"}
    text = json.dumps(record, ensure_ascii=False) + "\n"

    assert len(text.splitlines()) > 1
    assert [json.loads(line) for line in jsonl_lines(text)] == [record]


def test_records_come_back_in_order_without_their_newlines() -> None:
    assert jsonl_lines('{"a": 1}\n{"b": 2}\n') == ['{"a": 1}', '{"b": 2}']


@pytest.mark.parametrize("text", ["", "\n", "\n\n", "  \n\t\n", f"{SEPARATORS}\n"])
def test_blank_lines_are_dropped(text: str) -> None:
    assert jsonl_lines(text) == []


def test_blank_lines_between_records_are_dropped() -> None:
    assert jsonl_lines('{"a": 1}\n\n  \n{"b": 2}') == ['{"a": 1}', '{"b": 2}']


def test_a_last_record_without_a_newline_is_kept() -> None:
    assert jsonl_lines('{"a": 1}') == ['{"a": 1}']
