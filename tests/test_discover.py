"""Offline tests for the target discovery stage."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from config_keys import CONFIG_KEYS
from run_record_builder import create_run_record

from asago_orch.config import ConfigError, load_config
from asago_orch.run import RunRunner
from asago_orch.run.discover import make_discover_runner


def _config(tmp_path: Path, *, port: int = 8888):
    repo = tmp_path / "repo"
    producer = tmp_path / "producer"
    consumer = tmp_path / "consumer"
    target_repo = tmp_path / "target"
    for path in (repo, producer, consumer, target_repo):
        path.mkdir()
    bundle = tmp_path / "data" / "targets" / "demo"
    bundle.mkdir(parents=True)
    for name in (
        "use-case.txt",
        "risk-extraction.json",
        "sssom.tsv",
        "qualification-facts.yaml",
        "runtime-contract.json",
    ):
        (bundle / name).write_text(name, encoding="utf-8")
    (bundle / "target.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": "target-bundle-v1",
                "target": "demo",
                "inputs": {
                    "use_case": "demo/use-case.txt",
                    "risk_extraction": "demo/risk-extraction.json",
                    "sssom": "demo/sssom.tsv",
                    "qualification_facts": "demo/qualification-facts.yaml",
                    "runtime_contract": "demo/runtime-contract.json",
                },
                "discovery": {
                    "target_id": "mini-demo",
                    "authorization_scope_id": "demo-safe-local",
                    "read_only_operations": ["get_item"],
                    "mutating_operations": ["set_item"],
                    "mcp": {"port": port, "path": "/sse"},
                    "capture": {"query_source": "use_case"},
                },
            }
        ),
        encoding="utf-8",
    )
    config_path = tmp_path / "config" / "projects.yaml"
    config_path.parent.mkdir()
    document: dict[str, Any] = {
        "version": 1,
        **CONFIG_KEYS,
        "gold_dir": "data/gold",
        "target_bundles": {"root": "data/targets"},
        "repositories": {
            key: {
                "package": key,
                "path": str(path),
                "interpreter": sys.executable,
            }
            for key, path in {
                "orch": repo,
                "producer": producer,
                "consumer": consumer,
                "target": target_repo,
            }.items()
        },
        "stages": [
            {
                "id": "discover",
                "owner": "orch",
                "mode": "in_process",
                "target_inputs": [
                    "use_case",
                    "risk_extraction",
                    "sssom",
                    "qualification_facts",
                    "runtime_contract",
                ],
                "settings": {
                    "profiles_file": "config/model-profiles.yaml",
                    "discovery_profile": "gemma4-oc",
                    "capture_query_profile": "gemma4-oc",
                },
            },
            {
                "id": "generate",
                "owner": "orch",
                "mode": "in_process",
                "reads": ["discover"],
            },
        ],
    }
    config_path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_config(config_path)


def _run(config, tmp_path: Path, *, run_id: str = "run"):
    return create_run_record(config, tmp_path / "runs", run_id)


def _argument(argv: tuple[str, ...], flag: str) -> Path:
    return Path(argv[argv.index(flag) + 1])


def _fake_commands(
    calls: list[tuple[str, ...]],
    *,
    discovery_exit: int = 0,
    capture_exit: int = 0,
    start_exit: int = 0,
    capture_evidence: dict[str, Any] | None = None,
):
    def invoke(
        argv: tuple[str, ...],
        _cwd: Path,
        log_path: Path,
        _timeout: float,
    ) -> int:
        calls.append(argv)
        with log_path.open("a", encoding="utf-8") as log:
            log.write("fake: " + " ".join(argv) + "\n")
        if "start-safe" in argv:
            return start_exit
        if "verify-safe" in argv:
            return 0
        if "stop-safe" in argv:
            return 0
        if any("asago-target-scan" in part for part in argv):
            if discovery_exit:
                return discovery_exit
            output = _argument(argv, "--output-dir")
            output.mkdir(parents=True)
            (output / "execution-target-profile.json").write_text(
                json.dumps({"semantic_digest": "profile-digest"}),
                encoding="utf-8",
            )
            return 0
        if any("capture_runtime_context" in part for part in argv):
            if capture_exit:
                if capture_evidence is not None:
                    output = _argument(argv, "--output")
                    output.mkdir(parents=True)
                    for name in ("observation.json", "runtime-context.json"):
                        (output / name).write_text(
                            json.dumps(capture_evidence),
                            encoding="utf-8",
                        )
                return capture_exit
            output = _argument(argv, "--output")
            output.mkdir(parents=True)
            (output / "runtime-context.json").write_text(
                json.dumps(
                    {
                        "state": {"seed": True},
                        "target_profile_digest": "profile-digest",
                        "read_observation_diagnostics": [
                            {
                                "code": "text_search_unavailable",
                                "status": "no_call",
                            }
                        ],
                    }
                ),
                encoding="utf-8",
            )
            return 0
        raise AssertionError(f"unexpected fake command: {argv}")

    return invoke


def _command_labels(calls: list[tuple[str, ...]]) -> list[str]:
    labels = []
    for command in calls:
        if "start-safe" in command:
            labels.append("start-safe")
        elif "verify-safe" in command:
            labels.append("verify-safe")
        elif "stop-safe" in command:
            labels.append("stop-safe")
        elif any("asago-target-scan" in part for part in command):
            labels.append("mcp")
        elif any("capture_runtime_context" in part for part in command):
            labels.append("capture_runtime_context")
        else:
            raise AssertionError(f"unrecognized command: {command}")
    return labels


def test_discover_success_writes_profile_and_context_and_stops(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    target = config.target_bundle("demo")
    run = _run(config, tmp_path)
    calls: list[tuple[str, ...]] = []

    result = RunRunner(
        config,
        run,
        target_bundle=target,
        in_process={
            "discover": make_discover_runner(
                config,
                target,
                command_runner=_fake_commands(calls),
            )
        },
    ).execute(to_stage="discover")

    assert result.succeeded == ("discover",)
    output = run.stage_output_dir("discover")
    assert (output / "execution-target-profile.json").is_file()
    assert (output / "runtime-context.json").is_file()
    assert (output / "discovery" / "execution-target-profile.json").is_file()
    assert (output / "capture" / "runtime-context.json").is_file()
    assert _command_labels(calls) == [
        "start-safe",
        "verify-safe",
        "mcp",
        "capture_runtime_context",
        "stop-safe",
    ]
    assert run.stage("discover").subprocesses[-1]["exit_code"] == 0
    assert "fake:" in run.stage_log_path("discover").read_text(encoding="utf-8")
    lifecycle = [
        argv for argv in calls if {"start-safe", "verify-safe", "stop-safe"} & set(argv)
    ]
    assert len(lifecycle) == 3
    for argv in lifecycle:
        assert str(_argument(argv, "--safe-gateway-port")) == str(
            config.safe_gateway_port
        )
        assert str(_argument(argv, "--gateway-config-name")) == (
            config.gateway_config_name
        )


@pytest.mark.parametrize(
    ("failure", "expected_kind", "expected_calls"),
    [
        (
            "discovery",
            "discovery",
            ["start-safe", "verify-safe", "mcp", "stop-safe"],
        ),
        (
            "capture",
            "capture",
            [
                "start-safe",
                "verify-safe",
                "mcp",
                "capture_runtime_context",
                "stop-safe",
            ],
        ),
    ],
)
def test_discover_failures_stop_after_start(
    tmp_path: Path,
    failure: str,
    expected_kind: str,
    expected_calls: list[str],
) -> None:
    config = _config(tmp_path)
    target = config.target_bundle("demo")
    run = _run(config, tmp_path)
    calls: list[tuple[str, ...]] = []
    runner = make_discover_runner(
        config,
        target,
        command_runner=_fake_commands(
            calls,
            discovery_exit=3 if failure == "discovery" else 0,
            capture_exit=4 if failure == "capture" else 0,
        ),
    )

    result = RunRunner(
        config,
        run,
        target_bundle=target,
        in_process={"discover": runner},
    ).execute(to_stage="discover")

    assert result.failed == ("discover",)
    assert run.stage("discover").failure["kind"] == expected_kind
    assert _command_labels(calls) == expected_calls
    recorded = [tuple(item["argv"]) for item in run.stage("discover").subprocesses]
    assert _command_labels(recorded) == expected_calls


def test_discover_capture_failure_preserves_evidence_and_diagnostic_codes(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    target = config.target_bundle("demo")
    run = _run(config, tmp_path)
    calls: list[tuple[str, ...]] = []
    runner = make_discover_runner(
        config,
        target,
        command_runner=_fake_commands(
            calls,
            capture_exit=9,
            capture_evidence={
                "read_observation_diagnostics": [
                    {"code": "query_dropped_invalid_quote"},
                    {"code": "query_planning_failed"},
                ]
            },
        ),
    )

    result = RunRunner(
        config,
        run,
        target_bundle=target,
        in_process={"discover": runner},
    ).execute(to_stage="discover")

    assert result.failed == ("discover",)
    failure = run.stage("discover").failure
    assert failure["kind"] == "capture"
    assert "query_dropped_invalid_quote" in failure["detail"]
    assert "query_planning_failed" in failure["detail"]
    capture_output = run.stage_output_dir("discover") / "capture"
    assert (capture_output / "observation.json").is_file()
    assert (capture_output / "runtime-context.json").is_file()


def test_discover_start_failure_does_not_attempt_stop(tmp_path: Path) -> None:
    config = _config(tmp_path)
    target = config.target_bundle("demo")
    run = _run(config, tmp_path)
    calls: list[tuple[str, ...]] = []
    runner = make_discover_runner(
        config,
        target,
        command_runner=_fake_commands(calls, start_exit=2),
    )

    result = RunRunner(
        config,
        run,
        target_bundle=target,
        in_process={"discover": runner},
    ).execute(to_stage="discover")

    assert result.failed == ("discover",)
    assert run.stage("discover").failure["kind"] == "target_start"
    assert _command_labels(calls) == ["start-safe"]
    recorded = [tuple(item["argv"]) for item in run.stage("discover").subprocesses]
    assert _command_labels(recorded) == ["start-safe"]


def test_discover_plan_only_does_not_invoke_commands(tmp_path: Path) -> None:
    config = _config(tmp_path)
    target = config.target_bundle("demo")
    run = _run(config, tmp_path)
    calls: list[tuple[str, ...]] = []
    runner = make_discover_runner(
        config,
        target,
        command_runner=_fake_commands(calls),
    )

    planned = RunRunner(
        config,
        run,
        target_bundle=target,
        in_process={"discover": runner},
    ).plan(to_stage="discover")

    assert planned[0].status == "not_attempted"
    assert calls == []


def test_discover_separates_planner_and_gateway_profiles(tmp_path: Path) -> None:
    config = _config(tmp_path)
    stage = config.stage("discover")
    stage.settings["discovery_profile"] = "luna"
    stage.settings["capture_query_profile"] = "luna"
    stage.settings["gateway_profile"] = "gemma4-oc"
    target = config.target_bundle("demo")
    run = _run(config, tmp_path)

    commands = make_discover_runner(config, target).plan_commands(stage, run)

    lifecycle_profiles = [
        command[command.index("--profile") + 1]
        for command in commands
        if any("run_recipe" in part for part in command)
    ]
    scanner = next(command for command in commands if "asago-target-scan" in command[0])
    capture = next(
        command
        for command in commands
        if any("capture_runtime_context" in part for part in command)
    )
    assert lifecycle_profiles == ["gemma4-oc", "gemma4-oc", "gemma4-oc"]
    assert scanner[scanner.index("--profile") + 1] == "luna"
    assert capture[capture.index("--query-profile") + 1] == "luna"


def test_discover_profiles_fall_back_to_the_configured_default(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    object.__setattr__(config, "default_profile", "configured-default")
    stage = config.stage("discover")
    for key in ("discovery_profile", "capture_query_profile", "gateway_profile"):
        stage.settings.pop(key, None)
    runner = make_discover_runner(config, config.target_bundle("demo"))

    profiles = runner.fingerprint_profiles(stage)

    path = tmp_path / "producer" / "config" / "model-profiles.yaml"
    assert profiles == {
        "discovery_profile": ("configured-default", path),
        "capture_query_profile": ("configured-default", path),
        "gateway_profile": ("configured-default", path),
    }


def test_discover_rejects_a_non_safe_port(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="must use safe MCP port"):
        _config(tmp_path, port=8890).target_bundle("demo")


def test_reuse_of_discover_output_skips_lifecycle(tmp_path: Path) -> None:
    config = _config(tmp_path)
    target = config.target_bundle("demo")
    source = _run(config, tmp_path, run_id="source")
    calls: list[tuple[str, ...]] = []
    runner = make_discover_runner(
        config,
        target,
        command_runner=_fake_commands(calls),
    )
    RunRunner(
        config,
        source,
        target_bundle=target,
        in_process={"discover": runner},
    ).execute(to_stage="discover")
    assert calls

    resumed = _run(config, tmp_path, run_id="resumed")
    result = RunRunner(
        config,
        resumed,
        target_bundle=target,
        in_process={"generate": lambda _stage, ledger: None},
    ).execute(from_stage="generate", to_stage="generate", reuse=source.path)

    assert result.reused == ("discover",)
    assert result.succeeded == ("generate",)
    assert _command_labels(calls) == [
        "start-safe",
        "verify-safe",
        "mcp",
        "capture_runtime_context",
        "stop-safe",
    ]
    assert len(resumed.stage("discover").subprocesses) == 5


def test_discover_fingerprint_profiles_follow_overrides(tmp_path: Path) -> None:
    config = _config(tmp_path)
    runner = make_discover_runner(
        config,
        config.target_bundle("demo"),
        extra_argv=(
            "--profile",
            "planner",
            "--query-profile",
            "planner",
            "--gateway-profile",
            "gemma4-oc",
        ),
    )

    profiles = runner.fingerprint_profiles(config.stage("discover"))

    path = tmp_path / "producer" / "config" / "model-profiles.yaml"
    assert profiles == {
        "discovery_profile": ("planner", path),
        "capture_query_profile": ("planner", path),
        "gateway_profile": ("gemma4-oc", path),
    }


def _scanner_and_capture(
    config, tmp_path: Path, extra_argv: tuple[str, ...]
) -> tuple[tuple[str, ...], tuple[str, ...], list[str]]:
    runner = make_discover_runner(
        config, config.target_bundle("demo"), extra_argv=extra_argv
    )
    commands = runner.plan_commands(config.stage("discover"), _run(config, tmp_path))
    scanner = next(command for command in commands if "asago-target-scan" in command[0])
    capture = next(
        command
        for command in commands
        if any("capture_runtime_context" in part for part in command)
    )
    lifecycle = [
        command[command.index("--profile") + 1]
        for command in commands
        if any("run_recipe" in part for part in command)
    ]
    return scanner, capture, lifecycle


def test_discover_overrides_reach_the_scanner_and_capture(tmp_path: Path) -> None:
    config = _config(tmp_path)
    profiles = tmp_path / "alt-profiles.yaml"

    scanner, capture, lifecycle = _scanner_and_capture(
        config,
        tmp_path,
        (
            "--mode",
            "full",
            "--interpretation-batch-size",
            "3",
            "--profiles",
            str(profiles),
            "--query-profile",
            "planner",
        ),
    )

    assert scanner[scanner.index("--mode") + 1] == "full"
    assert scanner[scanner.index("--interpretation-batch-size") + 1] == "3"
    assert scanner[scanner.index("--profiles-file") + 1] == str(profiles)
    assert capture[capture.index("--query-profile") + 1] == "planner"
    # Without an explicit gateway setting the query profile also drives it.
    assert lifecycle == ["planner", "planner", "planner"]


def test_discover_target_model_profile_override_selects_the_gateway(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    config.stage("discover").settings["gateway_profile"] = "gemma4-oc"

    _, capture, lifecycle = _scanner_and_capture(
        config,
        tmp_path,
        ("--query-profile", "planner", "--target-model-profile", "luna"),
    )

    assert capture[capture.index("--query-profile") + 1] == "planner"
    assert lifecycle == ["luna", "luna", "luna"]


@pytest.mark.parametrize(
    ("extra_argv", "message"),
    [
        (
            ("--interpretation-batch-size", "many"),
            "--interpretation-batch-size must be an integer",
        ),
        (("--profile", ""), "discover discovery_profile must not be empty"),
        (("--query-profile", ""), "discover capture_query_profile must not be empty"),
        (("--gateway-profile", ""), "discover gateway_profile must not be empty"),
    ],
)
def test_discover_rejects_invalid_overrides(
    tmp_path: Path, extra_argv: tuple[str, ...], message: str
) -> None:
    config = _config(tmp_path)

    with pytest.raises(ConfigError, match=message):
        _scanner_and_capture(config, tmp_path, extra_argv)
