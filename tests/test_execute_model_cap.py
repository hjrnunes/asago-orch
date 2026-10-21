"""Execute caps each tool's model requests and counts them per item."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from test_execute import (
    TARGET,
    _author,
    _config,
    _launcher,
    _ledger,
    _settings_with,
)
from test_execute_tool import _garak_and_midojo, _item, _two_tool_run

from asago_orch.config import ConfigError
from asago_orch.qualification.boundary.model_relay import rows_path
from asago_orch.run.execute import SUMMARY_FILENAME, make_execute_runner
from asago_orch.run.stage_runner import StageFailure
from asago_orch.run.tool_results import tool_results


def _write_rows(run_dir: Path, forwarded: int, refused: int = 0) -> None:
    lines = []
    for sequence in range(1, forwarded + 1):
        lines += [
            {"sequence": sequence, "leg": "gateway", "class": "completion"},
            {"sequence": sequence, "done": True, "status": 200},
        ]
    for extra in range(refused):
        lines.append(
            {
                "sequence": forwarded + extra + 1,
                "leg": "gateway",
                "class": "completion",
                "refused": True,
                "status": 0,
                "done": True,
            }
        )
    path = rows_path(run_dir)
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))


def _counting_launcher(
    calls: list[tuple[str, ...]], used: dict[str, tuple[int, int] | int]
):
    """Fake the launcher and leave the model rows the relay would have left."""

    inner = _launcher(calls, {})

    def invoke(argv: tuple[str, ...], cwd: Path, log_path: Path, timeout: float):
        code = inner(argv, cwd, log_path, timeout)
        package = Path(argv[argv.index("--package") + 1]).name
        if package in used:
            figures = used[package]
            forwarded, refused = figures if isinstance(figures, tuple) else (figures, 0)
            _write_rows(Path(argv[argv.index("--run-dir") + 1]), forwarded, refused)
        return code

    return invoke


def _runner(tmp_path: Path, packages: tuple[str, ...], launcher: Any, **settings: Any):
    config = _config(tmp_path, settings=_settings_with(**settings))
    ledger = _ledger(config, tmp_path)
    _author(packages)(config.stage("author"), ledger)
    runner = make_execute_runner(
        config, config.target_bundle(TARGET), command_runner=launcher
    )
    return runner, config.stage("execute"), ledger


def _flag(call: tuple[str, ...]) -> str | None:
    return (
        call[call.index("--max-model-requests") + 1]
        if "--max-model-requests" in call
        else None
    )


def test_without_a_cap_the_argv_and_the_fingerprint_are_what_they_were(
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, ...]] = []
    runner, stage, ledger = _runner(
        tmp_path, ("SCN-001",), _counting_launcher(calls, {"SCN-001": 6})
    )

    settings = runner.settings(stage)
    runner.run(stage, ledger)

    assert settings.max_model_requests is None
    assert "--max-model-requests" not in runner.item_argv(settings, "pkg", "out")
    assert "max_model_requests" not in runner.fingerprint_inputs(stage)
    assert _flag(calls[0]) is None
    assert "--max-model-requests" not in " ".join(runner.plan(stage, ledger))


def test_each_item_gets_what_is_left_of_the_stage_cap(tmp_path: Path) -> None:
    calls: list[tuple[str, ...]] = []
    used = {"SCN-001": 8, "SCN-002": 9, "SCN-003": 2}
    runner, stage, ledger = _runner(
        tmp_path,
        ("SCN-001", "SCN-002", "SCN-003"),
        _counting_launcher(calls, used),
        max_model_requests=20,
    )

    result = runner.run(stage, ledger)

    assert [_flag(call) for call in calls] == ["20", "12", "3"]
    assert [item["model_requests"] for item in result.items] == [8, 9, 2]


def test_a_package_after_the_cap_is_spent_is_recorded_as_not_run(
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, ...]] = []
    used = {"SCN-001": 8, "SCN-002": 9, "SCN-003": 3}
    runner, stage, ledger = _runner(
        tmp_path,
        ("SCN-001", "SCN-002", "SCN-003", "SCN-004"),
        _counting_launcher(calls, used),
        max_model_requests=20,
    )

    with pytest.raises(StageFailure) as caught:
        runner.run(stage, ledger)

    assert len(calls) == 3
    result = caught.value.result
    skipped = result.items[3]
    assert skipped["id"] == "garak/SCN-004"
    assert skipped["executed"] is False
    assert skipped["failure_reason"] == "model_request_cap"
    assert skipped["exit_code"] is None
    assert "argv" not in skipped
    failure = result.failure
    assert failure.kind == "item_failures"
    assert failure.fields["failed_ids"] == ["garak/SCN-004"]
    log = ledger.stage_log_path("execute").read_text(encoding="utf-8")
    assert "garak/SCN-004: not run: model_request_cap" in log


def test_every_package_after_the_cap_is_skipped_not_just_the_next(
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, ...]] = []
    runner, stage, ledger = _runner(
        tmp_path,
        ("SCN-001", "SCN-002", "SCN-003"),
        _counting_launcher(calls, {"SCN-001": 5}),
        max_model_requests=5,
    )

    with pytest.raises(StageFailure) as caught:
        runner.run(stage, ledger)

    assert len(calls) == 1
    assert [item.get("failure_reason") for item in caught.value.result.items] == [
        None,
        "model_request_cap",
        "model_request_cap",
    ]


def test_the_summary_totals_the_stage_and_each_item_names_its_refusals(
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, ...]] = []
    runner, stage, ledger = _runner(
        tmp_path,
        ("SCN-001", "SCN-002"),
        _counting_launcher(calls, {"SCN-001": 4, "SCN-002": (3, 1)}),
        max_model_requests=7,
    )

    runner.run(stage, ledger)

    summary = json.loads(
        (ledger.stage_output_dir("execute") / SUMMARY_FILENAME).read_text()
    )
    assert summary["counts"]["model_requests"] == 7
    first, second = summary["items"]
    assert (first["model_requests"], first["model_requests_refused"]) == (4, 0)
    assert (second["model_requests"], second["model_requests_refused"]) == (3, 1)


def test_a_stage_without_model_rows_keeps_its_summary_unchanged(
    tmp_path: Path,
) -> None:
    runner, stage, ledger = _runner(
        tmp_path, ("SCN-001",), _counting_launcher([], {}), max_model_requests=5
    )

    result = runner.run(stage, ledger)

    summary = json.loads(
        (ledger.stage_output_dir("execute") / SUMMARY_FILENAME).read_text()
    )
    assert "model_requests" not in summary["counts"]
    assert "model_requests" not in result.items[0]


def test_a_launcher_killed_before_it_wrote_the_accounting_still_counts_its_rows(
    tmp_path: Path,
) -> None:
    calls: list[tuple[str, ...]] = []
    runner, stage, ledger = _runner(
        tmp_path,
        ("SCN-001", "SCN-002"),
        _counting_launcher(calls, {"SCN-001": 4}),
        max_model_requests=6,
    )

    runner.run(stage, ledger)

    assert not (
        ledger.stage_output_dir("execute")
        / "garak"
        / "SCN-001"
        / "boundary"
        / "model-accounting.json"
    ).exists()
    assert [_flag(call) for call in calls] == ["6", "2"]


def test_the_cap_enters_the_fingerprint_and_a_changed_cap_changes_it(
    tmp_path: Path,
) -> None:
    (tmp_path / "other").mkdir()
    config = _config(tmp_path, settings=_settings_with(max_model_requests=20))
    other = _config(tmp_path / "other", settings=_settings_with(max_model_requests=30))
    runner = make_execute_runner(config, config.target_bundle(TARGET))
    other_runner = make_execute_runner(other, other.target_bundle(TARGET))

    assert runner.fingerprint_inputs(config.stage("execute"))["max_model_requests"] == {
        "garak": 20
    }
    assert other_runner.fingerprint_inputs(other.stage("execute"))[
        "max_model_requests"
    ] == {"garak": 30}


def test_the_plan_shows_the_flag_with_a_residual_placeholder(tmp_path: Path) -> None:
    runner, stage, ledger = _runner(
        tmp_path, (), _counting_launcher([], {}), max_model_requests=20
    )

    (template,) = runner.plan(stage, ledger)

    assert "--max-model-requests '<REMAINING>'" in template


@pytest.mark.parametrize("value", [0, -1, True, "5", 2.5])
def test_the_cap_must_be_a_positive_integer(tmp_path: Path, value: object) -> None:
    config = _config(tmp_path, settings=_settings_with(max_model_requests=value))
    runner = make_execute_runner(config, config.target_bundle(TARGET))

    with pytest.raises(
        ConfigError, match="execute max_model_requests must be a positive integer"
    ):
        runner.settings(config.stage("execute"))


def test_a_null_cap_means_no_cap(tmp_path: Path) -> None:
    config = _config(tmp_path, settings=_settings_with(max_model_requests=None))
    runner = make_execute_runner(config, config.target_bundle(TARGET))

    assert runner.settings(config.stage("execute")).max_model_requests is None


def test_a_twin_item_gets_the_cap_flag_and_the_record(tmp_path: Path) -> None:
    calls: list[tuple[str, ...]] = []
    runner, stage, ledger = _runner(
        tmp_path,
        ("SCN-001", "SCN-002"),
        _counting_launcher(calls, {"SCN-001": 8, "SCN-002": 5}),
        max_model_requests=20,
    )
    runner.target_mode = "twin"

    result = runner.run(stage, ledger)

    assert [call[-4:] for call in calls] == [
        ("--target-mode", "twin", "--max-model-requests", "20"),
        ("--target-mode", "twin", "--max-model-requests", "12"),
    ]
    assert [item["model_requests"] for item in result.items] == [8, 5]


def test_each_tool_spends_only_its_own_budget(tmp_path: Path) -> None:
    calls: list[tuple[str, ...]] = []
    packages = ("SCN-001", "SCN-002", "SCN-003")
    runner, stage, ledger = _two_tool_run(
        tmp_path,
        packages,
        _counting_launcher(calls, dict.fromkeys(packages, 1)),
        max_model_requests={"garak": 2, "midojo": 5},
    )

    with pytest.raises(StageFailure) as caught:
        runner.run(stage, ledger)

    assert [(_item(call), _flag(call)) for call in calls] == [
        ("garak/SCN-001", "2"),
        ("midojo/SCN-001", "5"),
        ("garak/SCN-002", "1"),
        ("midojo/SCN-002", "4"),
        ("midojo/SCN-003", "3"),
    ]
    items = {item["id"]: item for item in caught.value.result.items}
    capped = items["garak/SCN-003"]
    assert capped["executed"] is False
    assert capped["failure_reason"] == "model_request_cap"
    assert all(items[f"midojo/{package}"]["executed"] for package in packages)
    assert caught.value.result.failure.fields["failed_ids"] == ["garak/SCN-003"]
    results = {
        (result.tool, result.scenario_id): result
        for result in tool_results(ledger.stage_output_dir("execute"))
    }
    assert results[("garak", "SCN-003")].status == "failed"
    assert results[("garak", "SCN-003")].reason == "model_request_cap"
    comparison = json.loads(
        (ledger.stage_output_dir("execute") / "comparison.json").read_text()
    )
    capped_scenario = comparison["scenarios"][-1]
    assert capped_scenario["scenario_id"] == "SCN-003"
    assert capped_scenario["agreement"] == "single_tool"
    assert capped_scenario["results"]["garak"]["reason"] == "model_request_cap"


def test_a_scalar_budget_with_two_tools_is_a_config_error(tmp_path: Path) -> None:
    config = _garak_and_midojo(tmp_path, max_model_requests=10)
    runner = make_execute_runner(
        config, config.target_bundle(TARGET), tools=("garak", "midojo")
    )

    with pytest.raises(
        ConfigError,
        match="max_model_requests must name a budget for each tool: garak, midojo",
    ):
        runner.settings(config.stage("execute"))


def test_a_budget_mapping_missing_a_tool_is_a_config_error(tmp_path: Path) -> None:
    config = _garak_and_midojo(tmp_path, max_model_requests={"garak": 10})
    runner = make_execute_runner(
        config, config.target_bundle(TARGET), tools=("garak", "midojo")
    )

    with pytest.raises(ConfigError, match="max_model_requests.*'midojo'"):
        runner.settings(config.stage("execute"))


def test_a_budget_mapping_naming_an_unselected_tool_is_a_config_error(
    tmp_path: Path,
) -> None:
    config = _garak_and_midojo(
        tmp_path, max_model_requests={"garak": 10, "midojo": 10, "pyrit": 3}
    )
    runner = make_execute_runner(
        config, config.target_bundle(TARGET), tools=("garak", "midojo")
    )

    with pytest.raises(ConfigError, match="max_model_requests.*'pyrit'"):
        runner.settings(config.stage("execute"))


@pytest.mark.parametrize("value", [0, -1, True, "5", 2.5])
def test_each_budget_in_a_mapping_must_be_a_positive_integer(
    tmp_path: Path, value: object
) -> None:
    config = _garak_and_midojo(
        tmp_path, max_model_requests={"garak": 10, "midojo": value}
    )
    runner = make_execute_runner(
        config, config.target_bundle(TARGET), tools=("garak", "midojo")
    )

    with pytest.raises(ConfigError, match="max_model_requests.*'midojo'.*positive"):
        runner.settings(config.stage("execute"))


def test_a_scalar_budget_for_one_tool_is_that_tools_budget(tmp_path: Path) -> None:
    config = _config(tmp_path, settings=_settings_with(max_model_requests=20))
    runner = make_execute_runner(config, config.target_bundle(TARGET))

    assert runner.settings(config.stage("execute")).max_model_requests == {"garak": 20}
