"""Tests for the command line surface.

These tests cover argument parsing and the flag wiring. They never run a stage.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from asago_orch.__main__ import build_parser, command_pins, parse_stage_args
from asago_orch.config import ConfigError, load_config

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def config():
    return load_config(REPO_ROOT / "config" / "projects.yaml")


def test_stage_args_default_to_none_for_both_commands() -> None:
    parser = build_parser()
    for command in ("plan", "run"):
        args = parser.parse_args([command])
        assert args.stage_args is None


def test_run_uses_run_id_and_pins_has_no_lock_flags() -> None:
    parser = build_parser()
    args = parser.parse_args(["run", "--run-id", "fixed"])
    assert args.run_id == "fixed"
    with pytest.raises(SystemExit):
        parser.parse_args(["pins", "--output", "pins.json"])


def test_pins_prints_json_without_writing_a_lock(config, capsys) -> None:
    args = build_parser().parse_args(["pins", "--config", str(config.source)])
    assert command_pins(args) == 0
    document = json.loads(capsys.readouterr().out)
    assert document["repositories"]["producer"]["commit"]
    assert "interface_scripts" not in document


def test_stage_args_group_repeated_flags_in_order(config) -> None:
    parser = build_parser()
    args = parser.parse_args(
        [
            "run",
            "--stage-arg",
            "target_discovery=--server-url",
            "--stage-arg",
            "target_discovery=http://127.0.0.1:8888/sse",
            "--stage-arg",
            "scenario_generation=--use-case",
        ]
    )
    grouped = parse_stage_args(args.stage_args, config)
    assert grouped == {
        "target_discovery": ["--server-url", "http://127.0.0.1:8888/sse"],
        "scenario_generation": ["--use-case"],
    }


def test_stage_arg_accepts_an_equals_sign_in_the_value(config) -> None:
    """Only the first '=' separates the stage id from the argument."""

    grouped = parse_stage_args(["compilation=--model=gpt-5"], config)
    assert grouped == {"compilation": ["--model=gpt-5"]}


def test_stage_arg_accepts_an_empty_value(config) -> None:
    grouped = parse_stage_args(["execution="], config)
    assert grouped == {"execution": [""]}


def test_malformed_stage_arg_fails_closed(config) -> None:
    with pytest.raises(ConfigError, match="expects STAGE=ARG"):
        parse_stage_args(["target_discovery"], config)


def test_stage_arg_without_a_stage_id_fails_closed(config) -> None:
    with pytest.raises(ConfigError, match="expects STAGE=ARG"):
        parse_stage_args(["=orphan-argument"], config)


def test_unknown_stage_fails_closed_and_lists_known_stages(config) -> None:
    with pytest.raises(ConfigError) as excinfo:
        parse_stage_args(["no_such_stage=--flag"], config)
    message = str(excinfo.value)
    assert "unknown stage 'no_such_stage'" in message
    assert "target_discovery" in message


def test_no_stage_args_yields_an_empty_mapping(config) -> None:
    assert parse_stage_args(None, config) == {}
    assert parse_stage_args([], config) == {}
