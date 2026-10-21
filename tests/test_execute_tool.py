"""Execute takes its tools from the adapt record and runs each one's packages."""

from __future__ import annotations

import dataclasses
import json
import shlex
import sys
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import yaml
from adapt_support import GAP_RECORD
from test_execute import TARGET, _author, _config, _launcher, _ledger, _settings_with
from test_execute_adapt import _adapt_config

from asago_orch.config import ConfigError, Tool, load_config
from asago_orch.qualification.bundle_entry import bundle_commands, fill_tool_python
from asago_orch.qualification.tool_entry import needs_interpreter
from asago_orch.run.comparison import COMPARISON_FILENAME, compare
from asago_orch.run.execute import ToolSettings, make_execute_runner
from asago_orch.run.execute_layout import read_manifest
from asago_orch.run.stage_runner import StageFailure
from asago_orch.run.tool_results import tool_results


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
    runner = make_execute_runner(config, config.use_case(TARGET), tools=tools)
    return runner.settings(config.stage("execute"), ledger)


def test_the_tool_comes_from_the_adapt_record(tmp_path: Path) -> None:
    config = _two_tools(tmp_path)
    ledger = _ledger(config, tmp_path)
    _record(ledger, ["other"])

    settings = _settings(config, ledger)

    assert settings.tools == ("other",)
    assert settings.tool_settings == {
        "other": ToolSettings(
            tool="other",
            python=config.tools["other"].interpreter,
            checkout=config.tools["other"].checkout,
            revision="1" * 40,
        )
    }


def test_the_cli_selection_is_the_fallback_without_an_adapt_record(
    tmp_path: Path,
) -> None:
    config = _two_tools(tmp_path)
    ledger = _ledger(config, tmp_path)
    ledger.stage_output_dir("adapt")

    assert _settings(config, ledger, tools=("other",)).tools == ("other",)
    assert _settings(config, ledger).tools == ("garak",)


def test_the_cli_selection_is_the_fallback_without_a_ledger(tmp_path: Path) -> None:
    config = _two_tools(tmp_path)
    runner = make_execute_runner(config, config.use_case(TARGET), tools=("other",))

    assert runner.settings(config.stage("execute")).tools == ("other",)


def test_a_cli_selection_that_names_the_recorded_tool_agrees(tmp_path: Path) -> None:
    config = _two_tools(tmp_path)
    ledger = _ledger(config, tmp_path)
    _record(ledger, ["other"])

    assert _settings(config, ledger, tools=("other",)).tools == ("other",)


def test_a_cli_selection_that_disagrees_with_the_record_is_refused(
    tmp_path: Path,
) -> None:
    config = _two_tools(tmp_path)
    ledger = _ledger(config, tmp_path)
    _record(ledger, ["garak"])

    with pytest.raises(ConfigError, match="adapt record.*'garak'.*selects.*'other'"):
        _settings(config, ledger, tools=("other",))


def test_an_adapt_record_of_two_tools_selects_both_in_its_order(
    tmp_path: Path,
) -> None:
    config = _two_tools(tmp_path)
    ledger = _ledger(config, tmp_path)
    _record(ledger, ["other", "garak"])

    settings = _settings(config, ledger)

    assert settings.tools == ("other", "garak")
    assert set(settings.tool_settings) == {"other", "garak"}


def test_a_cli_selection_of_the_recorded_tools_in_another_order_runs_the_record(
    tmp_path: Path,
) -> None:
    config = _two_tools(tmp_path)
    ledger = _ledger(config, tmp_path)
    _author(("SCN-1",))(config.stage("author"), ledger)
    _record(ledger, ["garak", "other"])
    for tool in ("garak", "other"):
        template = ledger.stage_output_dir("adapt") / tool / "SCN-1"
        template.mkdir(parents=True)
        (template / "bundle.json").write_text("{}")
    calls: list[tuple[str, ...]] = []
    runner = make_execute_runner(
        config,
        config.use_case(TARGET),
        tools=("other", "garak"),
        command_runner=_launcher(calls, {}),
    )

    settings = runner.settings(config.stage("execute"), ledger)
    runner.run(config.stage("execute"), ledger)

    assert settings.tools == ("garak", "other")
    assert [argv[argv.index("--tool") + 1] for argv in calls] == ["garak", "other"]


