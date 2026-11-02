"""The MiDojo runtime: its config, the run option, and what adapt and execute do.

Every OpenShell command runs through a fake runner and every launcher through
a fake command runner; no test runs openshell, docker, a target, or a model.
"""

from __future__ import annotations

import argparse
import dataclasses
import json
from pathlib import Path
from typing import Any

import pytest
from adapt_support import FakeCompile
from fake_midojo import allow_openshell
from test_execute import TARGET, _author, _launcher, _ledger
from test_execute_tool import _adapted, _garak_and_midojo
from test_midojo_config import IMAGE_REVISION, IMAGE_TAG, MIDOJO
from test_openshell_preflight import IMAGE_ID, _healthy, _ok
from test_tool_selection import ADAPT_STAGE, BASE, REPO_ROOT, _load

from asago_orch import __main__ as cli
from asago_orch.config import (
    DEFAULT_AGENT_TIMEOUT_S,
    DEFAULT_OPENSHELL_GATEWAY,
    RUNTIME_OPENSHELL,
    RUNTIME_UNMANAGED,
    ConfigError,
    OpenshellSettings,
    ToolImage,
    load_config,
)
from asago_orch.openshell_preflight import CommandResult
from asago_orch.qualification import midojo_entry
from asago_orch.run.adapt import GAP_FILENAME, make_adapt_runner
from asago_orch.run.execute import (
    OPENSHELL_PREFLIGHT_FAILED,
    OPENSHELL_PREFLIGHT_FILENAME,
    make_execute_runner,
)
from asago_orch.run.stage_runner import StageFailure

OPENSHELL_TOOL = (
    "    image:\n"
    f"      revision: {IMAGE_REVISION}\n"
    f"      tag: {IMAGE_TAG!r}\n"
    '    openshell_version: "0.1.2"\n'
)


def _midojo_config(tmp_path: Path, extra: str = ""):
    body = MIDOJO.replace(
        "    adapter: asago-bundle-midojo\n",
        "    adapter: asago-bundle-midojo\n" + OPENSHELL_TOOL + extra,
    )
    return _load(tmp_path, BASE + ADAPT_STAGE + body)


GARAK_ONLY = """tools:
  garak:
    repository: https://example.invalid/garak.git
    revision: abc
    adapter: asago-bundle-garak
default_tools: [garak]
"""


# --- config -------------------------------------------------------------------


def test_the_runtime_defaults_to_unmanaged_with_default_openshell_settings(
    tmp_path: Path,
) -> None:
    loaded = _midojo_config(tmp_path)

    midojo = loaded.tools["midojo"]
    assert midojo.runtime == RUNTIME_UNMANAGED
    assert midojo.openshell == OpenshellSettings(
        DEFAULT_OPENSHELL_GATEWAY, DEFAULT_AGENT_TIMEOUT_S
    )
    assert (DEFAULT_OPENSHELL_GATEWAY, DEFAULT_AGENT_TIMEOUT_S) == ("openshell", 600)
    assert loaded.tools["garak"].runtime == RUNTIME_UNMANAGED
    assert midojo.runtime_fingerprint() == {}


def test_an_openshell_runtime_and_its_settings_load(tmp_path: Path) -> None:
    loaded = _midojo_config(
        tmp_path,
        "    runtime: openshell\n"
        "    openshell:\n      gateway: lab\n      agent_timeout: 90\n",
    )

    midojo = loaded.tools["midojo"]
    assert midojo.runtime == RUNTIME_OPENSHELL
    assert midojo.openshell == OpenshellSettings("lab", 90.0)
    assert midojo.runtime_fingerprint() == {
        "runtime": "openshell",
        "openshell": {"gateway": "lab", "agent_timeout_s": 90.0},
    }


