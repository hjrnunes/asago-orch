"""Tests for the command line surface.

These tests cover argument parsing and the flag wiring. They never run a stage.
"""

from __future__ import annotations

import hashlib
import json
import shutil
import signal
import sys
from pathlib import Path

import pytest
import yaml
from config_keys import CONFIG_KEYS
from repository_presence import skip_unless_present
from use_case_fixtures import write_target, write_use_case

import asago_orch.__main__ as cli
from asago_orch.__main__ import (
    _extra_argv,
    build_parser,
    command_doctor,
    command_pins,
    command_plan,
    command_run,
    default_registry,
    main,
    parse_stage_args,
)
from asago_orch.config import ConfigError, load_config
from asago_orch.run import abandoned
from asago_orch.run.interrupt import StageInterrupted
from asago_orch.run.runner import RunRunner, StageOutcome
from asago_orch.run.stage_runner import StageRunner

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def config():
    return load_config(REPO_ROOT / "config" / "projects.yaml")


def _contract_config(tmp_path: Path) -> Path:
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
    (producer / "CONTRACT.lock").write_text(
        json.dumps({"files": {"contract.json": digest}}),
        encoding="utf-8",
    )
    (consumer / "CONTRACT.lock").write_text(
        json.dumps({"files": {"contract.json": digest}}),
        encoding="utf-8",
    )
    document = {
        "version": 1,
        **CONFIG_KEYS,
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
                    "root": ".",
                    "lock": "CONTRACT.lock",
                },
                "mirror": {
                    "repository": "consumer",
                    "root": ".",
                    "lock": "CONTRACT.lock",
                },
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
    assert "asago_orch.qualification.oracle_test_detector" in output
    assert "note: probes each matched author package's oracle checks" in output


def test_the_default_registry_holds_the_hub_owned_in_process_stages(config) -> None:
    registry = default_registry(config, None, extra_argv={})

    assert sorted(registry) == [
        "adapt",
        "analyse",
        "discover",
        "evaluate",
        "execute",
        "score",
    ]
    assert all(isinstance(runner, StageRunner) for runner in registry.values())


def test_the_default_registry_hands_the_adapt_stage_the_selected_tools(config) -> None:
    registry = default_registry(
        config, None, extra_argv={"adapt": ["--a"]}, tools=("garak",)
    )

    assert registry["adapt"].tools == ("garak",)
    assert registry["adapt"].extra_argv == ["--a"]


def test_the_default_registry_passes_each_stage_its_arguments_and_the_timeout(
    config,
) -> None:
    registry = default_registry(
        config,
        None,
        extra_argv={"discover": ["--a"], "execute": ["--b"], "score": ["--c"]},
        stage_timeout=7.5,
    )

    assert registry["discover"].extra_argv == ["--a"]
    assert registry["discover"].timeout == 7.5
    assert registry["execute"].extra_argv == ["--b"]
    assert registry["score"].extra_argv == ["--c"]


def test_the_default_registry_is_empty_for_a_config_without_hub_stages(
    tmp_path: Path,
) -> None:
    config = load_config(_contract_config(tmp_path))

    assert default_registry(config, None, extra_argv={}) == {}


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


def test_doctor_prints_the_effective_free_port_range(
    tmp_path: Path, capsys, monkeypatch
) -> None:
    monkeypatch.setenv("ASAGO_ORCH_FREE_PORT_RANGE", "18300-18399")
    config_path = _contract_config(tmp_path)
    args = build_parser().parse_args(["doctor", "--config", str(config_path)])

    assert command_doctor(args) == 0

    assert "free ports: 18300-18399" in capsys.readouterr().out


