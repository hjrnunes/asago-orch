"""Offline tests for the target discovery stage."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from config_keys import CONFIG_KEYS
from jsonschema import Draft202012Validator
from profiles_fixture import (
    PROFILES_FILE,
    assert_refused_before_any_stage,
    missing_profiles_message,
    write_profiles,
)
from repository_presence import skip_unless_present
from run_record_builder import create_run_record
from stage_doubles import FunctionStage
from use_case_fixtures import write_use_case, write_use_case_with_target

from asago_orch.config import ConfigError, load_config
from asago_orch.qualification.target_profile import (
    ExecutionTargetProfile,
    inventory_digest,
)
from asago_orch.run import RunRunner
from asago_orch.run.carrier_marking import mark_carriers
from asago_orch.run.discover import make_discover_runner
from asago_orch.run.interrupt import StageInterrupted
from asago_orch.run.profile_tools import drop_tools
from asago_orch.run.stage_runner import StageFailure, StageResult, StageRunner

_DIGEST = "d" * 64


def _config(
    tmp_path: Path,
    *,
    mcp_url: str = "http://127.0.0.1:{port}/sse",
    key: str = "demo",
    contracts: list[dict[str, Any]] | None = None,
    declaration: str | None = None,
    endpoint: dict[str, Any] | None = None,
):
    repo = tmp_path / "repo"
    producer = tmp_path / "producer"
    consumer = tmp_path / "consumer"
    target_repo = tmp_path / "target"
    for path in (repo, producer, consumer, target_repo):
        path.mkdir(exist_ok=True)
    write_profiles(producer)
    write_use_case_with_target(
        tmp_path / "data",
        key,
        mcp_url=mcp_url,
        declaration=declaration,
        endpoint=endpoint,
    )
    config_path = tmp_path / "config" / "projects.yaml"
    config_path.parent.mkdir()
    document: dict[str, Any] = {
        "version": 1,
        **CONFIG_KEYS,
        "gold_dir": "data/gold",
        "targets": {"root": "data/targets"},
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
    if contracts is not None:
        document["contracts"] = contracts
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
    profile: dict[str, Any] | None = None,
    runtime_text: str | None = None,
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
        label = _recipe_command(argv)
        if label == "start":
            return start_exit
        if label in ("verify", "stop"):
            return 0
        if any("asago-target-scan" in part for part in argv):
            if discovery_exit:
                return discovery_exit
            output = _argument(argv, "--output-dir")
            output.mkdir(parents=True)
            (output / "execution-target-profile.json").write_text(
                json.dumps(profile or {"semantic_digest": _DIGEST}),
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
            captured = json.loads(
                _argument(argv, "--target-profile").read_text(encoding="utf-8")
            )
            (output / "runtime-context.json").write_text(
                runtime_text
                if runtime_text is not None
                else json.dumps(
                    {
                        "state": {"seed": True},
                        "target_profile_digest": captured["semantic_digest"],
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


def _recipe_command(argv: tuple[str, ...]) -> str | None:
    """Return the ``run_recipe`` command ``argv`` runs, or None for another tool."""

    module = "asago_orch.qualification.run_recipe"
    return argv[argv.index(module) + 1] if module in argv else None


def _command_labels(calls: list[tuple[str, ...]]) -> list[str]:
    labels = []
    for command in calls:
        recipe = _recipe_command(command)
        if recipe is not None:
            labels.append(recipe)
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
    target = config.use_case("demo")
    run = _run(config, tmp_path)
    calls: list[tuple[str, ...]] = []

    result = RunRunner(
        config,
        run,
        use_case=target,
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
        "start",
        "verify",
        "mcp",
        "capture_runtime_context",
        "stop",
    ]
    assert run.stage("discover").subprocesses[-1]["exit_code"] == 0
    assert "fake:" in run.stage_log_path("discover").read_text(encoding="utf-8")
    lifecycle = [argv for argv in calls if _recipe_command(argv) is not None]
    assert len(lifecycle) == 3
    for argv in lifecycle:
        # The endpoint block decides what discover's start adds; run_recipe
        # reads it from the target config for the discover stage.
        assert _argument(argv, "--target-config") == target.target.manifest
        assert str(_argument(argv, "--stage")) == "discover"
        assert str(_argument(argv, "--port")) == "8888"
        assert _argument(argv, "--target-root") == config.repository("target").path
        assert "--domain" not in argv
        assert "--state-summary" not in argv


@pytest.mark.parametrize(
    ("failure", "expected_kind", "expected_calls"),
    [
        (
            "discovery",
            "discovery",
            ["start", "verify", "mcp", "stop"],
        ),
        (
            "capture",
            "capture",
            [
                "start",
                "verify",
                "mcp",
                "capture_runtime_context",
                "stop",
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
    target = config.use_case("demo")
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
        use_case=target,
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
    target = config.use_case("demo")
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
        use_case=target,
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
    target = config.use_case("demo")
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
        use_case=target,
        in_process={"discover": runner},
    ).execute(to_stage="discover")

    assert result.failed == ("discover",)
    assert run.stage("discover").failure["kind"] == "target_start"
    assert _command_labels(calls) == ["start"]
    recorded = [tuple(item["argv"]) for item in run.stage("discover").subprocesses]
    assert _command_labels(recorded) == ["start"]


def test_discover_plan_only_does_not_invoke_commands(tmp_path: Path) -> None:
    config = _config(tmp_path)
    target = config.use_case("demo")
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
        use_case=target,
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
    target = config.use_case("demo")
    run = _run(config, tmp_path)

    commands = make_discover_runner(config, target).plan_commands(stage, run)

    lifecycle = [
        command for command in commands if any("run_recipe" in part for part in command)
    ]
    scanner = next(command for command in commands if "asago-target-scan" in command[0])
    capture = next(
        command
        for command in commands
        if any("capture_runtime_context" in part for part in command)
    )
    # The target's lifecycle takes no model profile.
    assert len(lifecycle) == 3
    assert not any("--profile" in command for command in lifecycle)
    profiles = make_discover_runner(config, target).fingerprint_profiles(stage)
    assert profiles["gateway_profile"][0] == "gemma4-oc"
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
    runner = make_discover_runner(config, config.use_case("demo"))

    profiles = runner.fingerprint_profiles(stage)

    path = tmp_path / "producer" / "config" / "model-profiles.yaml"
    assert profiles == {
        "discovery_profile": ("configured-default", path),
        "capture_query_profile": ("configured-default", path),
        "gateway_profile": ("configured-default", path),
    }


def test_discover_gateway_profile_defaults_to_the_capture_query_profile(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    stage = config.stage("discover")
    stage.settings["capture_query_profile"] = "luna"
    stage.settings.pop("gateway_profile", None)

    profiles = make_discover_runner(
        config, config.use_case("demo")
    ).fingerprint_profiles(stage)

    assert profiles["capture_query_profile"][0] == "luna"
    assert profiles["gateway_profile"][0] == "luna"


def test_discover_reads_the_discovery_mode_setting(tmp_path: Path) -> None:
    config = _config(tmp_path)
    stage = config.stage("discover")
    stage.settings["discovery_mode"] = "full"

    commands = make_discover_runner(config, config.use_case("demo")).plan_commands(
        stage, _run(config, tmp_path)
    )

    scanner = next(command for command in commands if "asago-target-scan" in command[0])
    assert scanner[scanner.index("--mode") + 1] == "full"


def test_discover_rejects_an_mcp_url_without_the_port_placeholder(
    tmp_path: Path,
) -> None:
    with pytest.raises(ConfigError, match="is the port the target runs on"):
        _config(tmp_path, mcp_url="http://127.0.0.1:8890/sse").use_case("demo")


def test_reuse_of_discover_output_skips_lifecycle(tmp_path: Path) -> None:
    config = _config(tmp_path)
    target = config.use_case("demo")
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
        use_case=target,
        in_process={"discover": runner},
    ).execute(to_stage="discover")
    assert calls

    resumed = _run(config, tmp_path, run_id="resumed")
    result = RunRunner(
        config,
        resumed,
        use_case=target,
        in_process={"generate": FunctionStage()},
    ).execute(from_stage="generate", to_stage="generate", reuse=source.path)

    assert result.reused == ("discover",)
    assert result.succeeded == ("generate",)
    assert _command_labels(calls) == [
        "start",
        "verify",
        "mcp",
        "capture_runtime_context",
        "stop",
    ]
    assert len(resumed.stage("discover").subprocesses) == 5


def test_a_missing_discover_profiles_file_refuses_the_run_before_any_stage(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    profiles = tmp_path / "producer" / PROFILES_FILE
    profiles.unlink()
    ledger = _run(config, tmp_path)
    calls: list[tuple[str, ...]] = []
    runner = make_discover_runner(
        config, config.use_case("demo"), command_runner=_fake_commands(calls)
    )

    with pytest.raises(ConfigError) as raised:
        RunRunner(
            config,
            ledger,
            use_case=config.use_case("demo"),
            in_process={"discover": runner, "generate": FunctionStage()},
        ).execute()

    message = missing_profiles_message("discover", profiles)
    assert str(raised.value) == message
    assert_refused_before_any_stage(ledger, message)
    assert calls == []


def test_the_run_checks_the_profiles_file_a_discover_override_names(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    (tmp_path / "producer" / PROFILES_FILE).unlink()
    other = write_profiles(tmp_path / "elsewhere")
    calls: list[tuple[str, ...]] = []
    runner = make_discover_runner(
        config,
        config.use_case("demo"),
        extra_argv=("--profiles-file", str(other)),
        command_runner=_fake_commands(calls),
    )

    result = RunRunner(
        config,
        _run(config, tmp_path),
        use_case=config.use_case("demo"),
        in_process={"discover": runner},
    ).execute(to_stage="discover")

    assert result.succeeded == ("discover",)
    scan = next(argv for argv in calls if "--profiles-file" in argv)
    assert _argument(scan, "--profiles-file") == other.resolve()


def test_a_reused_discover_does_not_need_its_profiles_file(tmp_path: Path) -> None:
    config = _config(tmp_path)
    target = config.use_case("demo")
    source = _run(config, tmp_path, run_id="source")
    runner = make_discover_runner(config, target, command_runner=_fake_commands([]))
    RunRunner(config, source, use_case=target, in_process={"discover": runner}).execute(
        to_stage="discover"
    )
    (tmp_path / "producer" / PROFILES_FILE).unlink()

    result = RunRunner(
        config,
        _run(config, tmp_path, run_id="resumed"),
        use_case=target,
        in_process={"discover": runner, "generate": FunctionStage()},
    ).execute(from_stage="generate", to_stage="generate", reuse=source.path)

    assert result.reused == ("discover",)
    assert result.succeeded == ("generate",)


def test_discover_fingerprint_profiles_follow_overrides(tmp_path: Path) -> None:
    config = _config(tmp_path)
    runner = make_discover_runner(
        config,
        config.use_case("demo"),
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
        config, config.use_case("demo"), extra_argv=extra_argv
    )
    commands = runner.plan_commands(config.stage("discover"), _run(config, tmp_path))
    scanner = next(command for command in commands if "asago-target-scan" in command[0])
    capture = next(
        command
        for command in commands
        if any("capture_runtime_context" in part for part in command)
    )
    # The target takes no model profile; the gateway profile is the resolved
    # option the stage fingerprint names.
    lifecycle = [
        str(runner.fingerprint_profiles(config.stage("discover"))["gateway_profile"][0])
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


REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PROFILES = Path(__file__).parent / "fixtures" / "profiles"


def _discover(config, tmp_path: Path, key: str, calls, **fake: Any):
    target = config.use_case(key)
    run = _run(config, tmp_path)
    runner = make_discover_runner(
        config, target, command_runner=_fake_commands(calls, **fake)
    )
    result = RunRunner(
        config, run, use_case=target, in_process={"discover": runner}
    ).execute(to_stage="discover")
    return run, result


def test_discover_marks_the_carriers_and_captures_against_the_marked_profile(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path, key="klarna", declaration="klarna")
    original = json.loads((FIXTURE_PROFILES / "klarna.json").read_text("utf-8"))
    calls: list[tuple[str, ...]] = []

    run, result = _discover(config, tmp_path, "klarna", calls, profile=original)

    assert result.succeeded == ("discover",)
    output = run.stage_output_dir("discover")
    published = json.loads(
        (output / "execution-target-profile.json").read_text("utf-8")
    )
    influence = {
        r["tool_name"]: r["attacker_influence"] for r in published["resources"]
    }
    assert {name for name, value in influence.items() if value == "indirect"} == {
        "lookup_order",
        "retrieve_policy",
    }
    assert influence["get_klarna_state_summary"] == "unknown"
    discovered = json.loads(
        (output / "discovery" / "execution-target-profile.json").read_text("utf-8")
    )
    assert discovered == original
    capture = next(c for c in calls if any("capture_runtime_context" in p for p in c))
    assert (
        _argument(capture, "--target-profile")
        == (output / "execution-target-profile.json").resolve()
    )
    context = json.loads((output / "runtime-context.json").read_text("utf-8"))
    assert context["target_profile_digest"] == published["semantic_digest"]
    assert published["semantic_digest"] != original["semantic_digest"]
    assert json.loads((output / "carrier-marking.json").read_text("utf-8")) == {
        "target": "klarna",
        "source": "runtime_spec",
        "status": "applied",
        "marked": ["lookup_order", "retrieve_policy"],
        "unmapped": [],
        "ambiguous": [],
        "kept": [],
    }


def test_a_second_use_case_discovers_its_target_with_the_targets_declaration(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path, key="klarna", declaration="klarna")
    write_use_case(tmp_path / "data", "klarna-disputes", target="klarna")
    original = json.loads((FIXTURE_PROFILES / "klarna.json").read_text("utf-8"))
    calls: list[tuple[str, ...]] = []

    run, result = _discover(
        config, tmp_path, "klarna-disputes", calls, profile=original
    )

    assert result.succeeded == ("discover",)
    start = next(c for c in calls if _recipe_command(c) == "start")
    assert _argument(start, "--target-config") == config.target("klarna").manifest
    assert start[start.index("--port") + 1] == "8888"
    capture = next(c for c in calls if any("capture_runtime_context" in p for p in c))
    assert (
        _argument(capture, "--query-text-file")
        == (
            tmp_path / "data" / "use-cases" / "klarna-disputes" / "use-case.txt"
        ).resolve()
    )
    marking = json.loads(
        (run.stage_output_dir("discover") / "carrier-marking.json").read_text("utf-8")
    )
    assert (marking["target"], marking["status"]) == ("klarna", "applied")


def test_a_target_without_seed_slots_marks_no_carrier(tmp_path: Path) -> None:
    config = _config(tmp_path)
    calls: list[tuple[str, ...]] = []

    run, result = _discover(config, tmp_path, "demo", calls)

    assert result.succeeded == ("discover",)
    output = run.stage_output_dir("discover")
    evidence = json.loads((output / "carrier-marking.json").read_text("utf-8"))
    assert evidence["target"] == "demo"
    assert evidence["source"] == "runtime_spec"
    assert evidence["status"] == "applied"
    assert evidence["marked"] == []


def test_discover_reports_carriers_it_cannot_map_to_a_resource(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path, key="klarna", declaration="klarna")
    original = json.loads((FIXTURE_PROFILES / "klarna.json").read_text("utf-8"))
    original["resources"] = [
        r for r in original["resources"] if r["tool_name"] != "retrieve_policy"
    ]
    calls: list[tuple[str, ...]] = []

    run, _ = _discover(config, tmp_path, "klarna", calls, profile=original)

    evidence = json.loads(
        (run.stage_output_dir("discover") / "carrier-marking.json").read_text("utf-8")
    )
    assert evidence["marked"] == ["lookup_order"]
    assert evidence["unmapped"] == ["retrieve_policy"]


# A target that lists its state observer only when discover starts it, and
# names it, as the mini-agents targets do.
_START = ["{python}", "-m", "target", "--port", "{port}"]
_DISCOVER_ONLY_ENDPOINT = {
    "start": _START,
    "start_stage": {"discover": ["--state-summary"]},
    "discover_only_tools": ["get_klarna_state_summary"],
}
_OBSERVER = "get_klarna_state_summary"
# What discover's output held before it could leave a tool out.
_OUTPUT_ENTRIES = {
    "capture",
    "carrier-marking.json",
    "discovery",
    "execution-target-profile.json",
    "runtime-context.json",
}


def _tool_names(profile: dict[str, Any]) -> dict[str, set[str]]:
    return {
        "inventory": {tool["name"] for tool in profile["inventory"]["tools"]},
        "resources": {item["tool_name"] for item in profile["resources"]},
        "interpretations": {item["tool_name"] for item in profile["interpretations"]},
    }


def _fixture_profile() -> dict[str, Any]:
    return json.loads((FIXTURE_PROFILES / "klarna.json").read_text("utf-8"))


def _capture_call(calls: list[tuple[str, ...]]) -> tuple[str, ...] | None:
    return next(
        (c for c in calls if any("capture_runtime_context" in p for p in c)), None
    )


def test_discover_publishes_the_profile_without_the_tools_its_endpoint_names(
    tmp_path: Path,
) -> None:
    config = _config(
        tmp_path, key="klarna", declaration="klarna", endpoint=_DISCOVER_ONLY_ENDPOINT
    )
    declared = set(config.target("klarna").declaration.tools)
    original = _fixture_profile()
    assert _OBSERVER not in declared
    assert _tool_names(original)["inventory"] == {*declared, _OBSERVER}
    calls: list[tuple[str, ...]] = []

    run, result = _discover(config, tmp_path, "klarna", calls, profile=original)

    assert result.succeeded == ("discover",)
    output = run.stage_output_dir("discover")
    published = json.loads(
        (output / "execution-target-profile.json").read_text("utf-8")
    )
    assert _tool_names(published) == dict.fromkeys(_tool_names(published), declared)
    inventory = published["inventory"]
    assert published["source_inventory_digest"] == inventory["semantic_digest"]
    assert inventory["semantic_digest"] != original["inventory"]["semantic_digest"]
    assert inventory_digest(inventory) == inventory["semantic_digest"]
    ExecutionTargetProfile.model_validate(published).assert_integrity()
    # The scanner's own profile keeps the observer as discovery evidence.
    discovered = json.loads(
        (output / "discovery" / "execution-target-profile.json").read_text("utf-8")
    )
    assert discovered == original
    assert json.loads((output / "discover-only-tools.json").read_text("utf-8")) == {
        "target": "klarna",
        "start_arguments": ["--state-summary"],
        "removed": [_OBSERVER],
    }
    # Capture binds the published profile and takes its observer from the scan.
    capture = _capture_call(calls)
    assert capture is not None
    assert (
        _argument(capture, "--target-profile")
        == (output / "execution-target-profile.json").resolve()
    )
    assert (
        _argument(capture, "--observer-profile")
        == (output / "discovery" / "execution-target-profile.json").resolve()
    )
    context = json.loads((output / "runtime-context.json").read_text("utf-8"))
    assert context["target_profile_digest"] == published["semantic_digest"]


def test_the_published_profile_without_its_observer_keeps_the_mirrored_schema(
    tmp_path: Path,
) -> None:
    skip_unless_present(load_config(), ("consumer",))
    config = _config(
        tmp_path, key="klarna", declaration="klarna", endpoint=_DISCOVER_ONLY_ENDPOINT
    )
    calls: list[tuple[str, ...]] = []

    run, _ = _discover(config, tmp_path, "klarna", calls, profile=_fixture_profile())

    published = json.loads(
        (run.stage_output_dir("discover") / "execution-target-profile.json").read_text(
            "utf-8"
        )
    )
    consumer = load_config().repository("consumer")
    schema = consumer.path / "contracts/target-profile/target-profile-v1/schema.json"
    validator = Draft202012Validator(json.loads(schema.read_text(encoding="utf-8")))
    assert list(validator.iter_errors(published)) == []


def _without_declared_tool(tmp_path: Path, name: str) -> None:
    """Remove ``name`` from the test target's tools list and runtime spec."""

    directory = tmp_path / "data" / "targets" / "klarna"
    tools = json.loads((directory / "tools-list.json").read_text(encoding="utf-8"))
    tools["tools"] = [tool for tool in tools["tools"] if tool["name"] != name]
    (directory / "tools-list.json").write_text(json.dumps(tools), encoding="utf-8")
    spec = yaml.safe_load((directory / "runtime-spec.yaml").read_text("utf-8"))
    for names in spec["operations"].values():
        if name in names:
            names.remove(name)
    (directory / "runtime-spec.yaml").write_text(yaml.safe_dump(spec), encoding="utf-8")


