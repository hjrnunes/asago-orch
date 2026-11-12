"""The reports' receipt reader and orch's tool results find the same items.

The reporting package cannot import orch (``test_reporting_boundary``), so its
own reader, ``reporting.readers.read_executions``, learns the execute layout
from ``manifest.json`` as a plain file. These tests keep it in step with
``run.tool_results``, the reader every other part of orch goes through, on a
per-tool output with a capability gap and an interrupted output.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from reporting_support import (
    HISTORY_TEXT,
    RECEIPT_REPLY,
    receipt_document,
    write_component_tree,
    write_tool_execute,
)

from asago_orch.reporting import load_backbone, load_results
from asago_orch.reporting.engineering import render_engineering
from asago_orch.reporting.readers import collect_unreadable, read_executions
from asago_orch.run.execute_layout import read_manifest
from asago_orch.run.report_results import build_report_results, write_report_results
from asago_orch.run.tool_results import EXECUTED, tool_results

TOOLS = ("garak", "midojo")
GAP_REASON = "midojo cannot plant a file carrier"


def test_items_without_a_manifest_are_unreadable_to_reports(tmp_path: Path) -> None:
    output = tmp_path / "execute"
    _json(output / "SCN-001/execution-receipt.json", receipt_document("SCN-001"))

    with collect_unreadable() as unreadable:
        assert read_executions(output) == {}

    assert unreadable == [output / "manifest.json"]


def test_empty_execute_output_is_not_unreadable_to_reports(tmp_path: Path) -> None:
    with collect_unreadable() as unreadable:
        assert read_executions(tmp_path) == {}

    assert unreadable == []


def _json(path: Path, document: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")


def _gap_layout(tmp_path: Path) -> Path:
    return write_tool_execute(
        tmp_path / "execute",
        TOOLS,
        ("SCN-001", "SCN-002"),
        gaps={("midojo", "SCN-002"): GAP_REASON},
    )


def _interrupted_layout(tmp_path: Path) -> Path:
    return write_tool_execute(
        tmp_path / "execute",
        TOOLS,
        ("SCN-001", "SCN-002", "SCN-003"),
        written=[("garak", "SCN-001"), ("midojo", "SCN-001"), ("garak", "SCN-002")],
    )


def _reporting_items(output: Path) -> set[tuple[str | None, str]]:
    return {
        (execution.tool, scenario_id)
        for scenario_id, executions in read_executions(output).items()
        for execution in executions
    }


def _orch_items(output: Path) -> set[tuple[str | None, str]]:
    return {
        (result.tool, result.scenario_id)
        for result in tool_results(output)
        if result.status == EXECUTED
        and result.directory is not None
        and (result.directory / "execution-receipt.json").is_file()
    }


@pytest.mark.parametrize(
    ("layout", "expected"),
    [
        pytest.param(
            _gap_layout,
            {("garak", "SCN-001"), ("midojo", "SCN-001"), ("garak", "SCN-002")},
            id="manifest-with-a-gap",
        ),
        pytest.param(
            _interrupted_layout,
            {("garak", "SCN-001"), ("midojo", "SCN-001"), ("garak", "SCN-002")},
            id="manifest-interrupted",
        ),
    ],
)
def test_the_reporting_reader_and_the_tool_results_find_the_same_items(
    tmp_path: Path, layout, expected: set[tuple[str, str]]
) -> None:
    output = layout(tmp_path)

    assert _reporting_items(output) == _orch_items(output) == expected


def test_the_interrupted_fixture_is_a_manifest_layout(tmp_path: Path) -> None:
    output = _interrupted_layout(tmp_path)

    manifest = read_manifest(output)

    assert manifest is not None
    assert len(manifest["items"]) == 6


def test_read_executions_gives_one_execution_per_tool(tmp_path: Path) -> None:
    executions = read_executions(_gap_layout(tmp_path / "new"))

    assert list(executions) == ["SCN-001", "SCN-002"]
    assert [e.tool for e in executions["SCN-001"]] == ["garak", "midojo"]
    assert [e.tool for e in executions["SCN-002"]] == ["garak"]
    assert {e.scenario_id for e in executions["SCN-001"]} == {"SCN-001"}
    assert executions["SCN-001"][0].turns[0] == ("user", HISTORY_TEXT)
    # Each execution names its receipt's path inside the execute output.
    assert [e.receipt for e in executions["SCN-001"]] == [
        "garak/SCN-001/execution-receipt.json",
        "midojo/SCN-001/execution-receipt.json",
    ]


def test_tool_names_are_not_scenarios_in_the_new_layout(tmp_path: Path) -> None:
    executions = read_executions(_gap_layout(tmp_path))

    assert not set(executions) & set(TOOLS)


def test_an_unreadable_manifest_reads_no_execution(tmp_path: Path) -> None:
    output = _gap_layout(tmp_path)
    (output / "manifest.json").write_text("not json", encoding="utf-8")

    assert read_executions(output) == {}


def test_the_single_tool_reports_render_as_before(tmp_path: Path) -> None:
    inputs = write_component_tree(tmp_path, scenarios=4, with_execute=True)
    results = load_results(
        write_report_results(build_report_results(tmp_path), tmp_path / "r.json")
    )
    run = json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))
    backbone = load_backbone(inputs)

    page = render_engineering(backbone, results, identity=[("Run", "run-1")], run=run)

    start = page.index('<details id="SCN-001"')
    trace = page[start : page.index('<details id="SCN-002"', start)]
    # One execution, shown once with its conversation.
    assert [e.tool for e in backbone.executions["SCN-001"]] == ["garak"]
    assert trace.count(RECEIPT_REPLY) == 1
    assert HISTORY_TEXT in trace
    assert re.search(r"data-layer=\"execute\"", page) is None
