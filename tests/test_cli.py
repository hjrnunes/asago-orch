"""Tests for the command line surface.

These tests cover argument parsing and the flag wiring. They never run a stage.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from asago_orch.__main__ import build_parser, parse_stage_args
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
