"""Tests for choosing tools on the command line and recording the choice."""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from test_cli import _contract_config

from asago_orch.__main__ import build_parser, command_plan, command_run
from asago_orch.config import load_config

REPO_ROOT = Path(__file__).resolve().parents[1]
SHIPPED = REPO_ROOT / "config" / "projects.yaml"


def _run_document(capsys: pytest.CaptureFixture[str]) -> dict:
    path_line = next(
        line
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("path:")
    )
    return json.loads(
        (Path(path_line.split(":", 1)[1].strip()) / "run.json").read_text()
    )


def _dry_run(tmp_path: Path, config: Path, *extra: str):
    return build_parser().parse_args(
        [
            "run",
            "--config",
            str(config),
            "--target",
            "airbnb",
            "--to",
            "generate",
            "--dry-run",
            "--runs-dir",
            str(tmp_path / "runs"),
            *extra,
        ]
    )


@pytest.mark.parametrize("command", ["plan", "run"])
def test_tool_repeats_and_defaults_to_none(command: str) -> None:
    parser = build_parser()

    assert parser.parse_args([command]).tools is None
    args = parser.parse_args([command, "--tool", "garak", "--tool", "other"])
    assert args.tools == ["garak", "other"]


def test_a_run_records_the_default_tools(tmp_path: Path, capsys) -> None:
    assert command_run(_dry_run(tmp_path, SHIPPED)) == 0

    assert _run_document(capsys)["tools"] == ["garak"]


def test_a_run_records_the_tools_a_flag_names(tmp_path: Path, capsys) -> None:
    assert command_run(_dry_run(tmp_path, SHIPPED, "--tool", "garak")) == 0

    assert _run_document(capsys)["tools"] == ["garak"]


def test_a_configuration_with_no_adapt_stage_and_no_default_records_no_tools(
    tmp_path: Path, capsys
) -> None:
    config_path = _contract_config(tmp_path)
    args = build_parser().parse_args(
        ["run", "--config", str(config_path), "--dry-run"]
        + ["--runs-dir", str(tmp_path / "runs")]
    )

    assert command_run(args) == 0

    assert "tools" not in _run_document(capsys)


def test_run_rejects_an_unknown_tool_before_it_creates_a_run(
    tmp_path: Path,
) -> None:
    args = _dry_run(tmp_path, SHIPPED, "--tool", "nosuch")

    with pytest.raises(SystemExit, match="unknown tool 'nosuch'"):
        command_run(args)

    assert not (tmp_path / "runs").exists()


def test_run_rejects_the_midojo_pin_as_a_tool_without_an_adapter(
    tmp_path: Path,
) -> None:
    """MiDojo stays a pin Garak's probe imports, so no run selects it."""

    args = _dry_run(tmp_path, SHIPPED, "--tool", "midojo")

    with pytest.raises(SystemExit, match="tool 'midojo' has no adapter"):
        command_run(args)

    assert not (tmp_path / "runs").exists()


def test_plan_rejects_an_unknown_tool(tmp_path: Path) -> None:
    args = build_parser().parse_args(
        ["plan", "--config", str(SHIPPED), "--tool", "nosuch"]
        + ["--runs-dir", str(tmp_path / "runs")]
    )

    with pytest.raises(SystemExit, match="error: unknown tool 'nosuch'"):
        command_plan(args)


def test_plan_names_the_selected_tools(tmp_path: Path, capsys) -> None:
    args = build_parser().parse_args(
        ["plan", "--config", str(SHIPPED), "--target", "airbnb"]
        + ["--runs-dir", str(tmp_path / "runs")]
    )

    assert command_plan(args) == 0

    assert "tools: garak\n" in capsys.readouterr().out


def test_a_run_names_the_selected_tools(tmp_path: Path, capsys) -> None:
    assert command_run(_dry_run(tmp_path, SHIPPED)) == 0

    assert "tools: garak\n" in capsys.readouterr().out


def test_the_shipped_configuration_still_loads_for_the_tests() -> None:
    assert load_config(SHIPPED).select_tools([]) == ("garak",)
