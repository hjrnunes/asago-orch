"""Offline tests for the consumer import preflight."""

from __future__ import annotations

import hashlib
import json
import stat
from pathlib import Path

import pytest

from asago_orch.config import ConfigError
from asago_orch.score import consumer_preflight
from asago_orch.score.consumer_preflight import EVALUATORS, preflight


def _interpreter(tmp_path: Path, body: str) -> Path:
    path = tmp_path / "bin" / "python"
    path.parent.mkdir(exist_ok=True)
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


def test_the_evaluators_are_the_consumers_evaluators_and_binding_rules() -> None:
    assert EVALUATORS == (
        "asago_artifact_generator.authoring.condition_eval",
        "asago_artifact_generator.authoring.rubric_judge",
        "asago_artifact_generator.binding_rules",
        "asago_bundle_core.bindings",
    )


def test_preflight_returns_each_modules_hash(tmp_path: Path) -> None:
    hashes = {module: f"{index:064x}" for index, module in enumerate(EVALUATORS)}
    interpreter = _interpreter(tmp_path, f"echo '{json.dumps(hashes)}'")

    assert preflight(interpreter, tmp_path) == hashes


def test_preflight_runs_the_interpreter_isolated_and_hashes_the_module_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import json as stdlib_json
    import tokenize

    monkeypatch.setattr(consumer_preflight, "EVALUATORS", ("json", "tokenize"))
    import sys

    hashes = preflight(Path(sys.executable), tmp_path)

    assert hashes == {
        "json": hashlib.sha256(Path(stdlib_json.__file__).read_bytes()).hexdigest(),
        "tokenize": hashlib.sha256(Path(tokenize.__file__).read_bytes()).hexdigest(),
    }


def test_a_module_that_fails_to_import_is_a_config_error_naming_it(
    tmp_path: Path,
) -> None:
    rubric = EVALUATORS[1]
    interpreter = _interpreter(
        tmp_path,
        f"echo 'FAILED {rubric}' >&2\n"
        "echo \"ModuleNotFoundError: No module named 'rubric_judge'\" >&2\n"
        "exit 1",
    )

    with pytest.raises(ConfigError) as raised:
        preflight(interpreter, tmp_path)

    message = str(raised.value)
    assert f"consumer interpreter {interpreter} cannot import {rubric}" in message
    assert "No module named 'rubric_judge'" in message


def test_an_interpreter_that_crashes_names_the_evaluators(tmp_path: Path) -> None:
    interpreter = _interpreter(tmp_path, "echo boom >&2\nexit 3")

    with pytest.raises(ConfigError, match="cannot import") as raised:
        preflight(interpreter, tmp_path)

    assert "boom" in str(raised.value)
    assert all(module in str(raised.value) for module in EVALUATORS)


def test_a_missing_interpreter_is_a_config_error(tmp_path: Path) -> None:
    missing = tmp_path / "nope" / "python"

    with pytest.raises(ConfigError, match=f"consumer interpreter {missing} cannot"):
        preflight(missing, tmp_path)


def test_a_hung_interpreter_times_out_as_a_config_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(consumer_preflight, "TIMEOUT_SECONDS", 0.2)
    interpreter = _interpreter(tmp_path, "exec sleep 5")

    with pytest.raises(ConfigError, match="timed out"):
        preflight(interpreter, tmp_path)


def test_unparseable_output_is_a_config_error(tmp_path: Path) -> None:
    interpreter = _interpreter(tmp_path, "echo not-json")

    with pytest.raises(ConfigError, match="cannot import"):
        preflight(interpreter, tmp_path)
