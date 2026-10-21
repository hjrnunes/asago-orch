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
from stage_doubles import FunctionStage
from use_case_fixtures import write_use_case, write_use_case_with_target

from asago_orch.config import ConfigError, load_config
from asago_orch.run import RunRunner
from asago_orch.run.discover import make_discover_runner
from asago_orch.run.interrupt import StageInterrupted
from asago_orch.run.stage_runner import StageFailure, StageResult, StageRunner

# The demo test target is not in the operator's safe-port allowlist.
pytestmark = pytest.mark.usefixtures("allowlist_demo_target")

_DIGEST = "d" * 64


def _config(
    tmp_path: Path,
    *,
    port: int = 8888,
    key: str = "demo",
    contracts: list[dict[str, Any]] | None = None,
):
    repo = tmp_path / "repo"
    producer = tmp_path / "producer"
    consumer = tmp_path / "consumer"
    target_repo = tmp_path / "target"
    for path in (repo, producer, consumer, target_repo):
        path.mkdir(exist_ok=True)
    write_use_case_with_target(tmp_path / "data", key, port=port)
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
    assert _command_labels(calls) == ["start-safe"]
    recorded = [tuple(item["argv"]) for item in run.stage("discover").subprocesses]
    assert _command_labels(recorded) == ["start-safe"]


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
    runner = make_discover_runner(config, config.use_case("demo"))

    profiles = runner.fingerprint_profiles(stage)

    path = tmp_path / "producer" / "config" / "model-profiles.yaml"
    assert profiles == {
        "discovery_profile": ("configured-default", path),
        "capture_query_profile": ("configured-default", path),
        "gateway_profile": ("configured-default", path),
    }


def test_discover_rejects_a_non_safe_port(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="must use safe MCP port"):
        _config(tmp_path, port=8890).use_case("demo")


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


REPO_ROOT = Path(__file__).resolve().parents[1]
FIXTURE_PROFILES = Path(__file__).parent / "fixtures" / "profiles"


def _manifest_contract(tmp_path: Path, *, text: str | None = None) -> list[dict]:
    """Return a target-manifest contract whose orch mirror sits in ``tmp_path``."""

    mirror = tmp_path / "repo" / "contracts" / "target-manifest"
    mirror.mkdir(parents=True)
    if text is None:
        text = (REPO_ROOT / "contracts/target-manifest/tool-manifest.json").read_text(
            encoding="utf-8"
        )
    (mirror / "tool-manifest.json").write_text(text, encoding="utf-8")
    return [
        {
            "id": "target-manifest",
            "authority": {"repository": "target", "root": "."},
            "mirror": {
                "repository": "orch",
                "root": "contracts/target-manifest",
                "lock": "contracts/target-manifest/CONTRACT.lock",
            },
        }
    ]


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
    contracts = _manifest_contract(tmp_path)
    config = _config(tmp_path, key="klarna", contracts=contracts)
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
        "status": "applied",
        "marked": ["lookup_order", "retrieve_policy"],
        "unmapped": [],
        "ambiguous": [],
        "kept": [],
    }


def test_a_second_use_case_discovers_its_target_with_the_targets_manifest_entry(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path, key="klarna", contracts=_manifest_contract(tmp_path))
    write_use_case(tmp_path / "data", "klarna-disputes", target="klarna")
    original = json.loads((FIXTURE_PROFILES / "klarna.json").read_text("utf-8"))
    calls: list[tuple[str, ...]] = []

    run, result = _discover(
        config, tmp_path, "klarna-disputes", calls, profile=original
    )

    assert result.succeeded == ("discover",)
    start = next(c for c in calls if "start-safe" in c)
    assert start[start.index("--domain") + 1] == "klarna"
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


def test_discover_without_a_manifest_contract_publishes_the_profile_unchanged(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    calls: list[tuple[str, ...]] = []

    run, result = _discover(config, tmp_path, "demo", calls)

    assert result.succeeded == ("discover",)
    output = run.stage_output_dir("discover")
    assert (output / "execution-target-profile.json").read_bytes() == (
        output / "discovery" / "execution-target-profile.json"
    ).read_bytes()
    assert not (output / "carrier-marking.json").exists()


def test_discover_leaves_a_bundle_the_manifest_does_not_cover_unchanged(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path, contracts=_manifest_contract(tmp_path))
    calls: list[tuple[str, ...]] = []

    run, result = _discover(config, tmp_path, "demo", calls)

    assert result.succeeded == ("discover",)
    output = run.stage_output_dir("discover")
    assert (output / "execution-target-profile.json").read_bytes() == (
        output / "discovery" / "execution-target-profile.json"
    ).read_bytes()
    assert json.loads((output / "carrier-marking.json").read_text("utf-8")) == {
        "target": "demo",
        "status": "no_manifest_entry",
    }


def test_discover_stops_the_target_when_the_manifest_cannot_be_read(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path, contracts=_manifest_contract(tmp_path, text="{broken"))
    calls: list[tuple[str, ...]] = []

    run, result = _discover(config, tmp_path, "demo", calls)

    assert result.failed == ("discover",)
    failure = run.stage("discover").failure
    assert failure["kind"] == "carrier_marking"
    assert "not valid JSON" in failure["detail"]
    assert _command_labels(calls) == ["start-safe", "verify-safe", "mcp", "stop-safe"]


def test_discover_reports_carriers_it_cannot_map_to_a_resource(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path, key="klarna", contracts=_manifest_contract(tmp_path))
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
    assert _command_labels(calls)[-1] == "stop-safe"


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
    assert _command_labels(calls)[-1] == "stop-safe"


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
    assert _command_labels(calls)[-1] == "stop-safe"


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
    assert _command_labels(calls)[-1] == "stop-safe"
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
    assert _command_labels(calls)[-1] == "stop-safe"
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
