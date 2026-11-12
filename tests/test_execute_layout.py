"""Tests for the one reader that knows today's execute output layout."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from execute_fixture import write_execute_manifest

from asago_orch.qualification.tool_entry import ToolIdentity
from asago_orch.run.execute_layout import (
    ExecutedItem,
    executed_items,
    item_dir,
    item_receipt,
    read_manifest,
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


def test_a_frozen_receipt_in_the_manifest_reads_as_a_garak_item(tmp_path: Path) -> None:
    write_execute_manifest(tmp_path, ("SCN-001",))
    directory = _frozen_only(item_dir(tmp_path, "garak", "SCN-001"))

    (item,) = executed_items(tmp_path)

    assert item == ExecutedItem("garak", "SCN-001", directory)
    assert item_receipt(item)["tool"]["id"] == "garak"


def test_an_item_takes_its_tool_from_the_manifest(tmp_path: Path) -> None:
    write_execute_manifest(tmp_path, ("SCN-002",), tools=("midojo",))
    directory = _with_execution_receipt(
        item_dir(tmp_path, "midojo", "SCN-002"), "midojo"
    )

    (item,) = executed_items(tmp_path)

    assert item.directory == directory
    assert item.tool == "midojo"
    assert item_receipt(item)["tool"]["id"] == "midojo"


def test_a_manifest_item_with_no_receipt_has_no_receipt(
    tmp_path: Path,
) -> None:
    write_execute_manifest(tmp_path, ("SCN-003",))
    directory = item_dir(tmp_path, "garak", "SCN-003")
    directory.mkdir(parents=True)
    (item,) = executed_items(tmp_path)

    assert item.tool == "garak"
    assert item_receipt(item) is None


def test_executed_items_lists_manifest_scenarios_in_order(tmp_path: Path) -> None:
    write_execute_manifest(tmp_path, ("SCN-001", "SCN-002"), tools=("midojo",))
    _with_execution_receipt(item_dir(tmp_path, "midojo", "SCN-001"), "midojo")
    (tmp_path / "summary.json").write_text("{}", encoding="utf-8")

    items = executed_items(tmp_path)

    assert [(item.scenario_id, item.tool) for item in items] == [
        ("SCN-001", "midojo"),
        ("SCN-002", "midojo"),
    ]


def test_a_missing_execute_output_has_no_items(tmp_path: Path) -> None:
    assert executed_items(tmp_path / "missing") == ()


def test_an_empty_execute_output_has_no_items(tmp_path: Path) -> None:
    assert executed_items(tmp_path) == ()
    assert read_manifest(tmp_path) is None


def test_item_directories_without_a_manifest_are_refused(tmp_path: Path) -> None:
    (tmp_path / "garak/SCN-001").mkdir(parents=True)

    with pytest.raises(
        ValueError,
        match=r"no manifest.json \(asago-orch-execute-manifest-v1\)",
    ) as error:
        executed_items(tmp_path)

    assert str(tmp_path) in str(error.value)
    with pytest.raises(ValueError, match="no manifest.json"):
        read_manifest(tmp_path)


def test_a_manifest_marks_the_new_layout_even_with_no_item_directories(
    tmp_path: Path,
) -> None:
    write_execute_manifest(tmp_path, ("SCN-001", "SCN-002"), tools=("garak", "midojo"))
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


def test_an_item_directory_is_the_tool_then_the_scenario(tmp_path: Path) -> None:
    assert item_dir(tmp_path, "midojo", "SCN-004") == tmp_path / "midojo" / "SCN-004"