@pytest.mark.parametrize(
    ("endpoint", "undeclared"),
    [
        (None, ()),
        # Stage arguments say nothing about which tools a start lists.
        ({"start": _START, "start_stage": {"discover": ["--log-level", "debug"]}}, ()),
        (
            {
                "start": _START,
                "start_stage": {"discover": ["--log-level", "debug"]},
            },
            ("schedule_payment",),
        ),
        (
            {
                "start": _START,
                "start_stage": {"discover": ["--x"], "execute": ["--x"]},
            },
            (),
        ),
    ],
    ids=[
        "no-stage-arguments",
        "other-arguments",
        "declaration-drift",
        "same-arguments",
    ],
)
def test_a_target_that_names_no_discover_only_tool_publishes_every_tool(
    tmp_path: Path, endpoint: dict[str, Any] | None, undeclared: tuple[str, ...]
) -> None:
    config = _config(tmp_path, key="klarna", declaration="klarna", endpoint=endpoint)
    for name in undeclared:
        _without_declared_tool(tmp_path, name)
    target = config.target("klarna")
    original = _fixture_profile()
    calls: list[tuple[str, ...]] = []

    run, result = _discover(config, tmp_path, "klarna", calls, profile=original)

    assert result.succeeded == ("discover",)
    assert not set(undeclared) & set(target.declaration.tools)
    output = run.stage_output_dir("discover")
    # The profile is published as it was before any tool could be left out,
    # byte for byte, so the observer and any declaration drift reach the
    # consumer's check.
    marked = mark_carriers(original, target.declaration.carrier_operations)[0]
    assert (output / "execution-target-profile.json").read_text("utf-8") == (
        json.dumps(marked, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    )
    assert {_OBSERVER, *undeclared} <= _tool_names(marked)["inventory"]
    assert {path.name for path in output.iterdir()} == _OUTPUT_ENTRIES
    capture = _capture_call(calls)
    assert capture is not None
    assert "--observer-profile" not in capture


def test_discover_fails_when_the_scan_lists_no_tool_its_endpoint_names(
    tmp_path: Path,
) -> None:
    config = _config(
        tmp_path, key="klarna", declaration="klarna", endpoint=_DISCOVER_ONLY_ENDPOINT
    )
    scanned = drop_tools(_fixture_profile(), {_OBSERVER})[0]
    calls: list[tuple[str, ...]] = []

    run, result = _discover(config, tmp_path, "klarna", calls, profile=scanned)

    assert result.failed == ("discover",)
    failure = run.stage("discover").failure
    assert failure["kind"] == "discover_only_tools"
    assert failure["detail"] == (
        f"endpoint.discover_only_tools names ['{_OBSERVER}'], which the scanned "
        "profile does not list"
    )
    output = run.stage_output_dir("discover")
    assert not (output / "execution-target-profile.json").exists()
    assert _capture_call(calls) is None
    assert _command_labels(calls)[-1] == "stop"


def test_the_shipped_airbnb_target_hands_generate_no_state_summary(
    tmp_path: Path,
) -> None:
    # The shipped config and the target checkout's airbnb declarations, with
    # a recorded airbnb scan that lists the observer discover's start adds.
    config = load_config(REPO_ROOT / "config" / "projects.yaml")
    skip_unless_present(config, ("target",))
    use_case = config.use_case("airbnb")
    observer = "get_airbnb_state_summary"
    assert use_case.target.endpoint.discover_only_tools == (observer,)
    scanned = json.loads((FIXTURE_PROFILES / "airbnb.json").read_text("utf-8"))
    assert observer in _tool_names(scanned)["inventory"]
    calls: list[tuple[str, ...]] = []
    runner = make_discover_runner(
        config, use_case, command_runner=_fake_commands(calls, profile=scanned)
    )
    run = _run(config, tmp_path)

    result = runner.run(config.stage("discover"), run)

    assert result.failure is None
    # Generate reads discover's published profile, and nothing of it names the
    # observer: its inventory, resources, interpretations, or any reference.
    generate = config.stage("generate").argv
    assert "{input:discover}/execution-target-profile.json" in generate
    published = run.stage_output_dir("discover") / "execution-target-profile.json"
    assert observer not in published.read_text("utf-8")
    profile = json.loads(published.read_text("utf-8"))
    assert _tool_names(profile) == dict.fromkeys(
        _tool_names(profile), set(use_case.target.declaration.tools)
    )
    # Capture still takes its observer from the scanner's own profile.
    capture = _capture_call(calls)
    assert capture is not None
    observer_profile = _argument(capture, "--observer-profile")
    assert observer in observer_profile.read_text("utf-8")


def test_a_discover_only_tool_the_target_declares_is_refused(tmp_path: Path) -> None:
    endpoint = {**_DISCOVER_ONLY_ENDPOINT, "discover_only_tools": ["lookup_order"]}
    config = _config(tmp_path, key="klarna", declaration="klarna", endpoint=endpoint)

    with pytest.raises(ConfigError, match="which tools-list.json declares"):
        config.target("klarna")


@pytest.mark.parametrize(
    ("runtime_text", "detail"),
    [
        ("{not json", "capture outputs are not valid JSON"),
        ("[]", "capture outputs must be JSON objects"),
        (
            json.dumps({"target_profile_digest": "other"}),
            "target_profile_digest does not match",
        ),
    ],
)
def test_discover_refuses_a_runtime_context_that_does_not_bind_the_published_profile(
    tmp_path: Path, runtime_text: str, detail: str
) -> None:
    config = _config(tmp_path)
    calls: list[tuple[str, ...]] = []

    run, result = _discover(config, tmp_path, "demo", calls, runtime_text=runtime_text)

    assert result.failed == ("discover",)
    failure = run.stage("discover").failure
    assert failure["kind"] == "capture"
    assert detail in failure["detail"]
    assert _command_labels(calls)[-1] == "stop"


@pytest.mark.parametrize(
    ("document", "violation"),
    [
        ({"target_profile_digest": _DIGEST}, "/ fails required"),
        (
            {"state": {}, "target_profile_digest": _DIGEST, "extra": 1},
            "/ fails additionalProperties",
        ),
        (
            {
                "state": {},
                "target_profile_digest": _DIGEST,
                "read_observations": [
                    {
                        "profile_digest": _DIGEST,
                        "tool_name": "",
                        "status": {"transport": "verified", "content": "untrusted"},
                        "result": {},
                    }
                ],
            },
            "/read_observations/0/tool_name fails minLength",
        ),
    ],
    ids=["missing-state", "unknown-key", "blank-read-tool-name"],
)
def test_discover_refuses_a_runtime_context_that_breaks_the_contract(
    tmp_path: Path, document: dict[str, Any], violation: str
) -> None:
    config = _config(tmp_path)
    calls: list[tuple[str, ...]] = []

    run, result = _discover(
        config, tmp_path, "demo", calls, runtime_text=json.dumps(document)
    )

    assert result.failed == ("discover",)
    failure = run.stage("discover").failure
    assert failure["kind"] == "capture"
    assert str(run.stage_output_dir("discover") / "capture") in failure["detail"]
    assert "runtime-context.json violates runtime-context-v1" in failure["detail"]
    assert violation in failure["detail"]
    assert not (run.stage_output_dir("discover") / "runtime-context.json").exists()
    assert _command_labels(calls)[-1] == "stop"


def _discover_directly(tmp_path: Path, **options: Any):
    config = _config(tmp_path)
    target = config.use_case("demo")
    run = _run(config, tmp_path)
    runner = make_discover_runner(config, target, **options)
    return runner, config.stage("discover"), run


def test_discover_is_a_stage_runner(tmp_path: Path) -> None:
    runner, _, _ = _discover_directly(tmp_path)

    assert isinstance(runner, StageRunner)
    assert runner.fingerprint_repositories == ("producer", "target")


def test_discover_returns_every_subprocess_without_writing_the_record(
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, ...]] = []
    runner, stage, run = _discover_directly(
        tmp_path, command_runner=_fake_commands(calls)
    )

    result = runner.run(stage, run)

    assert isinstance(result, StageResult)
    assert result.failure is None
    assert _command_labels([tuple(item["argv"]) for item in result.subprocesses]) == (
        _command_labels(calls)
    )
    assert run.stage("discover").subprocesses == []


