"""Safe-mode records stay byte-identical to the ones captured before twin mode.

Each golden file under ``tests/fixtures/safe_identity/`` was written by this
module on orch ``ca92cf4``, before any twin-mode code existed. A change that
adds a key, a flag, or a reordered field to a safe run makes a comparison here
fail. Set ``ASAGO_UPDATE_GOLDEN=1`` to rewrite the files; do that only for an
intended change to the safe records.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from profiles_fixture import PROFILES_FILE
from test_execute import _config
from test_run_fresh_package_live import (
    _arguments,
    _package,
    _patch_execute,
    _patch_revision,
)

from asago_orch.qualification import run_fresh_package_live as fresh
from asago_orch.run import RunRecord
from asago_orch.run.execute import (
    ExecuteRunner,
    ExecuteSettings,
    ToolSettings,
    make_execute_runner,
)
from asago_orch.run.record import StageRecord

# The consumer prepares each package, as it does for a run.
pytestmark = pytest.mark.usefixtures("consumer_packages")

GOLDEN = Path(__file__).parent / "fixtures" / "safe_identity"
_TIME_KEYS = {"created_at", "started_at", "ended_at"}
_PORT_KEYS = {"target_port", "gateway_port"}


def _scrub(value: Any, tmp_path: Path) -> Any:
    """Replace what differs between runs: times, free ports, temporary paths."""

    if isinstance(value, dict):
        scrubbed: dict[str, Any] = {}
        for key, item in value.items():
            if key in _TIME_KEYS:
                scrubbed[key] = "<time>"
            elif key in _PORT_KEYS:
                scrubbed[key] = "<port>"
            elif key == "ports" and isinstance(item, dict):
                scrubbed[key] = dict.fromkeys(item, "<port>")
            elif key == "port_probes":
                scrubbed[key] = sorted(item.values())
            else:
                scrubbed[key] = _scrub(item, tmp_path)
        return scrubbed
    if isinstance(value, list):
        return [_scrub(item, tmp_path) for item in value]
    if isinstance(value, str):
        return value.replace(str(tmp_path.resolve()), "<tmp>").replace(
            str(tmp_path), "<tmp>"
        )
    return value


def _same_as_golden(name: str, document: Any) -> None:
    path = GOLDEN / f"{name}.json"
    text = json.dumps(document, indent=2, sort_keys=True) + "\n"
    if os.environ.get("ASAGO_UPDATE_GOLDEN") == "1":
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    assert path.read_text(encoding="utf-8") == text


def _settings(tmp_path: Path, **overrides: Any) -> ExecuteSettings:
    values: dict[str, Any] = {
        "orch_python": tmp_path / "orch" / "python",
        "orch_root": tmp_path / "orch",
        "launcher": "asago_orch.qualification.run_fresh_package_live",
        "target": "klarna",
        "profile": "gemma4-oc",
        "profiles_file": tmp_path / "profiles.yaml",
        "target_root": tmp_path / "target",
        "target_python": tmp_path / "target" / "python",
        "tools": ("garak",),
        "tool_settings": {
            "garak": ToolSettings(
                tool="garak",
                python=tmp_path / "garak" / "python",
                checkout=tmp_path / "garak" / "checkout",
                revision="0" * 40,
            )
        },
        "item_timeout_s": 30.0,
        "safe_gateway_port": 8321,
        "gateway_config_name": "ogx-config.yaml",
        "generation_model": "gemma-4-26b-a4b-it",
    }
    values.update(overrides)
    return ExecuteSettings(**values)


@pytest.mark.parametrize(
    ("name", "overrides", "template"),
    [
        ("item-argv", {}, None),
        ("item-argv-all-turns-template", {"judge_turns": "all"}, "TEMPLATE"),
    ],
)
def test_the_launcher_argv_of_a_safe_run_is_unchanged(
    tmp_path: Path, name: str, overrides: dict[str, Any], template: str | None
) -> None:
    argv = ExecuteRunner.item_argv(
        _settings(tmp_path, **overrides),
        tmp_path / "author" / "SCN-011",
        tmp_path / "execute" / "SCN-011",
        tmp_path / template if template else None,
    )

    _same_as_golden(name, _scrub(list(argv), tmp_path))


def test_the_execute_fingerprint_inputs_of_a_safe_run_are_unchanged(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    # The golden was captured from a producer checkout without a profiles file.
    (tmp_path / "producer" / PROFILES_FILE).unlink()
    runner = make_execute_runner(config, config.use_case("klarna"))

    inputs = runner.fingerprint_inputs(config.stage("execute"))

    _same_as_golden("execute-fingerprint-inputs", _scrub(inputs, tmp_path))


@pytest.mark.parametrize("tools", [(), ("garak",)])
def test_the_run_document_of_a_safe_run_is_unchanged(
    tmp_path: Path, tools: tuple[str, ...]
) -> None:
    run = RunRecord(
        path=tmp_path / "run",
        run_id="run-golden",
        created_at="2026-01-01T00:00:00Z",
        config_digest="c" * 64,
        pins=SimpleNamespace(to_document=lambda: {"repositories": {}}),
        stages=[StageRecord(id="execute", owner="orch", mode="in_process")],
        tools=tools,
        persist=False,
    )

    _same_as_golden(f"run-document-{len(tools)}-tools", run.to_document())


def test_the_records_a_safe_launcher_run_writes_are_unchanged(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    package = _package(tmp_path / "package", scenario_id="SCN-042")
    _patch_execute(monkeypatch, [])
    _patch_revision(monkeypatch)
    run_dir = tmp_path / "run"
    args = _arguments(tmp_path, package=package, run_dir=run_dir)

    assert fresh._run(args) == 0

    for name in ("preflight", "launcher-controls", "receipt"):
        document = json.loads((run_dir / f"{name}.json").read_text(encoding="utf-8"))
        _same_as_golden(f"launcher-run-{name}", _scrub(document, tmp_path))