def test_an_adapt_record_of_no_tool_is_refused(tmp_path: Path) -> None:
    config = _two_tools(tmp_path)
    ledger = _ledger(config, tmp_path)
    _record(ledger, [])

    with pytest.raises(ConfigError, match="execute runs no tool"):
        _settings(config, ledger)


def test_a_cli_selection_of_one_of_two_recorded_tools_is_refused(
    tmp_path: Path,
) -> None:
    config = _two_tools(tmp_path)
    ledger = _ledger(config, tmp_path)
    _record(ledger, ["garak", "other"])

    with pytest.raises(
        ConfigError, match="adapt record names 'garak, other'.*selects 'garak'"
    ):
        _settings(config, ledger, tools=("garak",))


def test_an_unreadable_adapt_record_falls_back_to_the_cli(tmp_path: Path) -> None:
    config = _two_tools(tmp_path)
    ledger = _ledger(config, tmp_path)
    (ledger.stage_output_dir("adapt") / "summary.json").write_text("not json")

    assert _settings(config, ledger).tools == ("garak",)


def test_run_requires_the_chosen_tool_not_garak(tmp_path: Path) -> None:
    config = _two_tools(tmp_path)
    missing = dataclasses.replace(config.tools["other"], interpreter=tmp_path / "gone")
    config = dataclasses.replace(config, tools={**config.tools, "other": missing})
    ledger = _ledger(config, tmp_path)
    _record(ledger, ["other"])
    runner = make_execute_runner(config, config.use_case(TARGET))

    with pytest.raises(ConfigError, match="tool 'other': interpreter not found"):
        runner.run(config.stage("execute"), ledger)


def test_a_tool_without_an_interpreter_runs_without_a_tool_python_flag(
    tmp_path: Path,
) -> None:
    config = _two_tools(tmp_path)
    bare = dataclasses.replace(config.tools["other"], interpreter=None)
    config = dataclasses.replace(config, tools={**config.tools, "other": bare})
    ledger = _ledger(config, tmp_path)
    _author(("SCN-1",))(config.stage("author"), ledger)
    _record(ledger, ["other"])
    template = ledger.stage_output_dir("adapt") / "other" / "SCN-1"
    template.mkdir(parents=True)
    (template / "bundle.json").write_text("{}")
    calls: list[tuple[str, ...]] = []
    runner = make_execute_runner(
        config, config.use_case(TARGET), command_runner=_launcher(calls, {})
    )

    settings = runner.settings(config.stage("execute"), ledger)
    result = runner.run(config.stage("execute"), ledger)

    assert settings.tool_settings["other"].python is None
    assert "--tool-python" not in calls[0]
    assert calls[0][calls[0].index("--tool") + 1] == "other"
    assert result.items[0]["executed"] is True


SLOT_COMMAND = {"entrypoint": ["{tool_python}", "-m", "other"]}


