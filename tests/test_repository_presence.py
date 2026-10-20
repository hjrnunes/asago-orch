"""Tests for skipping a test whose sibling repository checkout is absent."""

from __future__ import annotations

from pathlib import Path

import pytest
import yaml
from config_keys import CONFIG_KEYS
from repository_presence import skip_unless_present

from asago_orch.config import ProjectsConfig, load_config


def _config(tmp_path: Path) -> ProjectsConfig:
    """A configuration whose consumer directory is absent."""

    for key in ("producer", "target"):
        (tmp_path / key).mkdir()
    document = {
        "version": 1,
        "python_floor": ">=3.11",
        **CONFIG_KEYS,
        "repositories": {
            key: {"package": key, "path": key, "path_env": f"TEST_{key}"}
            for key in ("producer", "consumer", "target")
        },
        "stages": [
            {"id": "one", "owner": "producer", "mode": "subprocess", "argv": ["true"]}
        ],
    }
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_config(path, overrides={})


def test_present_repositories_let_the_test_run(tmp_path: Path) -> None:
    assert skip_unless_present(_config(tmp_path), ("producer", "target")) is None


def test_an_absent_repository_skips_naming_its_path_and_variable(
    tmp_path: Path,
) -> None:
    with pytest.raises(pytest.skip.Exception) as skipped:
        skip_unless_present(_config(tmp_path), ("producer", "consumer"))

    assert str(skipped.value) == (
        f"consumer checkout absent at {tmp_path / 'consumer'} "
        "(set TEST_consumer to override)"
    )
