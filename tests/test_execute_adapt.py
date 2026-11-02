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
from asago_orch.run import RunRecordError, RunRunner
from asago_orch.run.adapt import make_adapt_runner
from asago_orch.run.execute import SUMMARY_FILENAME, make_execute_runner
from asago_orch.run.stage_runner import StageFailure


def _variants(tmp_path: Path, *, score: bool = False):
    """Return (without_adapt, with_adapt) configurations over one set of paths."""

    base = _config(tmp_path)
    document = yaml.safe_load(base.source.read_text(encoding="utf-8"))
    document["default_tools"] = ["garak"]
    document["tools"]["garak"]["adapter"] = "asago-bundle-garak"
    author, execute = document["stages"]
    tail = (
        [
            {
                "id": "score",
                "owner": "orch",
                "mode": "in_process",
                "reads": ["author", "execute"],
                "settings": {"gold_sets": {TARGET: {}}},
            }
        ]
        if score
        else []
    )
    loaded = []
    for name, stages in (
        (
            "without-adapt.yaml",
            [author, execute, *tail],
        ),
        (
            "with-adapt.yaml",
            [
                author,
                {
                    "id": "adapt",
                    "owner": "orch",
                    "mode": "in_process",
                    "reads": ["author"],
                },
                {**execute, "reads": ["author", "adapt"]},
                *tail,
            ],
        ),
    ):
        path = base.source.with_name(name)
        path.write_text(
            yaml.safe_dump({**document, "stages": stages}), encoding="utf-8"
        )
        loaded.append(load_config(path))
    return tuple(loaded)


def _adapt_config(tmp_path: Path):
    """Return the execute test configuration with an adapt stage and adapter."""

    return _variants(tmp_path)[1]


