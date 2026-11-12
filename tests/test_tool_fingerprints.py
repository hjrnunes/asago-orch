"""A stage fingerprint hashes the tools the stage selects, not every configured tool."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from test_execute import _ledger
from test_execute_adapt import TARGET, _adapt_config, _pipeline

from asago_orch.config import Tool
from asago_orch.run.discover import DiscoverRunner

# A second tool beside Garak, configured but never selected by the plain
# configuration: its presence alone must not move Garak's fingerprints.
SECOND = Tool(
    key="second",
    repository="https://example.invalid/second.git",
    revision="9ceb22e35c36f5e57bc091ddc805030cf4d23636",
    adapter="asago-bundle-second",
)


def _with_second(config):
    return dataclasses.replace(config, tools={**config.tools, "second": SECOND})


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


def _code_fingerprint(config, tmp_path: Path, run_id: str, stage_id: str, tools=()):
    runner = _pipeline(config, _ledger(config, tmp_path, run_id), (), [], tools=tools)
    if stage_id == "discover":
        stage_runner = DiscoverRunner(config, config.use_case(TARGET))
    else:
        stage_runner = runner.in_process[stage_id]
    return runner._code_repository_fingerprint(stage_runner)


@pytest.mark.parametrize("stage_id", ["discover", "adapt", "execute"])
def test_adding_a_second_tool_keeps_the_garak_code_fingerprints(
    tmp_path: Path, stage_id: str
) -> None:
    config = _adapt_config(tmp_path)

    plain = _code_fingerprint(config, tmp_path, "plain", stage_id)
    both = _code_fingerprint(_with_second(config), tmp_path, "both", stage_id)

    assert plain == both
    assert list(plain["tools"]) == ["garak"]


@pytest.mark.parametrize("stage_id", ["adapt", "execute"])
def test_adding_a_second_tool_keeps_the_garak_stage_fingerprints(
    tmp_path: Path, stage_id: str
) -> None:
    config = _adapt_config(tmp_path)
    with_second = _with_second(config)

    fingerprints = []
    for run_id, variant in (("plain", config), ("second", with_second)):
        runner = _pipeline(variant, _ledger(variant, tmp_path, run_id), (), [])
        fingerprints.append(runner._stage_fingerprint(variant.stage(stage_id), []))

    assert fingerprints[0] == fingerprints[1]


@pytest.mark.parametrize("stage_id", ["adapt", "execute"])
def test_a_stage_that_selects_the_second_tool_hashes_it_alone(
    tmp_path: Path, stage_id: str
) -> None:
    config = _with_second(_adapt_config(tmp_path))

    selected = _code_fingerprint(config, tmp_path, "second", stage_id, ("second",))
    default = _code_fingerprint(config, tmp_path, "default", stage_id)

    assert selected["tools"] == {
        "second": {"repository": SECOND.repository, "revision": SECOND.revision}
    }
    assert list(default["tools"]) == ["garak"]


def test_a_new_second_revision_changes_only_a_second_selection(
    tmp_path: Path,
) -> None:
    config = _with_second(_adapt_config(tmp_path))
    moved = dataclasses.replace(
        config,
        tools={
            **config.tools,
            "second": dataclasses.replace(SECOND, revision="1" * 40),
        },
    )

    garak = [
        _code_fingerprint(variant, tmp_path, f"g{n}", "adapt")
        for n, variant in enumerate((config, moved))
    ]
    second = [
        _code_fingerprint(variant, tmp_path, f"m{n}", "adapt", ("second",))
        for n, variant in enumerate((config, moved))
    ]

    assert garak[0] == garak[1]
    assert second[0] != second[1]


def test_two_judged_turns_give_two_garak_adapt_fingerprints(tmp_path: Path) -> None:
    config = _adapt_config(tmp_path)

    fingerprints = []
    for run_id, judge_turns in (("final", "final"), ("all", "all")):
        variant = _with_judge_turns(config, judge_turns)
        runner = _pipeline(variant, _ledger(variant, tmp_path, run_id), (), [])
        inputs = runner.in_process["adapt"].fingerprint_inputs(variant.stage("adapt"))
        assert inputs["tools"]["garak"]["judge_turns"] == judge_turns
        fingerprints.append(runner._stage_fingerprint(variant.stage("adapt"), []))

    assert fingerprints[0] != fingerprints[1]