@pytest.mark.parametrize(
    ("extra", "message"),
    [
        ("    runtime: docker\n", "runtime must be one of unmanaged, openshell"),
        ("    runtime: [openshell]\n", "runtime must be one of"),
        ("    openshell: lab\n", "openshell"),
        ("    openshell:\n      cluster: lab\n", "unknown keys: cluster"),
        ("    openshell:\n      gateway: ''\n", "gateway must be a non-empty"),
        (
            '    openshell:\n      gateway: "lab\\ud800"\n',
            r"gateway is not valid UTF-8 text: 'lab\\ud800'",
        ),
        (
            "    openshell:\n      agent_timeout: 0\n",
            "agent_timeout must be a positive",
        ),
        (
            "    openshell:\n      agent_timeout: -5\n",
            "agent_timeout must be a positive",
        ),
        ("    openshell:\n      agent_timeout: true\n", "agent_timeout must be a"),
        ("    openshell:\n      agent_timeout: '600'\n", "agent_timeout must be a"),
        ("    openshell:\n      agent_timeout: .inf\n", "agent_timeout must be a"),
    ],
)
def test_a_malformed_runtime_is_refused(
    tmp_path: Path, extra: str, message: str
) -> None:
    with pytest.raises(ConfigError, match=message):
        _midojo_config(tmp_path, extra)


def test_an_openshell_runtime_needs_the_image_and_the_openshell_release(
    tmp_path: Path,
) -> None:
    body = MIDOJO.replace(
        "    adapter: asago-bundle-midojo\n",
        "    adapter: asago-bundle-midojo\n    runtime: openshell\n",
    )

    with pytest.raises(ConfigError, match="runtime openshell needs"):
        _load(tmp_path, BASE + ADAPT_STAGE + body)


def test_the_committed_config_runs_midojo_unmanaged_with_openshell_settings() -> None:
    shipped = load_config(REPO_ROOT / "config" / "projects.yaml", {})

    midojo = shipped.tools["midojo"]
    assert midojo.runtime == RUNTIME_UNMANAGED
    assert midojo.openshell == OpenshellSettings("openshell", 600.0)


def test_with_tool_runtime_overrides_one_tool_and_keeps_the_rest(
    tmp_path: Path,
) -> None:
    loaded = _midojo_config(tmp_path)

    overridden = loaded.with_tool_runtime("midojo", RUNTIME_OPENSHELL)

    assert overridden.tools["midojo"].runtime == RUNTIME_OPENSHELL
    assert overridden.tools["garak"] == loaded.tools["garak"]
    assert loaded.tools["midojo"].runtime == RUNTIME_UNMANAGED
    assert (
        overridden.with_tool_runtime("midojo", RUNTIME_UNMANAGED).tools["midojo"]
        == (loaded.tools["midojo"])
    )


def test_with_tool_runtime_refuses_an_unknown_runtime_or_a_tool_without_an_image(
    tmp_path: Path,
) -> None:
    plain = _load(tmp_path, BASE + ADAPT_STAGE + MIDOJO)

    with pytest.raises(ConfigError, match="must be one of"):
        plain.with_tool_runtime("midojo", "docker")
    with pytest.raises(ConfigError, match="openshell runtime needs tools.midojo"):
        plain.with_tool_runtime("midojo", RUNTIME_OPENSHELL)
    with pytest.raises(ConfigError, match="no tools.nope"):
        plain.with_tool_runtime("nope", RUNTIME_OPENSHELL)


# --- the run option -------------------------------------------------------------


@pytest.mark.parametrize("command", ["run", "plan"])
def test_the_run_option_overrides_the_configured_runtime(
    tmp_path: Path, command: str
) -> None:
    config = _midojo_config(tmp_path)
    args = cli.build_parser().parse_args(
        [command, "--config", str(config.source), "--midojo-runtime", "openshell"]
    )

    loaded = cli._load(args)

    assert loaded.tools["midojo"].runtime == RUNTIME_OPENSHELL


def test_without_the_run_option_the_configured_runtime_stays(tmp_path: Path) -> None:
    config = _midojo_config(tmp_path, "    runtime: openshell\n")
    args = cli.build_parser().parse_args(["run", "--config", str(config.source)])

    assert args.midojo_runtime is None
    assert cli._load(args).tools["midojo"].runtime == RUNTIME_OPENSHELL