def _pipeline(config, ledger, packages, calls, script=None, behaviors=None, tools=()):
    bundle = config.use_case(TARGET)
    return RunRunner(
        config,
        ledger,
        use_case=bundle,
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


def _with_judge_turns(config, judge_turns: str):
    """Return the configuration with execute grading ``judge_turns`` turns."""

    stages = tuple(
        dataclasses.replace(
            stage, settings={**stage.settings, "judge_turns": judge_turns}
        )
        if stage.id == "execute"
        else stage
        for stage in config.stages
    )
    return dataclasses.replace(config, stages=stages)


@pytest.mark.parametrize("judge_turns", ["final", "all"])
def test_the_adapt_stage_passes_the_judge_turns_to_the_garak_compile(
    tmp_path: Path, judge_turns: str
) -> None:
    config = _with_judge_turns(_adapt_config(tmp_path), judge_turns)
    ledger = _ledger(config, tmp_path)
    FunctionStage(_author(("SCN-1",))).run(config.stage("author"), ledger)
    compile_double = FakeCompile()

    make_adapt_runner(
        config, config.use_case(TARGET), adapter_runner=compile_double
    ).run(config.stage("adapt"), ledger)

    (argv,) = compile_double.commands
    assert argv[-2:] == ["--judge-turns", judge_turns]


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
    assert gap["id"] == "garak/SCN-2"
    assert gap["kind"] == "capability_gap"
    assert gap["tool"] == "garak"
    assert gap["executed"] is False
    assert gap["gap"]["reason"] == "a sequential history holds a non-user message"
    assert not (ledger.stage_output_dir("execute") / "garak" / "SCN-2").exists()


def test_the_summary_counts_gaps_beside_the_unchanged_counts(tmp_path: Path) -> None:
    config = _adapt_config(tmp_path)
    ledger = _ledger(config, tmp_path)

    _pipeline(config, ledger, ("SCN-1", "SCN-2"), [], {"SCN-2": "gap"}).execute()

    summary = _summary(ledger)
    assert summary["counts"] == {
        "packages": 2,
        "items": 2,
        "executed": 1,
        "failed": 0,
        "capability_gap": 1,
        "execution_status": {"completed": 1},
        "detector_outcome": {"detected": 1},
    }
    assert summary["failed_ids"] == []
    assert [item["id"] for item in summary["items"]] == ["garak/SCN-1", "garak/SCN-2"]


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
    assert _summary(ledger)["failed_ids"] == ["garak/SCN-1"]
    assert _summary(ledger)["counts"]["failed"] == 1
    assert ledger.stage("execute").failure["failed_ids"] == ["garak/SCN-1"]


def test_a_package_without_a_template_fails_without_a_launcher_call(
    tmp_path: Path,
) -> None:
    config = _adapt_config(tmp_path)
    ledger = _ledger(config, tmp_path)
    _author(("SCN-1",))(config.stage("author"), ledger)
    calls: list[tuple[str, ...]] = []
    runner = make_execute_runner(
        config,
        config.use_case(TARGET),
        command_runner=_launcher(calls, {}),
    )
    ledger.stage_output_dir("adapt")

    with pytest.raises(StageFailure) as raised:
        runner.run(config.stage("execute"), ledger)

    item = raised.value.result.items[0]
    assert item["executed"] is False
    assert item["failure_reason"] == "adapt wrote no template for garak/SCN-1"
    assert calls == []


def test_execute_without_adapt_refuses_more_than_one_tool(tmp_path: Path) -> None:
    config = _adapt_config(tmp_path)
    other = dataclasses.replace(config.tools["garak"])
    config = dataclasses.replace(config, tools={**config.tools, "other": other})
    runner = make_execute_runner(
        config, config.use_case(TARGET), tools=("garak", "other")
    )
    stage = dataclasses.replace(config.stage("execute"), reads=("author",))

    with pytest.raises(ConfigError, match="execute without adapt runs one tool"):
        runner.run(stage, _ledger(config, tmp_path))


def test_the_plan_names_the_template_directory(tmp_path: Path) -> None:
    config = _adapt_config(tmp_path)
    ledger = _ledger(config, tmp_path)
    runner = make_execute_runner(config, config.use_case(TARGET))

    (planned,) = runner.plan(config.stage("execute"), ledger)

    template = (ledger.stage_dir("adapt") / "output").absolute() / "garak" / "<SCN-ID>"
    assert shlex.split(planned)[-2:] == ["--template", str(template)]


def test_the_fingerprint_names_the_tool_with_or_without_adapt(
    tmp_path: Path,
) -> None:
    config = _adapt_config(tmp_path)
    bundle = config.use_case(TARGET)

    with_adapt = make_execute_runner(config, bundle, tools=("garak",))
    stage = config.stage("execute")
    without_stage = dataclasses.replace(stage, reads=("author",))

    assert with_adapt.fingerprint_inputs(stage)["tools"] == ["garak"]
    assert with_adapt.fingerprint_inputs(without_stage)["tools"] == ["garak"]


def test_without_adapt_in_reads_execute_compiles_in_the_launcher(
    tmp_path: Path,
) -> None:
    config = _adapt_config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []
    stage = dataclasses.replace(config.stage("execute"), reads=("author",))
    _author(("SCN-1",))(config.stage("author"), ledger)
    runner = make_execute_runner(
        config, config.use_case(TARGET), command_runner=_launcher(calls, {})
    )

    runner.run(stage, ledger)

    assert "--template" not in calls[0]


def _score(stage, ledger) -> None:
    (ledger.stage_output_dir(stage.id) / "score.txt").write_text("scored\n")


def _source_run(tmp_path: Path, config):
    """Run a pipeline that has no adapt stage and return its record."""

    ledger = _ledger(config, tmp_path, "source")
    bundle = config.use_case(TARGET)
    registry = {
        "author": FunctionStage(_author(("SCN-1",))),
        "execute": make_execute_runner(
            config, bundle, command_runner=_launcher([], {})
        ),
        "score": FunctionStage(_score),
    }
    result = RunRunner(config, ledger, use_case=bundle, in_process=registry).execute()
    assert result.succeeded == ("author", "execute", "score")
    return ledger


def _resumed(tmp_path: Path, config, calls=None, script=None) -> tuple[RunRunner, Any]:
    ledger = _ledger(config, tmp_path, "resumed")
    bundle = config.use_case(TARGET)
    registry = {
        "adapt": make_adapt_runner(config, bundle, adapter_runner=FakeCompile(script)),
        "execute": make_execute_runner(
            config, bundle, command_runner=_launcher([] if calls is None else calls, {})
        ),
        "score": FunctionStage(_score),
    }
    return RunRunner(config, ledger, use_case=bundle, in_process=registry), ledger


def test_rescoring_a_run_that_predates_adapt_leaves_adapt_not_attempted(
    tmp_path: Path,
) -> None:
    before, after = _variants(tmp_path, score=True)
    source = _source_run(tmp_path, before)
    runner, resumed = _resumed(tmp_path, after)

    result = runner.execute(from_stage="score", reuse=source.path)

    assert result.reused == ("author", "execute")
    assert result.succeeded == ("score",)
    assert resumed.stage("adapt").status == "not_attempted"
    assert resumed.stage("execute").status == "reused"
    assert "stage 'adapt' not attempted: source run predates adapt" in resumed.notes
    assert resumed.outcome == "succeeded"


def test_resuming_from_adapt_takes_a_pre_adapt_run_through_the_new_stage(
    tmp_path: Path,
) -> None:
    before, after = _variants(tmp_path, score=True)
    source = _source_run(tmp_path, before)
    calls: list[tuple[str, ...]] = []
    runner, resumed = _resumed(tmp_path, after, calls)

    result = runner.execute(from_stage="adapt", reuse=source.path)

    assert result.reused == ("author",)
    assert result.succeeded == ("adapt", "execute", "score")
    assert "--template" in calls[0]


def test_resuming_from_execute_names_the_command_that_works(tmp_path: Path) -> None:
    before, after = _variants(tmp_path, score=True)
    source = _source_run(tmp_path, before)
    runner, _ = _resumed(tmp_path, after)

    with pytest.raises(RunRecordError) as raised:
        runner.execute(from_stage="execute", reuse=source.path)

    assert str(raised.value) == (
        "cannot reuse stage 'adapt': the source run predates it and 'execute' "
        f"reads it; use --from adapt --reuse {source.path}"
    )


def test_a_source_run_with_adapt_reuses_it_for_execute(tmp_path: Path) -> None:
    _, after = _variants(tmp_path, score=True)
    ledger = _ledger(after, tmp_path, "source")
    bundle = after.use_case(TARGET)
    registry = {
        "author": FunctionStage(_author(("SCN-1", "SCN-2"))),
        "adapt": make_adapt_runner(
            after, bundle, adapter_runner=FakeCompile({"SCN-2": "gap"})
        ),
        "execute": make_execute_runner(after, bundle, command_runner=_launcher([], {})),
        "score": FunctionStage(_score),
    }
    RunRunner(after, ledger, use_case=bundle, in_process=registry).execute()
    runner, resumed = _resumed(tmp_path, after)

    result = runner.execute(from_stage="execute", reuse=ledger.path)

    assert result.reused == ("author", "adapt")
    assert result.succeeded == ("execute", "score")
    assert resumed.stage("execute").to_document()["counts"] == {
        "executed": 1,
        "capability_gap": 1,
        "failed": 0,
    }