def _bare_other_run(
    tmp_path: Path,
    manifests: dict[str, dict[str, Any] | None],
    calls: list,
    *,
    target_mode: str = "safe",
    gaps: tuple[str, ...] = (),
):
    """Return a run of 'other', which names no interpreter, on ``manifests``.

    ``manifests`` maps each scenario to its template's ``bundle.json`` (None
    writes none); a scenario in ``gaps`` also gets a capability-gap record.
    """

    config = _two_tools(tmp_path)
    bare = dataclasses.replace(
        config.tools["other"], interpreter=None, interpreter_env="OTHER_PYTHON"
    )
    config = dataclasses.replace(config, tools={**config.tools, "other": bare})
    ledger = _ledger(config, tmp_path)
    _author(tuple(manifests))(config.stage("author"), ledger)
    _record(ledger, ["other"])
    for scenario, manifest in manifests.items():
        template = ledger.stage_output_dir("adapt") / "other" / scenario
        template.mkdir(parents=True)
        if manifest is not None:
            (template / "bundle.json").write_text(json.dumps(manifest))
        if scenario in gaps:
            gap = {**GAP_RECORD, "tool": "other", "scenario_id": scenario}
            (template / "capability-gap.json").write_text(json.dumps(gap))
    runner = make_execute_runner(
        config,
        config.use_case(TARGET),
        command_runner=_launcher(calls, {}),
        target_mode=target_mode,
    )
    return runner, config.stage("execute"), ledger


@pytest.mark.parametrize("target_mode", ["safe", "twin"])
@pytest.mark.parametrize(
    "manifest",
    [
        SLOT_COMMAND,
        {
            "entrypoint": ["other-run"],
            "serve": {"argv": ["{tool_python}", "-m", "other.serve"]},
        },
    ],
    ids=["entrypoint", "serve"],
)
def test_a_tool_python_command_without_an_interpreter_is_refused_at_stage_start(
    tmp_path: Path, manifest: dict[str, Any], target_mode: str
) -> None:
    calls: list[tuple[str, ...]] = []
    runner, stage, ledger = _bare_other_run(
        tmp_path, {"SCN-1": manifest, "SCN-2": manifest}, calls, target_mode=target_mode
    )

    with pytest.raises(
        ConfigError,
        match=(
            r"tool 'other' names no interpreter, but its template .*SCN-1 runs "
            r"\{tool_python\}: set tools\.other\.interpreter \(or OTHER_PYTHON\)"
        ),
    ):
        runner.run(stage, ledger)

    assert calls == []
    assert read_manifest(ledger.stage_output_dir("execute")) is None


@pytest.mark.parametrize("target_mode", ["safe", "twin"])
@pytest.mark.parametrize(
    "manifest",
    [
        {"entrypoint": ["other-run", "--bundle", "{bundle}"]},
        {"entrypoint": ["other-run"], "native_outputs": ["{tool_python}"]},
        {"entrypoint": ["other-run"], "metadata": {"argv": ["{tool_python}"]}},
        {"entrypoint": ["other-run"], "x-other": [["{tool_python}", "-m", "x"]]},
        {"entrypoint": ["prefix-{tool_python}", "-m", "other"]},
        {"entrypoint": ["other-run"], "serve": {"argv": ["{tool_python}-serve"]}},
    ],
    ids=[
        "no-slot",
        "native-outputs",
        "metadata",
        "extension",
        "prefix",
        "serve-suffix",
    ],
)
def test_a_command_without_the_slot_runs_without_an_interpreter(
    tmp_path: Path, manifest: dict[str, Any], target_mode: str
) -> None:
    calls: list[tuple[str, ...]] = []
    runner, stage, ledger = _bare_other_run(
        tmp_path, {"SCN-1": manifest, "SCN-2": manifest}, calls, target_mode=target_mode
    )

    result = runner.run(stage, ledger)

    assert [_item(argv) for argv in calls] == ["other/SCN-1", "other/SCN-2"]
    assert all("--tool-python" not in argv for argv in calls)
    assert [item["executed"] for item in result.items] == [True, True]
    # The stage-start rule is the one that fills each command.
    for command in bundle_commands(manifest):
        assert fill_tool_python(command, None, adapter="other") == command