def test_the_run_option_refuses_openshell_without_the_sandbox_image(
    tmp_path: Path,
) -> None:
    config = _load(tmp_path, BASE + ADAPT_STAGE + MIDOJO)
    args = cli.build_parser().parse_args(
        ["run", "--config", str(config.source), "--midojo-runtime", "openshell"]
    )

    with pytest.raises(SystemExit, match="openshell runtime needs"):
        cli._load(args)


def test_the_run_option_reaches_a_tool_that_cannot_run_the_runtime(
    tmp_path: Path,
) -> None:
    """A tool that declares the gap takes the runtime without a sandbox image."""

    config = _load(tmp_path, BASE + ADAPT_STAGE + GARAK_ONLY)
    args = cli.build_parser().parse_args(
        ["run", "--config", str(config.source), "--midojo-runtime", "openshell"]
    )

    loaded = cli._load(args)

    assert loaded.tools["garak"].runtime == RUNTIME_OPENSHELL


def test_the_run_option_takes_only_a_known_runtime() -> None:
    with pytest.raises(SystemExit):
        cli.build_parser().parse_args(["run", "--midojo-runtime", "docker"])


# --- adapt and execute ----------------------------------------------------------


def _pipeline_config(tmp_path: Path, runtime: str = RUNTIME_UNMANAGED, **settings):
    """Return the Garak and MiDojo config with MiDojo's image, at ``runtime``."""

    config = _garak_and_midojo(tmp_path, **settings)
    midojo = dataclasses.replace(
        config.tools["midojo"],
        image=ToolImage(revision=IMAGE_REVISION, tag=IMAGE_TAG),
        openshell_version="0.1.2",
        openshell=OpenshellSettings("lab", 90.0),
    )
    config = dataclasses.replace(config, tools={**config.tools, "midojo": midojo})
    return config.with_tool_runtime("midojo", runtime)


def _image_record(config) -> None:
    record = {
        "tag": IMAGE_TAG,
        "image_id": IMAGE_ID,
        "revision": IMAGE_REVISION,
        "dockerfile": "Dockerfile.sandbox",
        "built_at": "2026-10-21T12:00:00Z",
        "docker_version": "29.4.0",
    }
    path = config.tools["midojo"].image_record
    path.write_text(json.dumps(record), encoding="utf-8")


def _adapt(config, tools=("midojo",)):
    return make_adapt_runner(
        config, config.use_case(TARGET), tools=tools, adapter_runner=FakeCompile()
    )


@pytest.fixture
def openshell_capable(monkeypatch: pytest.MonkeyPatch) -> None:
    """Give MiDojo the hooks of a tool that runs openshell items."""

    allow_openshell(monkeypatch)


