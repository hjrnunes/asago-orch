"""Execute takes its tool from the adapt record and holds that tool's settings."""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path

import pytest
from test_execute import TARGET, _author, _ledger
from test_execute_adapt import _adapt_config

from asago_orch.config import ConfigError, Tool
from asago_orch.run.execute import ToolSettings, make_execute_runner


def _two_tools(tmp_path: Path):
    """Return a configuration with Garak and a second, fully configured tool."""

    config = _adapt_config(tmp_path)
    checkout = tmp_path / "other" / "checkout"
    checkout.mkdir(parents=True)
    other = Tool(
        key="other",
        repository="https://example.invalid/other.git",
        revision="1" * 40,
        interpreter=Path(sys.executable),
        checkout=checkout,
        adapter="asago-bundle-other",
        target_mode="orch_hosted",
    )
    return dataclasses.replace(config, tools={**config.tools, "other": other})


def _record(ledger, tools: list[str] | None) -> None:
    output = ledger.stage_output_dir("adapt")
    if tools is not None:
        (output / "summary.json").write_text(
            json.dumps({"schema": "asago-orch-adapt-summary-v1", "tools": tools}),
            encoding="utf-8",
        )


def _settings(config, ledger, *, tools=()):
    runner = make_execute_runner(config, config.target_bundle(TARGET), tools=tools)
    return runner.settings(config.stage("execute"), ledger)


def test_the_tool_comes_from_the_adapt_record(tmp_path: Path) -> None:
    config = _two_tools(tmp_path)
    ledger = _ledger(config, tmp_path)
    _record(ledger, ["other"])

    settings = _settings(config, ledger)

    assert settings.tool == "other"
    assert settings.tool_settings == ToolSettings(
        tool="other",
        python=config.tools["other"].interpreter,
        checkout=config.tools["other"].checkout,
        revision="1" * 40,
    )


def test_the_cli_selection_is_the_fallback_without_an_adapt_record(
    tmp_path: Path,
) -> None:
    config = _two_tools(tmp_path)
    ledger = _ledger(config, tmp_path)
    ledger.stage_output_dir("adapt")

    assert _settings(config, ledger, tools=("other",)).tool == "other"
    assert _settings(config, ledger).tool == "garak"


def test_the_cli_selection_is_the_fallback_without_a_ledger(tmp_path: Path) -> None:
    config = _two_tools(tmp_path)
    runner = make_execute_runner(config, config.target_bundle(TARGET), tools=("other",))

    assert runner.settings(config.stage("execute")).tool == "other"


def test_a_cli_selection_that_names_the_recorded_tool_agrees(tmp_path: Path) -> None:
    config = _two_tools(tmp_path)
    ledger = _ledger(config, tmp_path)
    _record(ledger, ["other"])

    assert _settings(config, ledger, tools=("other",)).tool == "other"


def test_a_cli_selection_that_disagrees_with_the_record_is_refused(
    tmp_path: Path,
) -> None:
    config = _two_tools(tmp_path)
    ledger = _ledger(config, tmp_path)
    _record(ledger, ["garak"])

    with pytest.raises(ConfigError, match="adapt record.*'garak'.*selects.*'other'"):
        _settings(config, ledger, tools=("other",))


@pytest.mark.parametrize("recorded", [["garak", "other"], []])
def test_an_adapt_record_of_other_than_one_tool_is_refused(
    tmp_path: Path, recorded: list[str]
) -> None:
    config = _two_tools(tmp_path)
    ledger = _ledger(config, tmp_path)
    _record(ledger, recorded)

    with pytest.raises(ConfigError, match="execute runs one tool"):
        _settings(config, ledger)


def test_an_unreadable_adapt_record_falls_back_to_the_cli(tmp_path: Path) -> None:
    config = _two_tools(tmp_path)
    ledger = _ledger(config, tmp_path)
    (ledger.stage_output_dir("adapt") / "summary.json").write_text("not json")

    assert _settings(config, ledger).tool == "garak"


def test_the_recorded_tool_keeps_the_hosting_refusal(tmp_path: Path) -> None:
    config = _two_tools(tmp_path)
    hosted = dataclasses.replace(config.tools["other"], target_mode="tool_hosted")
    config = dataclasses.replace(config, tools={**config.tools, "other": hosted})
    ledger = _ledger(config, tmp_path)
    _record(ledger, ["other"])

    with pytest.raises(ConfigError, match="tool_hosted"):
        _settings(config, ledger)


def test_run_requires_the_chosen_tool_not_garak(tmp_path: Path) -> None:
    config = _two_tools(tmp_path)
    missing = dataclasses.replace(config.tools["other"], interpreter=tmp_path / "gone")
    config = dataclasses.replace(config, tools={**config.tools, "other": missing})
    ledger = _ledger(config, tmp_path)
    _record(ledger, ["other"])
    runner = make_execute_runner(config, config.target_bundle(TARGET))

    with pytest.raises(ConfigError, match="tool 'other': interpreter not found"):
        runner.run(config.stage("execute"), ledger)


def test_a_package_the_launcher_never_wrote_is_projected_for_the_chosen_tool(
    tmp_path: Path,
) -> None:
    config = _two_tools(tmp_path)
    ledger = _ledger(config, tmp_path)
    _author(("SCN-1",))(config.stage("author"), ledger)
    _record(ledger, ["other"])
    template = ledger.stage_output_dir("adapt") / "other" / "SCN-1"
    template.mkdir(parents=True)
    (template / "bundle.json").write_text("{}")

    def crash_with_receipt(argv, cwd, log_path, timeout):
        run_dir = Path(argv[argv.index("--run-dir") + 1])
        run_dir.mkdir()
        (run_dir / "receipt.json").write_text(
            json.dumps(
                {
                    "status": "failed",
                    "service_revisions": {"other": "1" * 40},
                    "incomplete_reason": "tool_not_ready",
                }
            )
        )
        return 1

    runner = make_execute_runner(
        config, config.target_bundle(TARGET), command_runner=crash_with_receipt
    )
    result = runner.run(config.stage("execute"), ledger)

    assert result.items[0]["execution_status"] == "failed"

    written = json.loads(
        (
            ledger.stage_output_dir("execute") / "SCN-1" / "execution-receipt.json"
        ).read_text()
    )
    assert written["tool"]["id"] == "other"
    assert written["tool"]["revision"] == "1" * 40
    assert written["target"]["mode"] == "orch_hosted"