@pytest.mark.parametrize("target_mode", ["safe", "twin"])
def test_a_gap_or_a_missing_template_is_not_checked_for_the_slot(
    tmp_path: Path, target_mode: str
) -> None:
    calls: list[tuple[str, ...]] = []
    runner, stage, ledger = _bare_other_run(
        tmp_path,
        {"SCN-1": SLOT_COMMAND, "SCN-2": None},
        calls,
        target_mode=target_mode,
        gaps=("SCN-1",),
    )

    # The missing template fails its own item, not the stage's start.
    with pytest.raises(StageFailure) as failure:
        runner.run(stage, ledger)

    assert calls == []
    items = failure.value.result.items
    assert [item.get("kind") for item in items] == ["capability_gap", None]
    assert [item["executed"] for item in items] == [False, False]
    assert read_manifest(ledger.stage_output_dir("execute")) is not None


@pytest.fixture
def fakebench_module(isolated_registry: None) -> Iterator[None]:
    """Keep ``fake_third_tool.entry``'s import and registration out of other tests."""

    for name in ("fake_third_tool.entry", "fake_third_tool"):
        sys.modules.pop(name, None)
    yield
    for name in ("fake_third_tool.entry", "fake_third_tool"):
        sys.modules.pop(name, None)


def _no_adapt_run(
    tmp_path: Path,
    calls: list,
    *,
    interpreter: bool,
    tool: str = "garak",
    target_mode: str = "safe",
):
    """Return an execute without adapt of ``tool`` over two packages.

    ``tool`` is ``garak``, whose registration says its compiled command runs
    ``{tool_python}``, or ``fakebench``, whose registration does not.
    """

    config = _config(tmp_path)
    if tool == "fakebench":
        checkout = tmp_path / "fakebench" / "checkout"
        checkout.mkdir(parents=True)
        chosen = Tool(
            key="fakebench",
            repository="https://example.invalid/fakebench.git",
            revision="2" * 40,
            checkout=checkout,
            adapter="fakebench-adapter",
            entry="fake_third_tool.entry",
        )
    else:
        chosen = config.tools["garak"]
    if not interpreter:
        chosen = dataclasses.replace(chosen, interpreter=None)
    config = dataclasses.replace(config, tools={**config.tools, tool: chosen})
    ledger = _ledger(config, tmp_path)
    _author(("SCN-1", "SCN-2"))(config.stage("author"), ledger)
    runner = make_execute_runner(
        config,
        config.use_case(TARGET),
        tools=(tool,),
        command_runner=_launcher(calls, {}),
        target_mode=target_mode,
    )
    return runner, config.stage("execute"), ledger


def test_the_built_in_tools_register_a_command_that_needs_an_interpreter() -> None:
    assert needs_interpreter("garak") is True
    assert needs_interpreter("midojo") is True


@pytest.mark.parametrize("target_mode", ["safe", "twin"])
def test_a_tool_python_command_without_adapt_or_interpreter_is_refused_at_start(
    tmp_path: Path, target_mode: str
) -> None:
    calls: list[tuple[str, ...]] = []
    runner, stage, ledger = _no_adapt_run(
        tmp_path, calls, interpreter=False, target_mode=target_mode
    )

    assert not runner.settings(stage, ledger).reads_adapt
    with pytest.raises(
        ConfigError,
        match=(
            r"tool 'garak' names no interpreter, but the command its adapter "
            r"compiles runs \{tool_python\}: set tools\.garak\.interpreter "
            r"\(or ASAGO_ORCH_TEST_GARAK_PYTHON\)"
        ),
    ):
        runner.run(stage, ledger)

    assert calls == []
    assert read_manifest(ledger.stage_output_dir("execute")) is None