def test_a_malformed_free_port_range_stops_the_cli(tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("ASAGO_ORCH_FREE_PORT_RANGE", "abc")
    config_path = _contract_config(tmp_path)
    args = build_parser().parse_args(["doctor", "--config", str(config_path)])

    with pytest.raises(SystemExit) as raised:
        command_doctor(args)

    assert "ASAGO_ORCH_FREE_PORT_RANGE" in str(raised.value)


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
    assert document["use_case"]["id"] == "airbnb"
    assert document["use_case"]["files"]["airbnb/qualification-facts.yaml"]["sha256"]
    assert document["target"]["id"] == "airbnb"
    # Each input is listed under the root that holds it.
    assert set(document["target"]["files"]) == {
        "airbnb/target.yaml",
        "airbnb/runtime-contract.json",
        "shared/risk-extraction-amadeus.json",
        "shared/risk-to-llm.sssom.tsv",
    }
    # The target checkout may carry value facts beside the two.
    assert set(document["target"]["declarations"]["files"]) - {"value-facts.json"} == {
        "tools-list.json",
        "runtime-spec.yaml",
    }


def test_pins_prints_json_without_writing_a_lock(config, capsys) -> None:
    skip_unless_present(config, ("producer",))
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
            "gemma4-oc-65k",
        ],
        "analyse": ["--profile", "luna"],
        "generate": ["--profile", "luna"],
        "author": ["--profile", "luna", "--review-model-profile", "luna"],
    }


def test_profile_override_reaches_only_stages_with_profile_flags(
    tmp_path: Path,
) -> None:
    document = yaml.safe_load((REPO_ROOT / "config" / "projects.yaml").read_text())
    for stage in document["stages"]:
        if stage["id"] != "generate":
            stage.pop("profile_flags", None)
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document))
    args = build_parser().parse_args(
        ["plan", "--profile", "luna", "--stage-arg", "author=--extra"]
    )

    assert _extra_argv(args, load_config(path, {})) == {
        "generate": ["--profile", "luna"],
        "author": ["--extra"],
    }