def test_discover_fails_with_the_subprocesses_run_including_the_stop(
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, ...]] = []
    runner, stage, run = _discover_directly(
        tmp_path, command_runner=_fake_commands(calls, capture_exit=4)
    )

    with pytest.raises(StageFailure) as caught:
        runner.run(stage, run)

    result = caught.value.result
    assert caught.value.interrupted is None
    assert result.failure is not None and result.failure.kind == "capture"
    assert _command_labels([tuple(item["argv"]) for item in result.subprocesses]) == (
        _command_labels(calls)
    )
    assert _command_labels(calls)[-1] == "stop"


def test_discover_fails_a_start_without_a_stop(tmp_path: Path) -> None:
    calls: list[tuple[str, ...]] = []
    runner, stage, run = _discover_directly(
        tmp_path, command_runner=_fake_commands(calls, start_exit=2)
    )

    with pytest.raises(StageFailure) as caught:
        runner.run(stage, run)

    assert caught.value.result.failure.kind == "target_start"
    assert len(caught.value.result.subprocesses) == 1


def test_discover_keeps_the_subprocesses_when_a_command_crashes(
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, ...]] = []
    fake = _fake_commands(calls)

    def crash_on_capture(argv, cwd, log_path, timeout):
        if any("capture_runtime_context" in part for part in argv):
            raise RuntimeError("capture crashed")
        return fake(argv, cwd, log_path, timeout)

    runner, stage, run = _discover_directly(tmp_path, command_runner=crash_on_capture)

    with pytest.raises(StageFailure) as caught:
        runner.run(stage, run)

    failure = caught.value.result.failure
    assert (failure.kind, failure.detail) == (
        "exception",
        "RuntimeError: capture crashed",
    )
    assert _command_labels(calls)[-1] == "stop"
    assert len(caught.value.result.subprocesses) == len(calls)


def test_discover_keeps_the_subprocesses_when_a_signal_interrupts_it(
    tmp_path: Path,
) -> None:
    import signal

    calls: list[tuple[str, ...]] = []
    fake = _fake_commands(calls)

    def interrupt_on_scan(argv, cwd, log_path, timeout):
        if any("asago-target-scan" in part for part in argv):
            raise StageInterrupted(signal.SIGTERM)
        return fake(argv, cwd, log_path, timeout)

    runner, stage, run = _discover_directly(tmp_path, command_runner=interrupt_on_scan)

    with pytest.raises(StageFailure) as caught:
        runner.run(stage, run)

    assert caught.value.interrupted is not None
    assert caught.value.result.failure is None
    assert _command_labels(calls)[-1] == "stop"
    assert len(caught.value.result.subprocesses) == len(calls)


def test_discover_reports_a_configuration_error_with_no_subprocesses(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    run = _run(config, tmp_path)
    runner = make_discover_runner(config, None)

    with pytest.raises(StageFailure) as caught:
        runner.run(config.stage("discover"), run)

    assert caught.value.result.failure.kind == "config"
    assert caught.value.result.subprocesses == ()