@pytest.mark.parametrize(
    ("tool", "interpreter"),
    [("garak", True), ("fakebench", False)],
    ids=["interpreter", "command-without-slot"],
)
@pytest.mark.usefixtures("fakebench_module")
def test_execute_without_adapt_runs_a_tool_whose_command_can_start(
    tmp_path: Path, tool: str, interpreter: bool
) -> None:
    calls: list[tuple[str, ...]] = []
    runner, stage, ledger = _no_adapt_run(
        tmp_path, calls, interpreter=interpreter, tool=tool
    )

    result = runner.run(stage, ledger)

    entry = runner.config.tools[tool].entry or None
    assert needs_interpreter(tool, entry) is interpreter
    assert [_item(argv) for argv in calls] == [f"{tool}/SCN-1", f"{tool}/SCN-2"]
    assert all(("--tool-python" in argv) is interpreter for argv in calls)
    assert [item["executed"] for item in result.items] == [True, True]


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
        config, config.use_case(TARGET), command_runner=crash_with_receipt
    )
    result = runner.run(config.stage("execute"), ledger)

    assert result.items[0]["execution_status"] == "failed"

    written = json.loads(
        (
            ledger.stage_output_dir("execute")
            / "other"
            / "SCN-1"
            / "execution-receipt.json"
        ).read_text()
    )
    assert written["tool"]["id"] == "other"
    assert written["tool"]["revision"] == "1" * 40


MIDOJO_GAP_REASON = "midojo delivers no sequential history"


def _garak_and_midojo(tmp_path: Path, **settings: Any):
    """Return an adapt configuration with Garak and MiDojo, both with adapters."""

    base = _config(tmp_path, settings=_settings_with(**settings))
    document = yaml.safe_load(base.source.read_text(encoding="utf-8"))
    checkout = tmp_path / "midojo" / "checkout"
    checkout.mkdir(parents=True)
    python = tmp_path / "midojo" / "python"
    python.write_text("", encoding="utf-8")
    document["tools"]["midojo"] = {
        "repository": "https://example.invalid/midojo.git",
        "revision": "1" * 40,
        "adapter": "asago-bundle-midojo",
        "checkout": str(checkout),
        "interpreter": str(python),
    }
    author, execute = document["stages"]
    document["stages"] = [
        author,
        {"id": "adapt", "owner": "orch", "mode": "in_process", "reads": ["author"]},
        {**execute, "reads": ["author", "adapt"]},
    ]
    path = base.source.with_name("two-tools.yaml")
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_config(path)


def _adapted(
    ledger,
    tools: tuple[str, ...],
    packages: tuple[str, ...],
    gaps: dict[tuple[str, str], str] | None = None,
) -> None:
    """Write the adapt output: a template per (tool, package), or a gap record."""

    output = ledger.stage_output_dir("adapt")
    (output / "summary.json").write_text(
        json.dumps({"schema": "asago-orch-adapt-summary-v1", "tools": list(tools)}),
        encoding="utf-8",
    )
    for tool in tools:
        for package in packages:
            template = output / tool / package
            template.mkdir(parents=True)
            reason = (gaps or {}).get((tool, package))
            if reason is None:
                (template / "bundle.json").write_text("{}", encoding="utf-8")
                continue
            record = {
                **GAP_RECORD,
                "tool": tool,
                "scenario_id": package,
                "reason": reason,
            }
            (template / "capability-gap.json").write_text(
                json.dumps(record), encoding="utf-8"
            )


def _two_tool_run(tmp_path: Path, packages, launcher, gaps=None, **settings: Any):
    config = _garak_and_midojo(tmp_path, **settings)
    ledger = _ledger(config, tmp_path)
    _author(packages)(config.stage("author"), ledger)
    _adapted(ledger, ("garak", "midojo"), packages, gaps)
    runner = make_execute_runner(
        config, config.use_case(TARGET), command_runner=launcher
    )
    return runner, config.stage("execute"), ledger


def _item(argv) -> str:
    return "/".join(
        (argv[argv.index("--tool") + 1], Path(argv[argv.index("--package") + 1]).name)
    )


