"""A stage fingerprint hashes the tools the stage selects, not every configured tool."""

from __future__ import annotations

import dataclasses
from pathlib import Path

import pytest
from test_execute import _ledger
from test_execute_adapt import TARGET, _adapt_config, _pipeline

from asago_orch.config import Tool
from asago_orch.run.discover import DiscoverRunner

MIDOJO = Tool(
    key="midojo",
    repository="https://example.invalid/midojo.git",
    revision="9ceb22e35c36f5e57bc091ddc805030cf4d23636",
    adapter="asago-bundle-midojo",
    target_mode="orch_hosted",
)


def _with_midojo(config):
    return dataclasses.replace(config, tools={**config.tools, "midojo": MIDOJO})


def _code_fingerprint(config, tmp_path: Path, run_id: str, stage_id: str, tools=()):
    runner = _pipeline(config, _ledger(config, tmp_path, run_id), (), [], tools=tools)
    if stage_id == "discover":
        stage_runner = DiscoverRunner(config, config.target_bundle(TARGET))
    else:
        stage_runner = runner.in_process[stage_id]
    return runner._code_repository_fingerprint(stage_runner)


@pytest.mark.parametrize("stage_id", ["discover", "adapt", "execute"])
def test_adding_the_midojo_entry_keeps_the_garak_code_fingerprints(
    tmp_path: Path, stage_id: str
) -> None:
    config = _adapt_config(tmp_path)

    plain = _code_fingerprint(config, tmp_path, "plain", stage_id)
    both = _code_fingerprint(_with_midojo(config), tmp_path, "both", stage_id)

    assert plain == both
    assert list(plain["tools"]) == ["garak"]


@pytest.mark.parametrize("stage_id", ["adapt", "execute"])
def test_adding_the_midojo_entry_keeps_the_garak_stage_fingerprints(
    tmp_path: Path, stage_id: str
) -> None:
    config = _adapt_config(tmp_path)
    with_midojo = _with_midojo(config)

    fingerprints = []
    for run_id, variant in (("plain", config), ("midojo", with_midojo)):
        runner = _pipeline(variant, _ledger(variant, tmp_path, run_id), (), [])
        fingerprints.append(runner._stage_fingerprint(variant.stage(stage_id), []))

    assert fingerprints[0] == fingerprints[1]


@pytest.mark.parametrize("stage_id", ["adapt", "execute"])
def test_a_stage_that_selects_midojo_hashes_midojo_alone(
    tmp_path: Path, stage_id: str
) -> None:
    config = _with_midojo(_adapt_config(tmp_path))

    selected = _code_fingerprint(config, tmp_path, "midojo", stage_id, ("midojo",))
    default = _code_fingerprint(config, tmp_path, "default", stage_id)

    assert selected["tools"] == {
        "midojo": {"repository": MIDOJO.repository, "revision": MIDOJO.revision}
    }
    assert list(default["tools"]) == ["garak"]


def test_a_new_midojo_revision_changes_only_a_midojo_selection(tmp_path: Path) -> None:
    config = _with_midojo(_adapt_config(tmp_path))
    moved = dataclasses.replace(
        config,
        tools={
            **config.tools,
            "midojo": dataclasses.replace(MIDOJO, revision="1" * 40),
        },
    )

    garak = [
        _code_fingerprint(variant, tmp_path, f"g{n}", "adapt")
        for n, variant in enumerate((config, moved))
    ]
    midojo = [
        _code_fingerprint(variant, tmp_path, f"m{n}", "adapt", ("midojo",))
        for n, variant in enumerate((config, moved))
    ]

    assert garak[0] == garak[1]
    assert midojo[0] != midojo[1]
