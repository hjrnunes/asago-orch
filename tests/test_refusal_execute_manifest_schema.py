"""An execute manifest of another schema is refused by name.

``manifest.json`` names the schema execute wrote it for. A run saved by a
future orch, whose manifest names ``asago-orch-execute-manifest-v9``, is an
input this orch cannot read: every reader of execute output refuses it, and
the refusal names the file and the schema this reader reads. The text is the
validator's, so it names the expected schema id and not the one the file
holds; the file's path is what points at the offending document.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml
from config_keys import CONFIG_KEYS
from reporting_support import write_component_tree
from twin_pairing_support import package, run_tree, twin_use_case_root

from asago_orch.__main__ import main
from asago_orch.reporting.inputs import ReportInputs, load_backbone
from asago_orch.run.execute_layout import (
    MANIFEST_FILENAME,
    MANIFEST_SCHEMA,
    read_manifest,
)

# The schema id a future orch may write into a manifest.
FUTURE_SCHEMA = "asago-orch-execute-manifest-v9"


def _future_manifest(runs: Path) -> Path:
    """Write a run whose execute output holds a manifest naming a future schema."""

    write_component_tree(runs / "run-1", with_execute=True)
    execute = runs / "run-1" / "stages" / "execute" / "output"
    manifest = execute / MANIFEST_FILENAME
    document = json.loads(manifest.read_text(encoding="utf-8"))
    document["schema"] = FUTURE_SCHEMA
    manifest.write_text(json.dumps(document), encoding="utf-8")
    return manifest


def test_read_manifest_names_the_manifest_and_the_schema_it_reads(
    tmp_path: Path,
) -> None:
    execute = tmp_path / "execute"
    execute.mkdir()
    manifest = execute / MANIFEST_FILENAME
    manifest.write_text(
        json.dumps(
            {
                "schema": FUTURE_SCHEMA,
                "tools": ["garak"],
                "scenarios": ["SCN-001"],
                "items": [
                    {
                        "tool": "garak",
                        "scenario_id": "SCN-001",
                        "plan": "run",
                        "reason": None,
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    with pytest.raises(ValueError) as raised:
        read_manifest(execute)

    assert str(raised.value) == (
        f"{manifest} is not a valid {MANIFEST_SCHEMA}: "
        f"/schema fails const: {MANIFEST_SCHEMA!r} was expected"
    )


def test_the_report_reader_names_the_manifest_it_could_not_read(
    tmp_path: Path,
) -> None:
    runs = tmp_path / "runs"
    _future_manifest(runs)

    # The reporting reader treats a manifest of another schema as unreadable
    # and names the file, so it cannot vanish from the report.
    inputs = ReportInputs.from_run(runs / "run-1")
    backbone = load_backbone(inputs)

    assert backbone.unreadable == ("stages/execute/output/manifest.json",)
    assert backbone.executions == {}


def _config(tmp_path: Path) -> Path:
    """Return a config of one subprocess stage, as ``test_cli`` builds one."""

    repositories = {key: tmp_path / key for key in ("producer", "consumer", "target")}
    for repository in repositories.values():
        repository.mkdir()
    document = {
        "version": 1,
        **CONFIG_KEYS,
        "repositories": {
            key: {"package": key, "path": str(path), "interpreter": sys.executable}
            for key, path in repositories.items()
        },
        "stages": [
            {"id": "probe", "owner": "producer", "mode": "subprocess", "argv": ["true"]}
        ],
    }
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


def test_twin_pairing_refuses_a_run_whose_manifest_names_another_schema(
    tmp_path: Path,
) -> None:
    """``report twin-pairing`` turns the reader's refusal into a clean exit."""

    runs = tmp_path / "runs"
    twin_use_case_root(tmp_path)
    _future_manifest(runs)
    run_tree(runs, "twin-1", {"SCN-001": package()}, twin=True)
    # Pairing needs two targets; give each record one, name the use case the
    # safe run pairs with, and keep the safe run's manifest the future one.
    for run_id, target in (("run-1", "klarna"), ("twin-1", "klarna-unsafe")):
        record = runs / run_id / "run.json"
        document = json.loads(record.read_text(encoding="utf-8"))
        document["target"] = {"id": target}
        document["use_case"] = {"id": target}
        record.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(SystemExit) as raised:
        main(
            [
                "report",
                "twin-pairing",
                "--config",
                str(_config(tmp_path)),
                "--runs-dir",
                str(runs),
                "--safe-run",
                "run-1",
                "--twin-run",
                "twin-1",
                "--out",
                str(tmp_path / "out"),
            ]
        )

    manifest = runs / "run-1" / "stages" / "execute" / "output" / MANIFEST_FILENAME
    assert raised.value.code == (
        f"error: run-1: {manifest} is not a valid {MANIFEST_SCHEMA}: "
        f"/schema fails const: {MANIFEST_SCHEMA!r} was expected"
    )
