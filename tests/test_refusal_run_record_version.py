"""The CLI names the run document and its unsupported run schema version.

A run document from a future schema is an input this orch cannot read: the
refusal names the file and the version it holds beside the one this reader
reads, so a resumed run says what to do with the saved record instead of
failing on a version-less message.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml
from config_keys import CONFIG_KEYS

from asago_orch.__main__ import main
from asago_orch.run.record import RUN_SCHEMA_VERSION, RunRecordError, read_run

# The versions a future orch may write; each is refused by name.
FUTURE_VERSIONS = [9, "run-v9"]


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


def _future_run(runs: Path, version: int | str) -> Path:
    """Write a run directory whose run.json names ``version``."""

    run = runs / "future"
    run.mkdir(parents=True)
    (run / "run.json").write_text(
        json.dumps({"schema_version": version, "run_id": "future", "stages": {}}),
        encoding="utf-8",
    )
    return run


@pytest.mark.parametrize("version", FUTURE_VERSIONS, ids=["number", "text"])
def test_read_run_names_the_document_and_both_versions(
    tmp_path: Path, version: int | str
) -> None:
    document = tmp_path / "run.json"
    document.write_text(
        json.dumps({"schema_version": version, "run_id": "future"}), encoding="utf-8"
    )

    with pytest.raises(RunRecordError) as raised:
        read_run(document)

    assert str(raised.value) == (
        f"{document}: unsupported run schema version {version!r}; "
        f"this reader reads run schema version {RUN_SCHEMA_VERSION}"
    )


@pytest.mark.parametrize("version", FUTURE_VERSIONS, ids=["number", "text"])
def test_a_reused_run_of_a_future_schema_version_is_refused_by_the_cli(
    tmp_path: Path, version: int | str
) -> None:
    config = _config(tmp_path)
    runs = tmp_path / "runs"
    _future_run(runs, version)

    with pytest.raises(SystemExit) as raised:
        main(
            [
                "run",
                "--config",
                str(config),
                "--runs-dir",
                str(runs),
                "--run-id",
                "resumed",
                "--from",
                "probe",
                "--reuse",
                "future",
            ]
        )

    # The message names the offending run.json and the version it holds.
    assert raised.value.code == (
        f"error: cannot read --reuse run: {runs / 'future' / 'run.json'}: "
        f"unsupported run schema version {version!r}; this reader reads "
        f"run schema version {RUN_SCHEMA_VERSION}"
    )