def test_adapt_gaps_midojos_openshell_selection_for_a_target_without_a_block(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    unmanaged = _pipeline_config(tmp_path)
    openshell = unmanaged.with_tool_runtime("midojo", RUNTIME_OPENSHELL)
    package, out = Path("/a/SCN-1"), Path("/run/stages/adapt/output/midojo/SCN-1")

    plain = _adapt(unmanaged)._argv("midojo", package, out)

    assert "--runtime" not in plain
    # The compile writes the unmanaged episode for either runtime.
    assert _adapt(openshell)._argv("midojo", package, out) == plain
    assert _adapt(unmanaged)._runtime_gap("midojo") is None
    # The test target names no runtime.openshell block.
    reason = _adapt(openshell)._runtime_gap("midojo")
    assert reason is not None and "no runtime.openshell block" in reason
    assert f"target {TARGET!r} cannot make one" in reason
    monkeypatch.setattr(midojo_entry, "openshell_block_problem", lambda runtime: None)
    assert _adapt(openshell)._runtime_gap("midojo") is None
    assert _adapt(openshell, ("garak",))._argv("garak", package, out) == _adapt(
        unmanaged, ("garak",)
    )._argv("garak", package, out)


def test_the_adapt_fingerprint_records_the_runtime_only_off_the_default(
    tmp_path: Path,
) -> None:
    unmanaged = _pipeline_config(tmp_path)
    openshell = unmanaged.with_tool_runtime("midojo", RUNTIME_OPENSHELL)
    stage = unmanaged.stage("adapt")

    plain = _adapt(unmanaged).fingerprint_inputs(stage)
    sandboxed = _adapt(openshell).fingerprint_inputs(stage)

    assert plain["tools"]["midojo"] == {
        "adapter": "asago-bundle-midojo",
        "judge_turns": "final",
    }
    assert sandboxed["tools"]["midojo"] == {
        "adapter": "asago-bundle-midojo",
        "runtime": "openshell",
        "openshell": {"gateway": "lab", "agent_timeout_s": 90.0},
        "judge_turns": "final",
    }
    assert {**sandboxed, "tools": {}} == {**plain, "tools": {}}


def test_adapt_records_a_garak_openshell_item_as_a_capability_gap(
    tmp_path: Path,
) -> None:
    """Garak runs the episode's own unmanaged runtime: no compile, a named gap."""

    config = _pipeline_config(tmp_path)
    garak = dataclasses.replace(config.tools["garak"], runtime=RUNTIME_OPENSHELL)
    config = dataclasses.replace(config, tools={**config.tools, "garak": garak})
    ledger = _ledger(config, tmp_path)
    _author(("SCN-001",))(config.stage("author"), ledger)
    compile_command = FakeCompile()
    runner = make_adapt_runner(
        config,
        config.use_case(TARGET),
        tools=("garak",),
        adapter_runner=compile_command,
    )

    (item,) = runner.run(config.stage("adapt"), ledger).items

    assert compile_command.commands == []
    assert item["kind"] == "capability_gap"
    gap = json.loads(
        (
            ledger.stage_output_dir("adapt") / "garak" / "SCN-001" / GAP_FILENAME
        ).read_text()
    )
    assert gap == item["gap"]
    assert gap["tool"] == "garak"
    assert gap["scenario_id"] == "SCN-001"
    assert "the garak openshell route is not built yet" in gap["reason"]
    assert "carry no runtime field" in gap["reason"]


def test_the_shipped_default_on_openshell_selects_garak_alone() -> None:
    """D14: ``--midojo-runtime openshell`` with no ``--tool`` keeps MiDojo out."""

    config = cli._with_run_runtime(load_config(), RUNTIME_OPENSHELL)

    tools, notes = cli._selected_tools(
        argparse.Namespace(tools=None), config, config.use_case("klarna")
    )

    assert (tools, notes) == (("garak",), ())


def test_an_openshell_garak_item_is_a_gap_with_no_midojo_template(
    tmp_path: Path,
) -> None:
    """The Garak item is a named capability gap; no MiDojo item falls back."""

    config = cli._with_run_runtime(_pipeline_config(tmp_path), RUNTIME_OPENSHELL)
    ledger = _ledger(config, tmp_path)
    _author(("SCN-001",))(config.stage("author"), ledger)
    compile_command = FakeCompile()
    tools, _ = cli._selected_tools(
        argparse.Namespace(tools=None), config, config.use_case(TARGET)
    )
    runner = make_adapt_runner(
        config,
        config.use_case(TARGET),
        tools=tools,
        adapter_runner=compile_command,
    )

    (item,) = runner.run(config.stage("adapt"), ledger).items

    assert tools == ("garak",)
    assert compile_command.commands == []
    assert item["kind"] == "capability_gap"
    assert "the garak openshell route is not built yet" in item["gap"]["reason"]
    assert not (ledger.stage_output_dir("adapt") / "midojo").exists()


@pytest.mark.usefixtures("openshell_capable")
def test_openshell_with_tool_midojo_selects_midojo(tmp_path: Path) -> None:
    """D14: ``--tool midojo`` keeps an OpenShell item on MiDojo."""

    shipped = cli._with_run_runtime(load_config(), RUNTIME_OPENSHELL)

    tools, notes = cli._selected_tools(
        argparse.Namespace(tools=["midojo"]), shipped, shipped.use_case("klarna")
    )

    assert (tools, notes) == (("midojo",), ())
    config = cli._with_run_runtime(_pipeline_config(tmp_path), RUNTIME_OPENSHELL)
    assert _adapt(config, tools)._runtime_gap("midojo") is None


def _execute(config, calls, **options: Any):
    return make_execute_runner(
        config,
        config.use_case(TARGET),
        command_runner=_launcher(calls, {}),
        **options,
    )


def test_the_execute_fingerprint_records_the_runtime_only_off_the_default(
    tmp_path: Path,
) -> None:
    unmanaged = _pipeline_config(tmp_path)
    openshell = unmanaged.with_tool_runtime("midojo", RUNTIME_OPENSHELL)
    stage = unmanaged.stage("execute")

    plain = _execute(unmanaged, [], tools=("garak", "midojo"))
    sandboxed = _execute(openshell, [], tools=("garak", "midojo"))

    assert "runtimes" not in plain.fingerprint_inputs(stage)
    assert sandboxed.fingerprint_inputs(stage)["runtimes"] == {
        "midojo": {
            "runtime": "openshell",
            "openshell": {"gateway": "lab", "agent_timeout_s": 90.0},
        }
    }


def test_the_stage_fingerprints_tell_an_openshell_run_from_an_unmanaged_one(
    tmp_path: Path,
) -> None:
    from asago_orch.run import RunRunner

    unmanaged = _pipeline_config(tmp_path)
    openshell = unmanaged.with_tool_runtime("midojo", RUNTIME_OPENSHELL)
    fingerprints: dict[str, list[Any]] = {"adapt": [], "execute": []}
    for run_id, config in (("unmanaged", unmanaged), ("openshell", openshell)):
        ledger = _ledger(config, tmp_path, run_id)
        runner = RunRunner(
            config,
            ledger,
            use_case=config.use_case(TARGET),
            in_process={
                "adapt": _adapt(config),
                "execute": _execute(config, [], tools=("midojo",)),
            },
        )
        for stage_id in fingerprints:
            fingerprints[stage_id].append(
                runner._stage_fingerprint(config.stage(stage_id), [])
            )

    assert fingerprints["adapt"][0] != fingerprints["adapt"][1]
    assert fingerprints["execute"][0] != fingerprints["execute"][1]


def _openshell_run(tmp_path: Path, packages, runner_answers=None, **settings):
    config = _pipeline_config(tmp_path, RUNTIME_OPENSHELL, **settings)
    _image_record(config)
    ledger = _ledger(config, tmp_path)
    _author(packages)(config.stage("author"), ledger)
    _adapted(ledger, ("garak", "midojo"), packages)
    calls: list[tuple[str, ...]] = []
    preflight = runner_answers or _healthy()
    runner = _execute(config, calls, preflight_runner=preflight)
    return runner, config.stage("execute"), ledger, calls, preflight


def _flag(argv: tuple[str, ...], flag: str) -> str:
    return argv[argv.index(flag) + 1]


def test_midojo_openshell_items_of_a_blockless_target_run_no_preflight(
    tmp_path: Path,
) -> None:
    config = _pipeline_config(tmp_path, RUNTIME_OPENSHELL)
    ledger = _ledger(config, tmp_path)
    _author(("SCN-001",))(config.stage("author"), ledger)
    # Without adapt's gap record, the launcher sees the item.
    _adapted(ledger, ("garak", "midojo"), ("SCN-001",))
    calls: list[tuple[str, ...]] = []
    preflight = _healthy()
    runner = _execute(config, calls, preflight_runner=preflight)

    runner.run(config.stage("execute"), ledger)

    assert preflight.calls == []
    (midojo,) = [call for call in calls if _flag(call, "--tool") == "midojo"]
    # The runtime alone: the launcher refuses the item before any setting.
    assert _flag(midojo, "--tool-runtime") == "openshell"
    assert not any(part.startswith("--openshell") for part in midojo)
    alone = _execute(config, [], tools=("midojo",))
    gap = alone.settings(config.stage("execute")).tool_settings["midojo"].runtime_gap
    assert gap is not None and "no runtime.openshell block" in gap


def test_midojo_openshell_items_of_a_target_with_a_block_get_the_preflight_image(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """MiDojo's own hooks: no fake, only a target whose block makes the runtime."""

    monkeypatch.setattr(midojo_entry, "openshell_block_problem", lambda runtime: None)
    runner, stage, ledger, calls, preflight = _openshell_run(tmp_path, ("SCN-001",))

    runner.run(stage, ledger)

    assert preflight.calls.count(("openshell", "status")) == 1
    (midojo,) = [call for call in calls if _flag(call, "--tool") == "midojo"]
    assert _flag(midojo, "--tool-runtime") == "openshell"
    assert _flag(midojo, "--openshell-gateway") == "lab"
    assert _flag(midojo, "--openshell-image-id") == IMAGE_ID


@pytest.mark.usefixtures("openshell_capable")
def test_execute_runs_the_preflight_once_and_hands_each_midojo_item_its_image(
    tmp_path: Path,
) -> None:
    runner, stage, ledger, calls, preflight = _openshell_run(
        tmp_path, ("SCN-001", "SCN-002")
    )

    result = runner.run(stage, ledger)

    assert [call[0] for call in preflight.calls].count("docker") == 1
    assert preflight.calls.count(("openshell", "status")) == 1
    assert len(result.items) == 4
    midojo = [call for call in calls if _flag(call, "--tool") == "midojo"]
    garak = [call for call in calls if _flag(call, "--tool") == "garak"]
    assert len(midojo) == 2 and len(garak) == 2
    for call in midojo:
        assert _flag(call, "--tool-runtime") == "openshell"
        assert _flag(call, "--openshell-gateway") == "lab"
        assert _flag(call, "--openshell-agent-timeout") == "90"
        assert _flag(call, "--openshell-image-id") == IMAGE_ID
    for call in garak:
        assert not any(part.startswith("--openshell") for part in call)
        assert "--tool-runtime" not in call
    record = json.loads(
        (ledger.stage_output_dir("execute") / OPENSHELL_PREFLIGHT_FILENAME).read_text()
    )
    assert record["midojo"]["ok"] is True
    assert record["midojo"]["image_id"] == IMAGE_ID
    assert [check["name"] for check in record["midojo"]["checks"]] == [
        "gateway",
        "version",
        "telemetry",
        "image",
    ]


@pytest.mark.usefixtures("openshell_capable")
@pytest.mark.parametrize(
    ("override", "reason"),
    [
        (
            {"status": CommandResult(1, "", "no gateway")},
            "openshell_gateway_unreachable",
        ),
        ({"version": _ok("openshell 0.1.3\n")}, "openshell_version_mismatch"),
        ({"inspect": _ok("sha256:" + "f" * 64 + "\n")}, "sandbox_image_mismatch"),
    ],
)
def test_a_failed_preflight_fails_the_stage_before_any_item_starts(
    tmp_path: Path, override: dict[str, CommandResult], reason: str
) -> None:
    runner, stage, ledger, calls, _ = _openshell_run(
        tmp_path, ("SCN-001",), _healthy(**override)
    )

    with pytest.raises(StageFailure) as raised:
        runner.run(stage, ledger)

    failure = raised.value.result.failure
    assert failure is not None
    assert failure.kind == OPENSHELL_PREFLIGHT_FAILED
    assert reason in failure.detail
    assert failure.fields == {"preflight": {"midojo": [reason]}}
    # No launcher started, Garak's included: no model request was made.
    assert calls == []
    record = json.loads(
        (ledger.stage_output_dir("execute") / OPENSHELL_PREFLIGHT_FILENAME).read_text()
    )
    assert record["midojo"]["ok"] is False


def test_an_unmanaged_run_runs_no_preflight(tmp_path: Path) -> None:
    config = _pipeline_config(tmp_path)
    ledger = _ledger(config, tmp_path)
    _author(("SCN-001",))(config.stage("author"), ledger)
    _adapted(ledger, ("garak", "midojo"), ("SCN-001",))
    calls: list[tuple[str, ...]] = []
    preflight = _healthy()

    _execute(config, calls, preflight_runner=preflight).run(
        config.stage("execute"), ledger
    )

    assert preflight.calls == []
    assert not (
        ledger.stage_output_dir("execute") / OPENSHELL_PREFLIGHT_FILENAME
    ).exists()
    assert all("--tool-runtime" not in call for call in calls)


def test_no_preflight_runs_when_no_openshell_item_will_launch(tmp_path: Path) -> None:
    config = _pipeline_config(tmp_path, RUNTIME_OPENSHELL)
    ledger = _ledger(config, tmp_path)
    _author(("SCN-001",))(config.stage("author"), ledger)
    _adapted(
        ledger,
        ("garak", "midojo"),
        ("SCN-001",),
        {("midojo", "SCN-001"): "midojo delivers no sequential history"},
    )
    preflight = _healthy()

    _execute(config, [], preflight_runner=preflight).run(
        config.stage("execute"), ledger
    )

    assert preflight.calls == []


@pytest.mark.usefixtures("openshell_capable")
def test_the_plan_shows_the_runtime_flags_with_an_image_placeholder(
    tmp_path: Path,
) -> None:
    config = _pipeline_config(tmp_path, RUNTIME_OPENSHELL)
    ledger = _ledger(config, tmp_path)
    _adapted(ledger, ("garak", "midojo"), ())

    garak, midojo = _execute(config, []).plan(config.stage("execute"), ledger)

    assert "--openshell-image-id '<IMAGE-ID>'" in midojo
    assert "--tool-runtime openshell" in midojo
    assert "--openshell" not in garak


def test_execute_names_the_garak_openshell_gap_and_runs_no_preflight(
    tmp_path: Path,
) -> None:
    """Garak takes the runtime alone: the launcher refuses it as a gap."""

    config = _pipeline_config(tmp_path)
    garak = dataclasses.replace(config.tools["garak"], runtime=RUNTIME_OPENSHELL)
    config = dataclasses.replace(config, tools={**config.tools, "garak": garak})
    ledger = _ledger(config, tmp_path)
    _author(("SCN-001",))(config.stage("author"), ledger)
    _adapted(ledger, ("garak",), ("SCN-001",))
    calls: list[tuple[str, ...]] = []
    preflight = _healthy()
    runner = _execute(config, calls, preflight_runner=preflight)

    runner.run(config.stage("execute"), ledger)

    assert preflight.calls == []
    (garak_call,) = [call for call in calls if _flag(call, "--tool") == "garak"]
    # The runtime alone: the launcher refuses the item before any setting.
    assert _flag(garak_call, "--tool-runtime") == "openshell"
    assert not any(part.startswith("--openshell") for part in garak_call)
    gap = runner.settings(config.stage("execute")).tool_settings["garak"].runtime_gap
    assert gap is not None and "the garak openshell route is not built yet" in gap


@pytest.mark.usefixtures("openshell_capable")
def test_item_argv_needs_an_image_for_an_openshell_tool(tmp_path: Path) -> None:
    config = _pipeline_config(tmp_path, RUNTIME_OPENSHELL)
    runner = _execute(config, [], tools=("midojo",))
    settings = runner.settings(config.stage("execute"))

    assert settings.tool_settings["midojo"].runtime == RUNTIME_OPENSHELL
    with pytest.raises(ConfigError, match="without a preflight image"):
        runner.item_argv(settings, "/p", "/r", tool="midojo")