@pytest.mark.parametrize("command", ["plan", "run"])
def test_profile_help_names_the_stages_that_keep_their_profiles(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args([command, "--help"])
    help_text = " ".join(capsys.readouterr().out.split())

    assert "Execute and score keep their configured profiles" in help_text


GOLD_TEXT = "\n".join(
    f"line {index} of the gold answer about refunds and approvals"
    for index in range(30)
)


def _bundle_config(
    tmp_path: Path,
    *,
    leak: bool = False,
    tools: bool = False,
    exposed: tuple[str, ...] = ("get_item", "set_item"),
) -> Path:
    """Write a contract config with one use case, a gold set, and a tool.

    The target's tools list names ``exposed``, the target repository ships the
    same declaration files, and the target classifies ``get_item`` as read-only
    and ``set_item`` as mutating.
    """

    config_path = _contract_config(tmp_path)
    document = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    data = tmp_path / "data"
    write_use_case(
        data, "demo", target="demo", contents={"use_case": GOLD_TEXT} if leak else None
    )
    manifest = write_target(data, "demo", tools=exposed)
    shipped = tmp_path / "target" / "src/mini_agents/declarations/demo/safe"
    shipped.mkdir(parents=True)
    for name in ("tools-list.json", "runtime-spec.yaml"):
        shutil.copy2(manifest.parent / name, shipped / name)
    gold = tmp_path / "data" / "gold" / "demo"
    gold.mkdir(parents=True)
    (gold / "gold-cases.yaml").write_text(GOLD_TEXT, encoding="utf-8")
    document["gold_dir"] = "data/gold"
    document["gold_guard"] = {"answers": ["*/gold-cases.yaml"]}
    document["targets"] = {"root": "data/targets"}
    if tools:
        document["tools"] = {
            "garak": {
                "repository": "https://example.invalid/garak.git",
                "revision": "0" * 40,
                "checkout": str(tmp_path / "absent-checkout"),
                "checkout_env": "ASAGO_ORCH_TEST_UNSET_CHECKOUT",
                "interpreter": str(tmp_path / "absent" / "python"),
                "interpreter_env": "ASAGO_ORCH_TEST_UNSET_PYTHON",
            }
        }
    config_path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return config_path


def _doctor(config_path: Path, tmp_path: Path, *extra: str) -> int:
    args = build_parser().parse_args(
        [
            "doctor",
            "--config",
            str(config_path),
            "--runs-dir",
            str(tmp_path / "runs"),
            *extra,
        ]
    )
    return command_doctor(args)


@pytest.mark.parametrize("flag", ["--use-case", "--target"])
def test_doctor_checks_the_selected_use_case(tmp_path: Path, capsys, flag: str) -> None:
    config_path = _bundle_config(tmp_path)

    assert _doctor(config_path, tmp_path, flag, "demo") == 0

    output = capsys.readouterr().out
    assert "use-case inputs: demo (9 files)" in output
    assert "gold guard: clean (1 answer files checked)" in output
    assert "target operations: demo 2 exposed (1 read-only, 1 mutating)" in output


def test_doctor_names_an_exposed_operation_that_no_list_classifies(
    tmp_path: Path, capsys
) -> None:
    config_path = _bundle_config(tmp_path, exposed=("get_item", "set_item", "wipe"))

    assert _doctor(config_path, tmp_path, "--target", "demo") == 1

    output = capsys.readouterr().out
    assert (
        "target 'demo': operation 'wipe' is exposed but listed in neither "
        "read_only_operations nor mutating_operations"
    ) in output


def test_doctor_names_a_listed_operation_the_target_does_not_expose(
    tmp_path: Path, capsys
) -> None:
    config_path = _bundle_config(tmp_path, exposed=("set_item",))

    assert _doctor(config_path, tmp_path) == 1

    output = capsys.readouterr().out
    assert (
        "target 'demo': read_only_operations lists 'get_item', "
        "which the target does not expose"
    ) in output


def test_doctor_reports_an_unknown_use_case(tmp_path: Path, capsys) -> None:
    config_path = _bundle_config(tmp_path)

    assert _doctor(config_path, tmp_path, "--target", "nope") == 1

    output = capsys.readouterr().out
    assert "use case 'nope' is missing" in output
    assert "use-case inputs:" not in output
    assert "target operations:" not in output


def test_doctor_reports_a_use_case_that_does_not_load(tmp_path: Path, capsys) -> None:
    config_path = _bundle_config(tmp_path)
    write_use_case(tmp_path / "data", "orphan", target="absent")

    assert _doctor(config_path, tmp_path) == 1

    assert "use case 'orphan': target 'absent' is missing" in capsys.readouterr().out


def test_doctor_scans_every_use_case_and_target_for_gold_text(
    tmp_path: Path, capsys
) -> None:
    config_path = _bundle_config(tmp_path, leak=True)

    assert _doctor(config_path, tmp_path) == 1

    output = capsys.readouterr().out
    assert "use-case inputs: all (9 files)" in output
    assert "gold guard: 2 match(es)" in output
    assert "gold guard raw_sha256 match" in output
    assert "use-case.txt matches corpus file demo/gold-cases.yaml" in output


def test_doctor_warns_about_missing_tools_and_abandoned_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    monkeypatch.setattr(abandoned, "list_processes", lambda: [])
    config_path = _bundle_config(tmp_path, tools=True)
    stage = tmp_path / "runs" / "run-dead" / "stages" / "generate" / "stage.json"
    stage.parent.mkdir(parents=True)
    stage.write_text(json.dumps({"id": "generate", "status": "running"}))

    assert _doctor(config_path, tmp_path) == 0

    output = capsys.readouterr().out
    assert "tool garak      000000000000… MISSING" in output
    assert "abandoned stage records: 1 (left unchanged)" in output
    assert "run-dead/generate running, no live orch process" in output
    assert "2 warning(s):" in output
    assert "setup-garak.sh" in output
    assert "1 stage record(s) say running with no live orch process" in output
    assert output.rstrip().endswith("environment ok")


def _run_args(config_path: Path, tmp_path: Path, *extra: str):
    return build_parser().parse_args(
        [
            "run",
            "--config",
            str(config_path),
            "--runs-dir",
            str(tmp_path / "runs"),
            *extra,
        ]
    )


def test_run_reuses_a_source_run_named_by_id(tmp_path: Path, capsys) -> None:
    config_path = _contract_config(tmp_path)
    assert command_run(_run_args(config_path, tmp_path, "--run-id", "src")) == 0

    args = _run_args(
        config_path,
        tmp_path,
        "--run-id",
        "resumed",
        "--from",
        "probe",
        "--reuse",
        "src",
    )
    assert command_run(args) == 0

    run = json.loads((tmp_path / "runs" / "resumed" / "run.json").read_text())
    assert run["reused_from"] == "src"
    assert "outcome: succeeded" in capsys.readouterr().out


def test_run_rejects_an_unreadable_reuse_source(tmp_path: Path) -> None:
    config_path = _contract_config(tmp_path)
    args = _run_args(config_path, tmp_path, "--from", "probe", "--reuse", "nope")

    with pytest.raises(SystemExit, match="cannot read --reuse run"):
        command_run(args)


def test_run_coverage_reports_a_stage_range_error(tmp_path: Path) -> None:
    config_path = _contract_config(tmp_path)
    args = _run_args(config_path, tmp_path, "--coverage", "--to", "nope")

    with pytest.raises(SystemExit, match="error: unknown stage 'nope'"):
        command_run(args)


def test_run_records_the_covered_stages(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    prepared: list[list[str]] = []

    class Coverage:
        probes = {"probe": object()}

        def covers(self, stage_id: str) -> bool:
            return False

    def prepare(config, stage_ids, *, tool_dir):
        prepared.append(list(stage_ids))
        return Coverage()

    monkeypatch.setattr(cli, "prepare_coverage", prepare)
    config_path = _contract_config(tmp_path)

    assert (
        command_run(_run_args(config_path, tmp_path, "--run-id", "cov", "--coverage"))
        == 0
    )

    run = json.loads((tmp_path / "runs" / "cov" / "run.json").read_text())
    assert prepared == [["probe"]]
    assert "stage coverage: probe" in run["notes"]


def _fake_coverage_report(monkeypatch: pytest.MonkeyPatch) -> list[list[Path]]:
    calls: list[list[Path]] = []

    def build(config, run_dirs, *, tool_dir):
        calls.append(list(run_dirs))
        if any(path.name == "broken" for path in run_dirs):
            raise cli.CoverageReportError("cannot combine broken")
        return {"runs": [str(path) for path in run_dirs]}

    def write(report, out_dir):
        return out_dir / "coverage.json", out_dir / "summary.txt"

    monkeypatch.setattr(cli, "build_coverage_report", build)
    monkeypatch.setattr(cli, "write_coverage_report", write)
    monkeypatch.setattr(cli, "render_coverage_summary", lambda report: "summary\n")
    return calls


def test_coverage_report_resolves_run_ids_under_the_runs_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    calls = _fake_coverage_report(monkeypatch)
    config_path = _contract_config(tmp_path)
    runs = tmp_path / "runs"
    (runs / "run-1").mkdir(parents=True)

    status = main(
        [
            "coverage",
            "report",
            "--config",
            str(config_path),
            "--runs-dir",
            str(runs),
            "run-1",
            "not-a-run",
            str(tmp_path / "elsewhere"),
        ]
    )

    assert status == 0
    assert calls == [[runs / "run-1", Path("not-a-run"), tmp_path / "elsewhere"]]
    default_out = tmp_path / ".runtime" / "coverage-report"
    assert capsys.readouterr().out == (
        "summary\n"
        f"json:    {default_out / 'coverage.json'}\n"
        f"summary: {default_out / 'summary.txt'}\n"
    )


def test_coverage_report_turns_report_errors_into_an_exit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _fake_coverage_report(monkeypatch)
    config_path = _contract_config(tmp_path)

    with pytest.raises(SystemExit, match="error: cannot combine broken"):
        main(
            [
                "coverage",
                "report",
                "--config",
                str(config_path),
                "--out",
                str(tmp_path / "out"),
                "broken",
            ]
        )


def _write_mirror_lock(root: Path) -> None:
    (root / "consumer" / "CONTRACT.lock").write_text(
        json.dumps({"files": {"contract.json": "0" * 64}}), encoding="utf-8"
    )


@pytest.mark.parametrize(
    ("mutate", "expected"),
    [
        (
            lambda root: (root / "producer" / "contract.json").unlink(),
            "authority file missing",
        ),
        (
            lambda root: (root / "consumer" / "contract.json").unlink(),
            "mirror file missing",
        ),
        (_write_mirror_lock, "mirror lock digest mismatch"),
        (_write_mirror_lock, "mirror lock digest differs"),
        (
            lambda root: (root / "consumer" / "contract.json").write_text(
                '{"contract": "drifted"}\n', encoding="utf-8"
            ),
            "mirror file differs",
        ),
        (
            lambda root: (root / "producer" / "CONTRACT.lock").write_text(
                json.dumps({"files": {"contract.json": "0" * 64}}), encoding="utf-8"
            ),
            "authority lock digest mismatch",
        ),
    ],
)
def test_doctor_reports_each_contract_drift(
    tmp_path: Path, capsys, mutate, expected: str
) -> None:
    config_path = _contract_config(tmp_path)
    mutate(tmp_path)
    args = build_parser().parse_args(["doctor", "--config", str(config_path)])

    assert command_doctor(args) == 1

    output = capsys.readouterr().out
    assert expected in output
    assert "contract shared: DIFFERS" in output


def test_profile_override_rejects_an_empty_profile(config) -> None:
    args = build_parser().parse_args(["plan", "--profile", " "])

    with pytest.raises(SystemExit, match="--profile must not be empty"):
        _extra_argv(args, config)


def test_extra_argv_reports_a_bad_stage_arg(config) -> None:
    args = build_parser().parse_args(["plan", "--stage-arg", "nope"])

    with pytest.raises(SystemExit, match="error: "):
        _extra_argv(args, config)


def test_plan_reports_a_range_error(tmp_path: Path) -> None:
    config_path = _contract_config(tmp_path)
    args = build_parser().parse_args(
        ["plan", "--config", str(config_path), "--to", "nope"]
    )

    with pytest.raises(SystemExit, match="error: unknown stage 'nope'"):
        command_plan(args)


def test_plan_exits_nonzero_for_a_blocked_configuration(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    blocked = StageOutcome(
        stage_id="probe",
        status="blocked",
        failure={"kind": "config", "detail": "no input"},
    )
    monkeypatch.setattr(RunRunner, "plan", lambda self, **kwargs: (blocked,))
    config_path = _contract_config(tmp_path)
    args = build_parser().parse_args(["plan", "--config", str(config_path)])

    assert command_plan(args) == 1

    assert "BLOCKED probe" in capsys.readouterr().out


def test_run_reports_a_range_error(tmp_path: Path) -> None:
    config_path = _contract_config(tmp_path)
    args = _run_args(config_path, tmp_path, "--to", "nope")

    with pytest.raises(SystemExit, match="error: unknown stage 'nope'"):
        command_run(args)


@pytest.mark.parametrize(
    ("selection", "message"),
    [
        (("--to", "nope"), "error: unknown stage 'nope'"),
        (("--from", "nope"), "error: unknown stage 'nope'"),
        (
            ("--from", "check", "--to", "probe"),
            "error: stage range is reversed: check comes after probe",
        ),
        (
            ("--from", "check"),
            "error: --from check requires --reuse to supply earlier outputs",
        ),
        (("--from", "nope", "--coverage"), "error: unknown stage 'nope'"),
        (
            ("--from", "check", "--to", "probe", "--coverage"),
            "error: stage range is reversed: check comes after probe",
        ),
    ],
    ids=[
        "unknown-to",
        "unknown-from",
        "reversed",
        "from-without-reuse",
        "coverage-unknown-from",
        "coverage-reversed",
    ],
)
def test_a_refused_range_leaves_no_run_directory(
    tmp_path: Path, selection: tuple[str, ...], message: str
) -> None:
    config_path = _contract_config(tmp_path)
    document = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    document["stages"].append(
        {"id": "check", "owner": "producer", "mode": "subprocess", "argv": ["true"]}
    )
    config_path.write_text(yaml.safe_dump(document), encoding="utf-8")
    runs = tmp_path / "runs"

    with pytest.raises(SystemExit) as excinfo:
        cli.main(
            [
                "run",
                "--config",
                str(config_path),
                "--runs-dir",
                str(runs),
                "--run-id",
                "refused",
                *selection,
            ]
        )

    assert excinfo.value.code == message
    assert not (runs / "refused").exists()
    assert not runs.exists() or not any(runs.iterdir())


def _reuse_source(tmp_path: Path, tamper) -> Path:
    """Write a config with stages probe and check, run it, and tamper the run.

    ``check`` reads ``probe``, so a run from ``check`` reuses probe's output.
    """

    config_path = _contract_config(tmp_path)
    document = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    document["stages"].append(
        {
            "id": "check",
            "owner": "producer",
            "mode": "subprocess",
            "argv": ["true"],
            "reads": ["probe"],
        }
    )
    config_path.write_text(yaml.safe_dump(document), encoding="utf-8")
    assert command_run(_run_args(config_path, tmp_path, "--run-id", "src")) == 0
    tamper(tmp_path / "runs" / "src")
    return config_path


def _fail_source_stage(source: Path) -> None:
    stage_file = source / "stages" / "probe" / "stage.json"
    document = json.loads(stage_file.read_text(encoding="utf-8"))
    document["status"] = "failed"
    stage_file.write_text(json.dumps(document), encoding="utf-8")


def _change_source_output(source: Path) -> None:
    (source / "stages" / "probe" / "output" / "extra.txt").write_text(
        "added after the run\n", encoding="utf-8"
    )


def _hide_source_record(source: Path) -> None:
    stage_file = source / "stages" / "probe" / "stage.json"
    stage_file.rename(stage_file.with_name("stage.json.hidden"))


def _drop_source_stage(source: Path) -> None:
    run_file = source / "run.json"
    document = json.loads(run_file.read_text(encoding="utf-8"))
    del document["stages"]["probe"]
    run_file.write_text(json.dumps(document), encoding="utf-8")


REFUSED_REUSE_SOURCES = [
    pytest.param(
        _fail_source_stage,
        "error: cannot reuse stage 'probe': source status is 'failed' "
        "without a successful item",
        id="failed-stage",
    ),
    pytest.param(
        _change_source_output,
        "error: cannot reuse stage 'probe': output digest verification failed",
        id="changed-output",
    ),
    pytest.param(
        _hide_source_record,
        "error: cannot reuse stage 'probe': source record is missing",
        id="missing-record",
    ),
    pytest.param(
        _drop_source_stage,
        "error: cannot reuse stage 'probe': the source run predates it and "
        "'check' reads it; use --from probe --reuse {source}",
        id="predated-stage",
    ),
]


@pytest.mark.parametrize(("tamper", "message"), REFUSED_REUSE_SOURCES)
def test_a_refused_reuse_source_leaves_no_run_directory(
    tmp_path: Path, tamper, message: str
) -> None:
    config_path = _reuse_source(tmp_path, tamper)
    runs = tmp_path / "runs"

    with pytest.raises(SystemExit) as excinfo:
        cli.main(
            [
                "run",
                "--config",
                str(config_path),
                "--runs-dir",
                str(runs),
                "--run-id",
                "refused",
                "--from",
                "check",
                "--reuse",
                "src",
            ]
        )

    assert excinfo.value.code == message.format(source=runs / "src")
    assert sorted(path.name for path in runs.iterdir()) == ["src"]


@pytest.mark.parametrize(("tamper", "message"), REFUSED_REUSE_SOURCES)
def test_a_reuse_refusal_after_the_record_marks_it_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, tamper, message: str
) -> None:
    # Without the check before the record, the runner's own copy refuses.
    monkeypatch.setattr(cli, "_check_reuse_source", lambda *args, **kwargs: None)
    config_path = _reuse_source(tmp_path, tamper)
    runs = tmp_path / "runs"
    args = _run_args(config_path, tmp_path, "--run-id", "refused", "--from", "check")
    args.reuse = "src"

    with pytest.raises(SystemExit) as excinfo:
        command_run(args)

    expected = message.format(source=runs / "src")
    assert excinfo.value.code == expected
    run = json.loads((runs / "refused" / "run.json").read_text(encoding="utf-8"))
    assert run["outcome"] == "failed"
    assert run["notes"] == [f"reuse refused: {expected.removeprefix('error: ')}"]


def test_a_reuse_error_after_the_record_marks_it_failed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken_copy(self, source_run, from_stage, *, running):
        raise OSError("disk full")

    config_path = _reuse_source(tmp_path, lambda source: None)
    monkeypatch.setattr(RunRunner, "reuse_stage_outputs", broken_copy)
    runs = tmp_path / "runs"
    args = _run_args(
        config_path,
        tmp_path,
        "--run-id",
        "broken",
        "--from",
        "check",
        "--reuse",
        "src",
    )

    with pytest.raises(OSError, match="disk full"):
        command_run(args)

    run = json.loads((runs / "broken" / "run.json").read_text(encoding="utf-8"))
    assert run["outcome"] == "failed"
    assert run["notes"] == ["reuse failed: OSError: disk full"]


def test_run_records_an_interrupted_outcome(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    def interrupt(self, **kwargs):
        raise StageInterrupted(signal.SIGTERM)

    monkeypatch.setattr(RunRunner, "execute", interrupt)
    config_path = _contract_config(tmp_path)

    status = command_run(_run_args(config_path, tmp_path, "--run-id", "cut"))

    assert status == 128 + signal.SIGTERM
    assert "outcome: interrupted (SIGTERM)" in capsys.readouterr().out
    run = json.loads((tmp_path / "runs" / "cut" / "run.json").read_text())
    assert run["outcome"] == "interrupted"
