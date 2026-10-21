"""Tests for the one reader that knows today's execute output layout."""

from __future__ import annotations

import json
from pathlib import Path

from asago_orch.qualification.tool_entry import ToolIdentity
from asago_orch.run.execute_layout import (
    ExecutedItem,
    executed_items,
    item_at,
    item_dir,
    item_receipt,
    make_manifest,
    read_manifest,
    scenario_item,
    write_manifest,
)
from asago_orch.run.execution_receipt import project


def _frozen_only(directory: Path) -> Path:
    directory.mkdir(parents=True)
    (directory / "receipt.json").write_text(
        json.dumps({"status": "completed", "service_revisions": {"garak": "g" * 40}}),
        encoding="utf-8",
    )
    return directory


def _with_execution_receipt(directory: Path, tool: str) -> Path:
    directory.mkdir(parents=True)
    document = project({"status": "completed"}, directory, tool=ToolIdentity(tool))
    (directory / "execution-receipt.json").write_text(
        json.dumps(document), encoding="utf-8"
    )
    return directory


def test_a_receipt_only_directory_reads_as_a_garak_item(tmp_path: Path) -> None:
    directory = _frozen_only(tmp_path / "SCN-001")

    item = item_at(directory)

    assert item == ExecutedItem("garak", "SCN-001", directory)
    assert item_receipt(item)["tool"]["id"] == "garak"


def test_an_item_takes_its_tool_from_its_execution_receipt(tmp_path: Path) -> None:
    directory = _with_execution_receipt(tmp_path / "SCN-002", "midojo")

    item = item_at(directory)

    assert item.tool == "midojo"
    assert item_receipt(item)["tool"]["id"] == "midojo"


def test_a_directory_with_no_receipt_is_a_garak_item_without_a_receipt(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "SCN-003"
    directory.mkdir()

    assert item_at(directory).tool == "garak"
    assert item_receipt(item_at(directory)) is None


def test_executed_items_lists_each_scenario_directory(tmp_path: Path) -> None:
    _frozen_only(tmp_path / "SCN-002")
    _with_execution_receipt(tmp_path / "SCN-001", "midojo")
    (tmp_path / "summary.json").write_text("{}", encoding="utf-8")

    items = executed_items(tmp_path)

    assert [(item.scenario_id, item.tool) for item in items] == [
        ("SCN-001", "midojo"),
        ("SCN-002", "garak"),
    ]


def test_a_missing_execute_output_has_no_items(tmp_path: Path) -> None:
    assert executed_items(tmp_path / "missing") == ()


def test_scenario_item_finds_one_directory_or_none(tmp_path: Path) -> None:
    _frozen_only(tmp_path / "SCN-001")

    assert scenario_item(tmp_path, "SCN-001").directory == tmp_path / "SCN-001"
    assert scenario_item(tmp_path, "SCN-009") is None


def _manifest(execute_output: Path, tools: tuple[str, ...], scenarios: tuple[str, ...]):
    write_manifest(
        execute_output,
        make_manifest(
            tools,
            scenarios,
            {(tool, scenario): "run" for scenario in scenarios for tool in tools},
        ),
    )


def test_a_manifest_marks_the_new_layout_even_with_no_item_directories(
    tmp_path: Path,
) -> None:
    _manifest(tmp_path, ("garak", "midojo"), ("SCN-001", "SCN-002"))
    garak = _with_execution_receipt(item_dir(tmp_path, "garak", "SCN-001"), "garak")

    items = executed_items(tmp_path)

    assert items == (
        ExecutedItem("garak", "SCN-001", garak),
        ExecutedItem("midojo", "SCN-001", None),
        ExecutedItem("garak", "SCN-002", None),
        ExecutedItem("midojo", "SCN-002", None),
    )
    assert item_receipt(items[0])["tool"]["id"] == "garak"
    assert item_receipt(items[1]) is None


def test_no_manifest_is_the_old_layout(tmp_path: Path) -> None:
    _with_execution_receipt(tmp_path / "SCN-001", "midojo")
    (tmp_path / "garak").mkdir()

    assert read_manifest(tmp_path) is None
    assert [(item.tool, item.scenario_id) for item in executed_items(tmp_path)] == [
        ("midojo", "SCN-001"),
        ("garak", "garak"),
    ]


def test_an_item_directory_is_the_tool_then_the_scenario(tmp_path: Path) -> None:
    assert item_dir(tmp_path, "midojo", "SCN-004") == tmp_path / "midojo" / "SCN-004"