def test_two_tools_run_every_accepted_package_each(tmp_path: Path) -> None:
    calls: list[tuple[str, ...]] = []
    packages = ("SCN-001", "SCN-002", "SCN-003")
    runner, stage, ledger = _two_tool_run(
        tmp_path,
        packages,
        _launcher(calls, {}),
        {("midojo", "SCN-002"): MIDOJO_GAP_REASON},
    )

    result = runner.run(stage, ledger)

    output = ledger.stage_output_dir("execute")
    manifest = read_manifest(output)
    assert manifest is not None
    assert manifest["tools"] == ["garak", "midojo"]
    assert manifest["scenarios"] == list(packages)
    assert [
        (item["tool"], item["scenario_id"], item["plan"], item["reason"])
        for item in manifest["items"]
    ] == [
        ("garak", "SCN-001", "run", None),
        ("midojo", "SCN-001", "run", None),
        ("garak", "SCN-002", "run", None),
        ("midojo", "SCN-002", "capability_gap", MIDOJO_GAP_REASON),
        ("garak", "SCN-003", "run", None),
        ("midojo", "SCN-003", "run", None),
    ]
    assert [item["id"] for item in result.items] == [
        "garak/SCN-001",
        "midojo/SCN-001",
        "garak/SCN-002",
        "midojo/SCN-002",
        "garak/SCN-003",
        "midojo/SCN-003",
    ]
    executed = [item for item in result.items if item["executed"]]
    assert len(executed) == 5
    assert result.items[3]["kind"] == "capability_gap"
    assert result.items[3]["gap"]["reason"] == MIDOJO_GAP_REASON
    for item in executed:
        tool, scenario = item["id"].split("/")
        run_dir = output.resolve() / tool / scenario
        assert item["run_dir"] == str(run_dir)
        receipt = json.loads((run_dir / "execution-receipt.json").read_text())
        assert receipt["tool"]["id"] == tool
        argv = item["argv"]
        assert argv[argv.index("--tool") + 1] == tool
        assert argv[argv.index("--template") + 1] == str(
            ledger.stage_output_dir("adapt").resolve() / tool / scenario
        )
    assert not (output / "midojo" / "SCN-002").exists()
    assert [(r.tool, r.scenario_id, r.status) for r in tool_results(output)] == [
        ("garak", "SCN-001", "executed"),
        ("midojo", "SCN-001", "executed"),
        ("garak", "SCN-002", "executed"),
        ("midojo", "SCN-002", "capability_gap"),
        ("garak", "SCN-003", "executed"),
        ("midojo", "SCN-003", "executed"),
    ]


def test_the_manifest_is_written_before_the_first_item(tmp_path: Path) -> None:
    seen: list[bool] = []
    fake = _launcher([], {})

    def launcher(argv, cwd, log_path, timeout):
        run_dir = Path(argv[argv.index("--run-dir") + 1])
        seen.append((run_dir.parents[1] / "manifest.json").is_file())
        return fake(argv, cwd, log_path, timeout)

    runner, stage, ledger = _two_tool_run(tmp_path, ("SCN-001", "SCN-002"), launcher)

    runner.run(stage, ledger)

    assert seen == [True, True, True, True]


def test_items_run_scenario_by_scenario(tmp_path: Path) -> None:
    calls: list[tuple[str, ...]] = []
    runner, stage, ledger = _two_tool_run(
        tmp_path, ("SCN-002", "SCN-001", "SCN-003"), _launcher(calls, {})
    )

    runner.run(stage, ledger)

    assert [_item(argv) for argv in calls] == [
        "garak/SCN-001",
        "midojo/SCN-001",
        "garak/SCN-002",
        "midojo/SCN-002",
        "garak/SCN-003",
        "midojo/SCN-003",
    ]


