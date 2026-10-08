"""Execute reads the templates the adapt stage wrote."""

from __future__ import annotations

import dataclasses
import json
import shlex
from pathlib import Path
from typing import Any

import pytest
import yaml
from adapt_support import FakeCompile
from stage_doubles import FunctionStage
from test_execute import TARGET, _author, _config, _launcher, _ledger

from asago_orch.config import ConfigError, load_config
from asago_orch.run import RunRunner
from asago_orch.run.adapt import make_adapt_runner
from asago_orch.run.execute import SUMMARY_FILENAME, make_execute_runner
from asago_orch.run.stage_runner import StageFailure


def _adapt_config(tmp_path: Path):
    """Return the execute test configuration with an adapt stage and adapter."""

    base = _config(tmp_path)
    document = yaml.safe_load(base.source.read_text(encoding="utf-8"))
    document["default_tools"] = ["garak"]
    document["tools"]["garak"]["adapter"] = "asago-bundle-garak"
    document["tools"]["garak"]["target_mode"] = "orch_hosted"
    author, execute = document["stages"]
    document["stages"] = [
        author,
        {"id": "adapt", "owner": "orch", "mode": "in_process", "reads": ["author"]},
        {**execute, "reads": ["author", "adapt"]},
    ]
    base.source.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_config(base.source)


def _pipeline(config, ledger, packages, calls, script=None, behaviors=None, tools=()):
    bundle = config.target_bundle(TARGET)
    return RunRunner(
        config,
        ledger,
        target_bundle=bundle,
        in_process={
            "author": FunctionStage(_author(packages)),
            "adapt": make_adapt_runner(
                config, bundle, tools=tools, adapter_runner=FakeCompile(script)
            ),
            "execute": make_execute_runner(
                config,
                bundle,
                tools=tools,
                command_runner=_launcher(calls, behaviors or {}),
            ),
        },
    )


def _summary(ledger) -> dict[str, Any]:
    path = ledger.stage_output_dir("execute") / SUMMARY_FILENAME
    return json.loads(path.read_text(encoding="utf-8"))


def test_each_launcher_command_names_the_template_adapt_wrote(tmp_path: Path) -> None:
    config = _adapt_config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []

    result = _pipeline(config, ledger, ("SCN-1", "SCN-2"), calls).execute()

    assert result.succeeded == ("author", "adapt", "execute")
    adapt_output = ledger.stage_output_dir("adapt")
    for argv, package in zip(calls, ("SCN-1", "SCN-2"), strict=True):
        assert argv[-2:] == (
            "--template",
            str(adapt_output.resolve() / "garak" / package),
        )
    first = ledger.stage("execute").items[0]
    assert first["tool"] == "garak"
    assert first["argv"] == list(calls[0])


def test_a_capability_gap_is_passed_through_without_a_launcher_call(
    tmp_path: Path,
) -> None:
    config = _adapt_config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []

    result = _pipeline(
        config, ledger, ("SCN-1", "SCN-2"), calls, {"SCN-2": "gap"}
    ).execute()

    assert result.succeeded == ("author", "adapt", "execute")
    assert [Path(argv[argv.index("--package") + 1]).name for argv in calls] == ["SCN-1"]
    executed, gap = ledger.stage("execute").items
    assert executed["executed"] is True
    assert gap["id"] == "SCN-2"
    assert gap["kind"] == "capability_gap"
    assert gap["tool"] == "garak"
    assert gap["executed"] is False
    assert gap["gap"]["reason"] == "a sequential history holds a non-user message"
    assert not (ledger.stage_output_dir("execute") / "SCN-2").exists()


def test_the_summary_counts_gaps_beside_the_unchanged_counts(tmp_path: Path) -> None:
    config = _adapt_config(tmp_path)
    ledger = _ledger(config, tmp_path)

    _pipeline(config, ledger, ("SCN-1", "SCN-2"), [], {"SCN-2": "gap"}).execute()

    summary = _summary(ledger)
    assert summary["counts"] == {
        "packages": 2,
        "executed": 1,
        "failed": 0,
        "capability_gap": 1,
        "execution_status": {"completed": 1},
        "detector_outcome": {"detected": 1},
    }
    assert summary["failed_ids"] == []
    assert [item["id"] for item in summary["items"]] == ["SCN-1", "SCN-2"]


