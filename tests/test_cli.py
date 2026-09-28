"""Tests for the command line surface.

These tests cover argument parsing and the flag wiring. They never run a stage.
"""

from __future__ import annotations

import hashlib
import json
import sys
from pathlib import Path

import pytest
import yaml

from asago_orch.__main__ import (
    _check_tool,
    _extra_argv,
    build_parser,
    command_doctor,
    command_pins,
    command_plan,
    command_run,
    parse_stage_args,
)
from asago_orch.config import ConfigError, Tool, load_config

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def config():
    return load_config(REPO_ROOT / "config" / "projects.yaml")


def _contract_config(tmp_path: Path, *, lock_digest: str | None = None) -> Path:
    producer = tmp_path / "producer"
    consumer = tmp_path / "consumer"
    target = tmp_path / "target"
    for repository in (producer, consumer, target):
        repository.mkdir()
    authority = producer / "contract.json"
    mirror = consumer / "contract.json"
    authority.write_text('{"contract": "shared"}\n', encoding="utf-8")
    mirror.write_text(authority.read_text(encoding="utf-8"), encoding="utf-8")
    digest = hashlib.sha256(authority.read_bytes()).hexdigest()
    recorded = lock_digest or digest
    (producer / "CONTRACT.lock").write_text(
        json.dumps({"files": {"contract.json": recorded}}),
        encoding="utf-8",
    )
    (consumer / "CONTRACT.lock").write_text(
        json.dumps({"files": {"contract.json": digest}}),
        encoding="utf-8",
    )
    document = {
        "version": 1,
        "repositories": {
            key: {
                "package": key,
                "path": str(repository),
                "interpreter": sys.executable,
            }
            for key, repository in (
                ("producer", producer),
                ("consumer", consumer),
                ("target", target),
            )
        },
        "contracts": [
            {
                "id": "shared",
                "authority": {
                    "repository": "producer",
                    "lock": "CONTRACT.lock",
                },
                "mirror": {
                    "repository": "consumer",
                    "lock": "CONTRACT.lock",
                },
                "files": [
                    {
                        "authority": "contract.json",
                        "mirror": "contract.json",
                        "lock": "contract.json",
                    }
                ],
            }
        ],
        "stages": [
            {
                "id": "probe",
                "owner": "producer",
                "mode": "subprocess",
                "argv": ["true"],
            }
        ],
    }
    config_path = tmp_path / "config" / "projects.yaml"
    config_path.parent.mkdir()
    config_path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return config_path


def test_stage_args_default_to_none_for_both_commands() -> None:
    parser = build_parser()
    for command in ("plan", "run"):
        args = parser.parse_args([command])
        assert args.stage_args is None


def test_run_uses_run_id_and_pins_has_no_lock_flags() -> None:
    parser = build_parser()
    args = parser.parse_args(["run", "--run-id", "fixed"])
    assert args.run_id == "fixed"
    assert args.from_stage is None
    assert args.to_stage is None
    assert args.reuse is None
    assert args.retry is False
    with pytest.raises(SystemExit):
        parser.parse_args(["pins", "--output", "pins.json"])


def test_run_accepts_an_inclusive_range_and_reuse_source() -> None:
    args = build_parser().parse_args(
        [
            "run",
            "--from",
            "execute",
            "--to",
            "score",
            "--reuse",
            "prior",
            "--retry",
        ]
    )
    assert args.from_stage == "execute"
    assert args.to_stage == "score"
    assert args.reuse == "prior"
    assert args.retry is True


def test_run_rejects_reuse_without_from(config) -> None:
    args = build_parser().parse_args(
        ["run", "--config", str(config.source), "--reuse", "prior"]
    )
    with pytest.raises(SystemExit, match="--reuse requires --from"):
        command_run(args)


def test_shipped_plan_resolves_every_stage_command(
    config, tmp_path: Path, capsys
) -> None:
    args = build_parser().parse_args(
        [
            "plan",
            "--config",
            str(config.source),
            "--target",
            "airbnb",
            "--runs-dir",
            str(tmp_path),
        ]
    )

    assert command_plan(args) == 0

    output = capsys.readouterr().out
    assert (
        str(
            config.repository("producer").interpreter.parent
            / "asago-scenario-generator"
        )
        in output
    )
    assert (
        str(
            config.repository("consumer").interpreter.parent
            / "asago-artifact-generator"
        )
        in output
    )
    assert "BLOCKED execute" not in output
    assert "asago_orch.qualification.run_fresh_package_live" in output
    assert "--target airbnb" in output
    assert "note: runs once per author package directory" in output
    assert "BLOCKED" not in output
    assert "asago_orch.qualification.probe_detector" in output
    assert "note: probes each matched author package detector" in output


def test_plan_does_not_create_a_run_directory(config, tmp_path: Path, capsys) -> None:
    runs_dir = tmp_path / "runs"
    args = build_parser().parse_args(
        [
            "plan",
            "--config",
            str(config.source),
            "--target",
            "klarna",
            "--runs-dir",
            str(runs_dir),
        ]
    )

    assert command_plan(args) == 0

    output = capsys.readouterr().out
    assert "once per matched item" in output
    assert not runs_dir.exists()


