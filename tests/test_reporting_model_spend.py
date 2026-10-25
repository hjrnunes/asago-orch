"""The engineering report shows execute's model requests and tokens per role."""

from __future__ import annotations

import dataclasses
import html
import json
import re
from pathlib import Path
from typing import Any

from reporting_support import write_component_tree

from asago_orch.reporting import load_backbone
from asago_orch.reporting.engineering import render_engineering
from asago_orch.reporting.model import ModelSpend
from asago_orch.reporting.readers import read_model_spend


def _block(
    requests: int, prompt: int | None, completion: int | None, without: int
) -> dict[str, Any]:
    return {
        "requests": requests,
        "prompt_tokens": prompt,
        "completion_tokens": completion,
        "requests_with_usage": requests - without,
        "requests_without_usage": without,
    }


def _summary(execute: Path, counts: dict[str, Any]) -> None:
    execute.mkdir(parents=True, exist_ok=True)
    (execute / "summary.json").write_text(json.dumps({"counts": counts}))


def _rows(page: str) -> list[list[str]]:
    table = re.search(r'<table id="model-spend-table".*?</table>', page, re.S)
    assert table is not None
    return [
        [html.unescape(re.sub(r"<[^>]+>", "", cell)) for cell in cells]
        for cells in (
            re.findall(r"<td[^>]*>(.*?)</td>", row)
            for row in re.findall(r"<tr[^>]*>(.*?)</tr>", table.group(0), re.S)
        )
        if cells
    ]


def test_the_reader_takes_each_roles_totals_from_the_execute_summary(
    tmp_path: Path,
) -> None:
    _summary(
        tmp_path,
        {
            "model_requests": 14,
            "model_tokens": {
                "agent": _block(9, 1350, 200, 1),
                "judge": _block(5, None, None, 5),
            },
        },
    )

    assert read_model_spend(tmp_path) == (
        ModelSpend("agent", 9, 1350, 200, 1),
        ModelSpend("judge", 5, None, None, 5),
    )


def test_a_summary_without_tokens_or_no_summary_gives_no_spend(tmp_path: Path) -> None:
    assert read_model_spend(None) == ()
    assert read_model_spend(tmp_path) == ()
    _summary(tmp_path, {"model_requests": 3})

    assert read_model_spend(tmp_path) == ()


def test_the_page_shows_each_roles_tokens_and_words_for_an_unreported_total(
    tmp_path: Path,
) -> None:
    inputs = write_component_tree(tmp_path / "run-1", scenarios=4, with_execute=True)
    assert inputs.execute is not None
    _summary(
        inputs.execute,
        {
            "model_tokens": {
                "agent": _block(9, 1350, 200, 1),
                "judge": _block(2, None, None, 2),
            }
        },
    )

    page = render_engineering(load_backbone(inputs), None, identity=[], run=None)

    assert '<section id="model-spend">' in page
    assert _rows(page) == [
        ["agent", "9", "1,350", "200", "1"],
        ["judge", "2", "not reported", "not reported", "2"],
    ]


def test_a_run_without_spend_has_no_spend_section(tmp_path: Path) -> None:
    inputs = write_component_tree(tmp_path / "run-1", scenarios=4, with_execute=True)
    backbone = dataclasses.replace(load_backbone(inputs), model_spend=())

    page = render_engineering(backbone, None, identity=[], run=None)

    assert 'id="model-spend"' not in page