def test_an_interrupted_run_leaves_the_unrun_items_in_the_manifest(
    tmp_path: Path,
) -> None:
    import signal

    from asago_orch.run.interrupt import StageInterrupted

    fake = _launcher([], {})

    def interrupt_on_third(argv, cwd, log_path, timeout):
        if _item(argv) == "garak/SCN-002":
            raise StageInterrupted(signal.SIGTERM)
        return fake(argv, cwd, log_path, timeout)

    runner, stage, ledger = _two_tool_run(
        tmp_path, ("SCN-001", "SCN-002"), interrupt_on_third
    )

    with pytest.raises(StageFailure):
        runner.run(stage, ledger)

    results = tool_results(ledger.stage_output_dir("execute"))
    assert [(r.tool, r.scenario_id, r.status, r.reason) for r in results] == [
        ("garak", "SCN-001", "executed", None),
        ("midojo", "SCN-001", "executed", None),
        ("garak", "SCN-002", "not_executed", "interrupted"),
        ("midojo", "SCN-002", "not_executed", "interrupted"),
    ]


def test_the_plan_shows_one_template_per_tool(tmp_path: Path) -> None:
    config = _garak_and_midojo(tmp_path)
    ledger = _ledger(config, tmp_path)
    _adapted(ledger, ("garak", "midojo"), ())
    runner = make_execute_runner(config, config.use_case(TARGET))

    planned = runner.plan(config.stage("execute"), ledger)

    output = (ledger.stage_dir("execute") / "output").absolute()
    adapt = (ledger.stage_dir("adapt") / "output").absolute()
    assert len(planned) == 2
    for template, tool in zip(planned, ("garak", "midojo"), strict=True):
        argv = shlex.split(template)
        assert argv[argv.index("--tool") + 1] == tool
        assert argv[argv.index("--run-dir") + 1] == str(output / tool / "<SCN-ID>")
        assert argv[argv.index("--template") + 1] == str(adapt / tool / "<SCN-ID>")


def test_the_fingerprint_names_every_tool_sorted(tmp_path: Path) -> None:
    config = _garak_and_midojo(tmp_path)
    runner = make_execute_runner(
        config, config.use_case(TARGET), tools=("midojo", "garak")
    )

    assert runner.fingerprint_inputs(config.stage("execute"))["tools"] == [
        "garak",
        "midojo",
    ]


def _summary(ledger) -> dict[str, Any]:
    path = ledger.stage_output_dir("execute") / "summary.json"
    return json.loads(path.read_text(encoding="utf-8"))


_FAKE_LAUNCHER = _launcher([], {})


def _garak_fails_the_third(argv, cwd, log_path, timeout):
    if _item(argv) == "garak/SCN-003":
        return 2
    return _FAKE_LAUNCHER(argv, cwd, log_path, timeout)


def _gap_and_failure_run(tmp_path: Path):
    runner, stage, ledger = _two_tool_run(
        tmp_path,
        ("SCN-001", "SCN-002", "SCN-003"),
        _garak_fails_the_third,
        {("midojo", "SCN-002"): MIDOJO_GAP_REASON},
    )
    with pytest.raises(StageFailure):
        runner.run(stage, ledger)
    return ledger


def test_the_summary_counts_each_tool(tmp_path: Path) -> None:
    ledger = _gap_and_failure_run(tmp_path)

    summary = _summary(ledger)

    assert summary["schema"] == "asago-orch-execute-summary-v2"
    assert summary["tools"] == ["garak", "midojo"]
    outcomes = {
        "execution_status": {"completed": 2},
        "detector_outcome": {"detected": 2},
    }
    assert summary["counts_by_tool"] == {
        "garak": {
            "items": 3,
            "executed": 2,
            "failed": 1,
            "capability_gap": 0,
            **outcomes,
        },
        "midojo": {
            "items": 3,
            "executed": 2,
            "failed": 0,
            "capability_gap": 1,
            **outcomes,
        },
    }
    assert summary["failed_ids"] == ["garak/SCN-003"]
    assert [item["id"] for item in summary["items"]] == [
        "garak/SCN-001",
        "midojo/SCN-001",
        "garak/SCN-002",
        "midojo/SCN-002",
        "garak/SCN-003",
        "midojo/SCN-003",
    ]