def test_a_run_of_gaps_alone_succeeds_and_records_what_ran(tmp_path: Path) -> None:
    config = _adapt_config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []

    result = _pipeline(
        config, ledger, ("SCN-1", "SCN-2"), calls, {"SCN-1": "gap", "SCN-2": "gap"}
    ).execute()

    assert result.succeeded == ("author", "adapt", "execute")
    assert calls == []
    assert _summary(ledger)["counts"]["executed"] == 0
    assert _summary(ledger)["counts"]["capability_gap"] == 2
    assert ledger.stage("execute").to_document()["counts"] == {
        "executed": 0,
        "capability_gap": 2,
        "failed": 0,
    }


def test_a_launcher_failure_still_fails_beside_a_gap(tmp_path: Path) -> None:
    config = _adapt_config(tmp_path)
    ledger = _ledger(config, tmp_path)
    behaviors = {"SCN-1": ("crash", 2)}

    result = _pipeline(
        config, ledger, ("SCN-1", "SCN-2"), [], {"SCN-2": "gap"}, behaviors
    ).execute()

    assert result.failed == ("execute",)
    assert _summary(ledger)["failed_ids"] == ["SCN-1"]
    assert _summary(ledger)["counts"]["failed"] == 1
    assert ledger.stage("execute").failure["failed_ids"] == ["SCN-1"]


def test_a_package_without_a_template_fails_without_a_launcher_call(
    tmp_path: Path,
) -> None:
    config = _adapt_config(tmp_path)
    ledger = _ledger(config, tmp_path)
    _author(("SCN-1",))(config.stage("author"), ledger)
    calls: list[tuple[str, ...]] = []
    runner = make_execute_runner(
        config,
        config.target_bundle(TARGET),
        command_runner=_launcher(calls, {}),
    )
    ledger.stage_output_dir("adapt")

    with pytest.raises(StageFailure) as raised:
        runner.run(config.stage("execute"), ledger)

    item = raised.value.result.items[0]
    assert item["executed"] is False
    assert item["failure_reason"] == "adapt wrote no template for garak/SCN-1"
    assert calls == []


def test_execute_refuses_a_tool_that_hosts_its_own_target(tmp_path: Path) -> None:
    config = _adapt_config(tmp_path)
    garak = dataclasses.replace(config.tools["garak"], target_mode="tool_hosted")
    config = dataclasses.replace(config, tools={"garak": garak})
    runner = make_execute_runner(config, config.target_bundle(TARGET))

    with pytest.raises(ConfigError, match="tool_hosted"):
        runner.run(config.stage("execute"), _ledger(config, tmp_path))


def test_execute_refuses_more_than_one_tool(tmp_path: Path) -> None:
    config = _adapt_config(tmp_path)
    other = dataclasses.replace(config.tools["garak"])
    config = dataclasses.replace(config, tools={**config.tools, "other": other})
    runner = make_execute_runner(
        config, config.target_bundle(TARGET), tools=("garak", "other")
    )

    with pytest.raises(ConfigError, match="runs one tool"):
        runner.run(config.stage("execute"), _ledger(config, tmp_path))


def test_the_plan_names_the_template_directory(tmp_path: Path) -> None:
    config = _adapt_config(tmp_path)
    ledger = _ledger(config, tmp_path)
    runner = make_execute_runner(config, config.target_bundle(TARGET))

    (planned,) = runner.plan(config.stage("execute"), ledger)

    template = (ledger.stage_dir("adapt") / "output").absolute() / "garak" / "<SCN-ID>"
    assert shlex.split(planned)[-2:] == ["--template", str(template)]


def test_the_fingerprint_names_the_tool_only_when_execute_reads_adapt(
    tmp_path: Path,
) -> None:
    config = _adapt_config(tmp_path)
    bundle = config.target_bundle(TARGET)

    with_adapt = make_execute_runner(config, bundle, tools=("garak",))
    stage = config.stage("execute")
    without_stage = dataclasses.replace(stage, reads=("author",))

    assert with_adapt.fingerprint_inputs(stage)["tools"] == ["garak"]
    assert "tools" not in with_adapt.fingerprint_inputs(without_stage)


def test_without_adapt_in_reads_execute_compiles_in_the_launcher(
    tmp_path: Path,
) -> None:
    config = _adapt_config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []
    stage = dataclasses.replace(config.stage("execute"), reads=("author",))
    _author(("SCN-1",))(config.stage("author"), ledger)
    runner = make_execute_runner(
        config, config.target_bundle(TARGET), command_runner=_launcher(calls, {})
    )

    runner.run(stage, ledger)

    assert "--template" not in calls[0]
