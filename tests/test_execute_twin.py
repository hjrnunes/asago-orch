"""Execute carries the target mode of a run to its launcher, for twin runs only."""

from __future__ import annotations

from pathlib import Path

import pytest
from test_execute import TARGET, _authored, _config, _launcher, _settings_with

from asago_orch.run.execute import make_execute_runner


def _runners(tmp_path: Path):
    """Return the config with a safe runner and a twin runner over it."""

    config = _config(tmp_path, settings=_settings_with())
    bundle = config.target_bundle(TARGET)
    return (
        config,
        make_execute_runner(config, bundle),
        make_execute_runner(config, bundle, target_mode="twin"),
    )


def test_execute_runs_safe_by_default(tmp_path: Path) -> None:
    config, safe, _twin = _runners(tmp_path)

    settings = safe.settings(config.stage("execute"))

    assert settings.target_mode == "safe"
    assert "--target-mode" not in safe.item_argv(settings, "pkg", "out")


def test_a_twin_runner_appends_the_flag_to_each_launcher_command(
    tmp_path: Path,
) -> None:
    config, _safe, twin = _runners(tmp_path)

    settings = twin.settings(config.stage("execute"))
    argv = twin.item_argv(settings, "pkg", "out")

    assert settings.target_mode == "twin"
    assert argv[-2:] == ("--target-mode", "twin")


def test_a_twin_command_differs_from_the_safe_one_by_the_flag_alone(
    tmp_path: Path,
) -> None:
    config, safe, twin = _runners(tmp_path)
    stage = config.stage("execute")

    safe_argv = safe.item_argv(safe.settings(stage), "pkg", "out", "tpl")
    twin_argv = twin.item_argv(twin.settings(stage), "pkg", "out", "tpl")

    flagless = list(twin_argv)
    index = flagless.index("--target-mode")
    del flagless[index : index + 2]
    assert flagless == list(safe_argv)


def test_the_twin_flag_follows_the_judge_turns_flag(tmp_path: Path) -> None:
    config = _config(tmp_path, settings=_settings_with(judge_turns="all"))
    runner = make_execute_runner(
        config, config.target_bundle(TARGET), target_mode="twin"
    )

    argv = runner.item_argv(runner.settings(config.stage("execute")), "pkg", "out")

    assert argv[-4:] == ("--judge-turns", "all", "--target-mode", "twin")


def test_the_mode_enters_the_fingerprint_for_a_twin_run_only(tmp_path: Path) -> None:
    config, safe, twin = _runners(tmp_path)
    stage = config.stage("execute")

    safe_inputs = safe.fingerprint_inputs(stage)
    twin_inputs = twin.fingerprint_inputs(stage)

    assert "target_mode" not in safe_inputs
    assert twin_inputs.pop("target_mode") == "twin"
    assert twin_inputs == safe_inputs


def test_the_plan_names_the_mode_of_a_twin_run_only(tmp_path: Path) -> None:
    _config_, safe, twin = _runners(tmp_path)

    assert safe.plan_note == (
        "runs once per selected tool and author package (<tool>/<SCN-ID>)"
    )
    assert twin.plan_note.startswith(safe.plan_note)
    assert "twin" in twin.plan_note


@pytest.mark.parametrize("mode", ["unsafe", "", "TWIN", None])
def test_an_unknown_mode_is_refused(tmp_path: Path, mode: object) -> None:
    config = _config(tmp_path, settings=_settings_with())

    with pytest.raises(ValueError, match="target_mode must be 'safe' or 'twin'"):
        make_execute_runner(config, config.target_bundle(TARGET), target_mode=mode)


def test_a_twin_run_launches_every_package_with_the_flag(tmp_path: Path) -> None:
    calls: list[tuple[str, ...]] = []
    runner, stage, ledger = _authored(
        tmp_path, ("SCN-001", "SCN-002"), _launcher(calls, {})
    )
    runner.target_mode = "twin"

    runner.run(stage, ledger)

    assert len(calls) == 2
    assert all(call[-2:] == ("--target-mode", "twin") for call in calls)