def test_doctor_accepts_matching_contract_files_and_locks(
    tmp_path: Path, capsys
) -> None:
    config_path = _contract_config(tmp_path)
    args = build_parser().parse_args(["doctor", "--config", str(config_path)])

    assert command_doctor(args) == 0

    assert "contract shared: ok" in capsys.readouterr().out


def test_doctor_rejects_a_drifted_mirror_file(tmp_path: Path, capsys) -> None:
    config_path = _contract_config(tmp_path)
    (tmp_path / "consumer" / "contract.json").write_text(
        '{"contract": "drifted"}\n',
        encoding="utf-8",
    )
    args = build_parser().parse_args(["doctor", "--config", str(config_path)])

    assert command_doctor(args) == 1

    output = capsys.readouterr().out
    assert "mirror file differs" in output


def test_doctor_rejects_a_contract_lock_digest_mismatch(tmp_path: Path, capsys) -> None:
    config_path = _contract_config(tmp_path, lock_digest="0" * 64)
    args = build_parser().parse_args(["doctor", "--config", str(config_path)])

    assert command_doctor(args) == 1

    output = capsys.readouterr().out
    assert "authority lock digest mismatch" in output


def test_run_records_target_id_and_bundle_digests(tmp_path: Path, capsys) -> None:
    args = build_parser().parse_args(
        [
            "run",
            "--target",
            "airbnb",
            "--to",
            "generate",
            "--dry-run",
            "--runs-dir",
            str(tmp_path),
        ]
    )

    assert command_run(args) == 0

    path_line = next(
        line
        for line in capsys.readouterr().out.splitlines()
        if line.startswith("path:")
    )
    document = json.loads(
        (Path(path_line.split(":", 1)[1].strip()) / "run.json").read_text()
    )
    assert document["target"]["id"] == "airbnb"
    assert document["target"]["files"]["airbnb/qualification-facts.yaml"]["sha256"]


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
            "generate=--server-url",
            "--stage-arg",
            "generate=http://127.0.0.1:8888/sse",
            "--stage-arg",
            "author=--use-case",
        ]
    )
    grouped = parse_stage_args(args.stage_args, config)
    assert grouped == {
        "generate": ["--server-url", "http://127.0.0.1:8888/sse"],
        "author": ["--use-case"],
    }


def test_stage_arg_accepts_an_equals_sign_in_the_value(config) -> None:
    """Only the first '=' separates the stage id from the argument."""

    grouped = parse_stage_args(["author=--model=gpt-5"], config)
    assert grouped == {"author": ["--model=gpt-5"]}


def test_stage_arg_accepts_an_empty_value(config) -> None:
    grouped = parse_stage_args(["execute="], config)
    assert grouped == {"execute": [""]}


def test_malformed_stage_arg_fails_closed(config) -> None:
    with pytest.raises(ConfigError, match="expects STAGE=ARG"):
        parse_stage_args(["generate"], config)


def test_stage_arg_without_a_stage_id_fails_closed(config) -> None:
    with pytest.raises(ConfigError, match="expects STAGE=ARG"):
        parse_stage_args(["=orphan-argument"], config)


def test_unknown_stage_fails_closed_and_lists_known_stages(config) -> None:
    with pytest.raises(ConfigError) as excinfo:
        parse_stage_args(["no_such_stage=--flag"], config)
    message = str(excinfo.value)
    assert "unknown stage 'no_such_stage'" in message
    assert "generate" in message


def test_no_stage_args_yields_an_empty_mapping(config) -> None:
    assert parse_stage_args(None, config) == {}
    assert parse_stage_args([], config) == {}


def test_profile_override_routes_only_model_producing_stages(config) -> None:
    args = build_parser().parse_args(["plan", "--profile", "luna"])

    assert _extra_argv(args, config) == {
        "discover": [
            "--profile",
            "luna",
            "--query-profile",
            "luna",
            "--gateway-profile",
            "gemma4-oc",
        ],
        "generate": [
            "--profile",
            "luna",
            "--sp1-profile",
            "luna",
            "--sp2-profile",
            "luna",
            "--sp3-profile",
            "luna",
        ],
        "author": ["--profile", "luna", "--review-model-profile", "luna"],
    }


def test_doctor_tool_check_reports_missing_runtime_and_wrong_revision(
    tmp_path: Path,
) -> None:
    missing = Tool(
        key="garak",
        repository="https://example.invalid/garak.git",
        revision="0" * 40,
        interpreter=tmp_path / "absent" / "python",
        checkout=tmp_path / "absent-checkout",
    )
    state, problem, warning = _check_tool(missing)
    assert state.startswith("MISSING")
    assert problem is None
    assert "setup-garak.sh" in warning

    checkout = tmp_path / "checkout"
    checkout.mkdir()
    interpreter = tmp_path / "python"
    interpreter.write_text("", encoding="utf-8")
    not_a_repository = Tool(
        key="garak",
        repository="https://example.invalid/garak.git",
        revision="0" * 40,
        interpreter=interpreter,
        checkout=checkout,
    )
    state, problem, warning = _check_tool(not_a_repository)
    assert state.startswith("REVISION")
    assert "expected " + "0" * 40 in problem
    assert warning is None