def test_the_summary_totals_count_packages_once_and_the_rest_as_items(
    tmp_path: Path,
) -> None:
    counts = _summary(_gap_and_failure_run(tmp_path))["counts"]

    # packages: the scenarios execute was given; every other count is of
    # (tool, package) items, and is the sum of the per-tool counts.
    assert counts == {
        "packages": 3,
        "items": 6,
        "executed": 4,
        "failed": 1,
        "capability_gap": 1,
        "execution_status": {"completed": 4},
        "detector_outcome": {"detected": 4},
    }


def test_a_summary_item_count_is_the_sum_of_the_tools(tmp_path: Path) -> None:
    summary = _summary(_gap_and_failure_run(tmp_path))

    for key in ("items", "executed", "failed", "capability_gap"):
        assert summary["counts"][key] == sum(
            tool[key] for tool in summary["counts_by_tool"].values()
        )


def test_comparison_json_is_written_with_the_gaps_reason(tmp_path: Path) -> None:
    ledger = _gap_and_failure_run(tmp_path)
    output = ledger.stage_output_dir("execute")

    document = json.loads((output / COMPARISON_FILENAME).read_text(encoding="utf-8"))

    assert document == compare(tool_results(output))
    assert document["tools"] == ["garak", "midojo"]
    by_scenario = {s["scenario_id"]: s for s in document["scenarios"]}
    assert by_scenario["SCN-001"]["agreement"] == "agree"
    gap = by_scenario["SCN-002"]
    assert gap["agreement"] == "single_tool"
    assert gap["results"]["midojo"]["outcome"] == "capability_gap"
    assert gap["results"]["midojo"]["reason"] == MIDOJO_GAP_REASON
    failed = by_scenario["SCN-003"]
    assert failed["agreement"] == "single_tool"
    assert failed["results"]["garak"]["outcome"] == "failed"
    assert document["counts"]["agree"] == 1
    assert document["counts"]["single_tool"] == 2


def test_comparison_json_is_validated_before_it_is_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import asago_orch.run.comparison as comparison

    monkeypatch.setattr(
        comparison, "compare", lambda results: {"schema": "tool-comparison-v1"}
    )
    runner, stage, ledger = _two_tool_run(tmp_path, ("SCN-001",), _launcher([], {}))

    with pytest.raises(ValueError, match="comparison"):
        runner.run(stage, ledger)

    assert not (ledger.stage_output_dir("execute") / COMPARISON_FILENAME).exists()


def test_a_single_tool_run_writes_a_single_tool_comparison(tmp_path: Path) -> None:
    config = _adapt_config(tmp_path)
    ledger = _ledger(config, tmp_path)
    _author(("SCN-001",))(config.stage("author"), ledger)
    _adapted(ledger, ("garak",), ("SCN-001",))
    runner = make_execute_runner(
        config, config.use_case(TARGET), command_runner=_launcher([], {})
    )

    runner.run(config.stage("execute"), ledger)

    output = ledger.stage_output_dir("execute")
    summary = _summary(ledger)
    assert summary["tools"] == ["garak"]
    assert list(summary["counts_by_tool"]) == ["garak"]
    document = json.loads((output / COMPARISON_FILENAME).read_text(encoding="utf-8"))
    assert document["scenarios"][0]["agreement"] == "single_tool"


def test_an_interrupted_run_writes_neither_summary_nor_comparison(
    tmp_path: Path,
) -> None:
    import signal

    from asago_orch.run.interrupt import StageInterrupted

    fake = _launcher([], {})

    def interrupt(argv, cwd, log_path, timeout):
        if _item(argv) == "midojo/SCN-001":
            raise StageInterrupted(signal.SIGTERM)
        return fake(argv, cwd, log_path, timeout)

    runner, stage, ledger = _two_tool_run(tmp_path, ("SCN-001",), interrupt)

    with pytest.raises(StageFailure):
        runner.run(stage, ledger)

    output = ledger.stage_output_dir("execute")
    assert not (output / "summary.json").exists()
    assert not (output / COMPARISON_FILENAME).exists()
