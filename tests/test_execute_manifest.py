"""Tests for execute's expected-items manifest (``asago-orch-execute-manifest-v1``)."""

from __future__ import annotations

import json
import stat
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from asago_orch.run import execute_layout
from asago_orch.run.execute_layout import (
    MANIFEST_FILENAME,
    MANIFEST_SCHEMA,
    make_manifest,
    read_manifest,
    write_manifest,
)

GAP = {"reason": "midojo cannot plant a file carrier", "package_digest": "d" * 64}


def _schema() -> dict:
    path = Path(execute_layout.__file__).with_name("execute-manifest-v1.schema.json")
    return json.loads(path.read_text(encoding="utf-8"))


def _two_tool_manifest() -> dict:
    return make_manifest(
        ("garak", "midojo"),
        ("SCN-001", "SCN-002"),
        {
            ("garak", "SCN-001"): "run",
            ("midojo", "SCN-001"): GAP,
            ("garak", "SCN-002"): "run",
            ("midojo", "SCN-002"): "no_template",
        },
    )


def test_the_schema_is_a_valid_json_schema() -> None:
    Draft202012Validator.check_schema(_schema())


def test_a_manifest_with_a_gap_validates() -> None:
    document = _two_tool_manifest()

    Draft202012Validator(_schema()).validate(document)
    assert document["schema"] == MANIFEST_SCHEMA
    assert document["tools"] == ["garak", "midojo"]
    assert document["scenarios"] == ["SCN-001", "SCN-002"]
    assert document["items"] == [
        {"tool": "garak", "scenario_id": "SCN-001", "plan": "run", "reason": None},
        {
            "tool": "midojo",
            "scenario_id": "SCN-001",
            "plan": "capability_gap",
            "reason": GAP["reason"],
        },
        {"tool": "garak", "scenario_id": "SCN-002", "plan": "run", "reason": None},
        {
            "tool": "midojo",
            "scenario_id": "SCN-002",
            "plan": "no_template",
            "reason": "adapter wrote no template",
        },
    ]


def test_a_manifest_needs_a_plan_for_every_tool_and_scenario() -> None:
    with pytest.raises(ValueError, match="midojo/SCN-001"):
        make_manifest(("garak", "midojo"), ("SCN-001",), {("garak", "SCN-001"): "run"})


def test_a_written_manifest_reads_back_and_is_private(tmp_path: Path) -> None:
    document = _two_tool_manifest()

    write_manifest(tmp_path, document)

    path = tmp_path / MANIFEST_FILENAME
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert read_manifest(tmp_path) == document


def test_a_manifest_is_written_once(tmp_path: Path) -> None:
    write_manifest(tmp_path, _two_tool_manifest())

    with pytest.raises(FileExistsError):
        write_manifest(tmp_path, _two_tool_manifest())


def test_no_manifest_reads_as_none(tmp_path: Path) -> None:
    assert read_manifest(tmp_path) is None
    assert read_manifest(tmp_path / "missing") is None


@pytest.mark.parametrize(
    "corrupt",
    [
        lambda document: document.update(schema="asago-orch-execute-manifest-v0"),
        lambda document: document["items"][0].update(plan="maybe"),
        lambda document: document["items"][1].update(reason=None),
        lambda document: document["items"][0].update(tool="pyrit"),
        lambda document: document["items"].pop(),
    ],
    ids=["schema", "plan", "gap-without-reason", "unlisted-tool", "missing-item"],
)
def test_an_invalid_manifest_makes_read_manifest_raise(tmp_path: Path, corrupt) -> None:
    document = _two_tool_manifest()
    corrupt(document)
    (tmp_path / MANIFEST_FILENAME).write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(ValueError, match=MANIFEST_FILENAME):
        read_manifest(tmp_path)


def test_an_unreadable_manifest_makes_read_manifest_raise(tmp_path: Path) -> None:
    (tmp_path / MANIFEST_FILENAME).write_text("{not json", encoding="utf-8")

    with pytest.raises(ValueError, match=MANIFEST_FILENAME):
        read_manifest(tmp_path)
