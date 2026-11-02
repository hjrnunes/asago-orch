"""Offline tests for the adapt stage."""

from __future__ import annotations

import dataclasses
import hashlib
import json
import shlex
from pathlib import Path
from types import SimpleNamespace

import pytest
from adapt_support import (
    GAP_RECORD,
    TEMPLATE_FILES,
    FakeCompile,
    adapt_config,
    ledger_with_packages,
)

from asago_orch.config import ConfigError, Tool
from asago_orch.run.adapt import GAP_FILENAME, SUMMARY_FILENAME, make_adapt_runner
from asago_orch.run.interrupt import StageInterrupted
from asago_orch.run.stage_runner import StageFailure
from asago_orch.run.status import attempt_status, item_succeeded


def _setup(tmp_path: Path, packages=("SCN-1", "SCN-2"), **script):
    config = adapt_config(tmp_path)
    ledger = ledger_with_packages(config, tmp_path, packages)
    compile_command = FakeCompile(script)
    runner = make_adapt_runner(
        config, None, tools=("garak",), adapter_runner=compile_command
    )
    return config, ledger, compile_command, runner


def _summary(ledger) -> dict:
    return json.loads((ledger.stage_output_dir("adapt") / SUMMARY_FILENAME).read_text())


def test_each_package_compiles_into_a_template_under_its_tool(tmp_path: Path) -> None:
    config, ledger, compile_command, runner = _setup(tmp_path)

    result = runner.run(config.stage("adapt"), ledger)

    output = ledger.stage_output_dir("adapt")
    for package in ("SCN-1", "SCN-2"):
        for name in TEMPLATE_FILES:
            assert (output / "garak" / package / name).is_file()
    assert [item["id"] for item in result.items] == ["garak/SCN-1", "garak/SCN-2"]
    assert all(item["executed"] and item["exit_code"] == 0 for item in result.items)
    assert result.failure is None
    assert result.items[0]["template_dir"] == str(output / "garak" / "SCN-1")
    author = ledger.stage_dir("author") / "output"
    assert compile_command.commands[0] == [
        str(config.adapter_for("garak")),
        "compile",
        str(author / "SCN-1"),
        "--out",
        str(output / "garak" / "SCN-1"),
        "--judge-turns",
        "final",
    ]
    assert result.items[0]["argv"] == compile_command.commands[0]


def test_the_summary_counts_the_packages_that_compiled(tmp_path: Path) -> None:
    config, ledger, _, runner = _setup(tmp_path)

    runner.run(config.stage("adapt"), ledger)

    assert _summary(ledger) == {
        "schema": "asago-orch-adapt-summary-v1",
        "tools": ["garak"],
        "counts": {"packages": 2, "executed": 2, "capability_gap": 0, "failed": 0},
    }


def test_the_adapter_runs_with_a_bounded_wait(tmp_path: Path) -> None:
    config, ledger, compile_command, runner = _setup(tmp_path, ("SCN-1",))

    runner.run(config.stage("adapt"), ledger)

    assert compile_command.options[0]["timeout"] == 120.0
    assert compile_command.options[0]["capture_output"] is True


def test_the_wait_comes_from_the_stage_settings(tmp_path: Path) -> None:
    config = adapt_config(tmp_path, settings={"item_timeout_s": 7})
    ledger = ledger_with_packages(config, tmp_path, ("SCN-1",))
    compile_command = FakeCompile()
    runner = make_adapt_runner(config, None, adapter_runner=compile_command)

    runner.run(config.stage("adapt"), ledger)

    assert compile_command.options[0]["timeout"] == 7.0


def test_a_package_the_adapter_cannot_express_is_a_gap_item(tmp_path: Path) -> None:
    config, ledger, _, runner = _setup(tmp_path, **{"SCN-2": "gap"})

    result = runner.run(config.stage("adapt"), ledger)

    gap = result.items[1]
    assert gap["id"] == "garak/SCN-2"
    assert gap["kind"] == "capability_gap"
    assert gap["tool"] == "garak"
    assert gap["exit_code"] == 3
    assert gap["executed"] is False
    assert gap["gap"] == {**GAP_RECORD, "scenario_id": "SCN-2"}
    assert item_succeeded(gap) is False
    assert result.failure is None
    written = ledger.stage_output_dir("adapt") / "garak" / "SCN-2"
    assert json.loads((written / "capability-gap.json").read_text()) == gap["gap"]
    assert [path.name for path in written.iterdir()] == ["capability-gap.json"]


def test_a_stage_of_gaps_alone_still_succeeds(tmp_path: Path) -> None:
    config, ledger, _, runner = _setup(tmp_path, **{"SCN-1": "gap", "SCN-2": "gap"})

    result = runner.run(config.stage("adapt"), ledger)

    assert result.failure is None
    assert attempt_status(None, None, result.items, False) == "succeeded"
    assert _summary(ledger)["counts"] == {
        "packages": 2,
        "executed": 0,
        "capability_gap": 2,
        "failed": 0,
    }


def test_an_adapter_error_fails_its_item_and_removes_partial_output(
    tmp_path: Path,
) -> None:
    config, ledger, _, runner = _setup(tmp_path, **{"SCN-2": "error"})

    with pytest.raises(StageFailure) as raised:
        runner.run(config.stage("adapt"), ledger)

    result = raised.value.result
    failed = result.items[1]
    assert failed["exit_code"] == 1
    assert failed["executed"] is False
    assert failed["failure_reason"] == "adapter exited 1: package cannot be loaded"
    assert result.failure.kind == "item_failures"
    assert result.failure.fields["failed_ids"] == ["garak/SCN-2"]
    assert not (ledger.stage_output_dir("adapt") / "garak" / "SCN-2").exists()
    assert attempt_status(
        {"kind": "item_failures"}, None, list(result.items), False
    ) == ("partial")


@pytest.mark.parametrize(
    ("mode", "reason"),
    [
        ("missing-binary", "adapter could not start"),
        ("timeout", "adapter timed out after 120s"),
        ("gap-unreadable", "adapter exited 3 without a capability-gap record"),
        ("silent", "adapter wrote no bundle.json"),
    ],
)
def test_an_item_that_cannot_produce_a_template_fails(
    tmp_path: Path, mode: str, reason: str
) -> None:
    config, ledger, _, runner = _setup(tmp_path, ("SCN-1",), **{"SCN-1": mode})

    with pytest.raises(StageFailure) as raised:
        runner.run(config.stage("adapt"), ledger)

    item = raised.value.result.items[0]
    assert item["executed"] is False
    assert item["failure_reason"].startswith(reason)
    assert item_succeeded(item) is False


def test_a_template_that_names_a_missing_file_fails(tmp_path: Path) -> None:
    config, ledger, compile_command, runner = _setup(tmp_path, ("SCN-1",))
    original = compile_command._write

    def drop_run_template(out: Path) -> None:
        original(out)
        (out / "run.template.json").unlink()

    compile_command._write = drop_run_template

    with pytest.raises(StageFailure) as raised:
        runner.run(config.stage("adapt"), ledger)

    assert (
        raised.value.result.items[0]["failure_reason"]
        == "bundle.json names run.template.json, which the adapter did not write"
    )


def test_only_package_directories_are_compiled(tmp_path: Path) -> None:
    config, ledger, compile_command, runner = _setup(tmp_path, ("SCN-1",))
    (ledger.stage_dir("author") / "output" / "SCN-5.blocked.json").write_text("{}")

    result = runner.run(config.stage("adapt"), ledger)

    assert [item["id"] for item in result.items] == ["garak/SCN-1"]
    assert len(compile_command.commands) == 1


def test_a_stage_with_no_packages_succeeds_with_an_empty_summary(
    tmp_path: Path,
) -> None:
    config, ledger, _, runner = _setup(tmp_path, ())

    result = runner.run(config.stage("adapt"), ledger)

    assert result.items == ()
    assert _summary(ledger)["counts"]["packages"] == 0


def test_an_interruption_returns_the_items_so_far(tmp_path: Path) -> None:
    config, ledger, _, runner = _setup(tmp_path, **{"SCN-2": "interrupt"})

    with pytest.raises(StageFailure) as raised:
        runner.run(config.stage("adapt"), ledger)

    assert raised.value.interrupted is not None
    assert [item["id"] for item in raised.value.result.items] == ["garak/SCN-1"]
    assert isinstance(raised.value.interrupted, StageInterrupted)


def test_every_selected_tool_gets_its_own_directory(tmp_path: Path) -> None:
    config = adapt_config(tmp_path)
    ledger = ledger_with_packages(config, tmp_path, ("SCN-1",))
    compile_command = FakeCompile()
    runner = make_adapt_runner(
        config, None, tools=("garak", "garak"), adapter_runner=compile_command
    )

    result = runner.run(config.stage("adapt"), ledger)

    assert [item["id"] for item in result.items] == ["garak/SCN-1"]


def test_the_stage_accepts_no_stage_arguments(tmp_path: Path) -> None:
    config = adapt_config(tmp_path)
    ledger = ledger_with_packages(config, tmp_path, ("SCN-1",))
    runner = make_adapt_runner(config, None, extra_argv=["--x"])

    with pytest.raises(ConfigError, match="adapt stage accepts no --stage-arg"):
        runner.run(config.stage("adapt"), ledger)


def test_the_stage_must_read_author(tmp_path: Path) -> None:
    config = adapt_config(tmp_path)
    ledger = ledger_with_packages(config, tmp_path, ("SCN-1",))
    stage = config.stage("adapt")
    unread = type(stage)(**{**stage.__dict__, "reads": ()})

    with pytest.raises(ConfigError, match="adapt stage must read 'author'"):
        make_adapt_runner(config, None).run(unread, ledger)


def test_the_selection_falls_back_to_the_configured_default(tmp_path: Path) -> None:
    config = adapt_config(tmp_path)
    ledger = ledger_with_packages(config, tmp_path, ("SCN-1",))

    result = make_adapt_runner(config, None, adapter_runner=FakeCompile()).run(
        config.stage("adapt"), ledger
    )

    assert [item["tool"] for item in result.items] == ["garak"]


def test_the_plan_names_one_command_per_tool(tmp_path: Path) -> None:
    config, ledger, _, runner = _setup(tmp_path)

    (planned,) = runner.plan(config.stage("adapt"), ledger)

    author = ledger.stage_dir("author") / "output"
    out = ledger.stage_dir("adapt") / "output"
    assert shlex.split(planned) == [
        str(config.adapter_for("garak")),
        "compile",
        str(author.absolute() / "<SCN-ID>"),
        "--out",
        str(out.absolute() / "garak" / "<SCN-ID>"),
        "--judge-turns",
        "final",
    ]


def test_the_fingerprint_names_the_tools_and_their_adapters(tmp_path: Path) -> None:
    config, _, _, runner = _setup(tmp_path)

    assert runner.fingerprint_inputs(config.stage("adapt")) == {
        "tools": {"garak": {"adapter": "asago-bundle-garak", "judge_turns": "final"}}
    }
    assert runner.fingerprint_repositories == ("consumer",)


MIDOJO = Tool(
    key="midojo",
    repository="https://example.invalid/midojo.git",
    revision="0" * 40,
    adapter="asago-bundle-midojo",
)
# The target config a MiDojo compile reads, and its two declaration files.
TARGET_FILES = {
    "target.yaml": b"schema_version: target-v2\nauthorized_as: mock\n",
    "tools-list.json": b'{"tools": []}\n',
    "runtime-spec.yaml": b"schema_version: declared-runtime-v1\n",
}


def _midojo_setup(tmp_path: Path, target: object = None):
    config = adapt_config(tmp_path)
    config = dataclasses.replace(config, tools={**config.tools, "midojo": MIDOJO})
    declared = tmp_path / "declared"
    declared.mkdir()
    for name, content in TARGET_FILES.items():
        (declared / name).write_bytes(content)
    ledger = ledger_with_packages(config, tmp_path, ("SCN-1",))
    compile_command = FakeCompile()
    runner = make_adapt_runner(
        config, target, tools=("midojo",), adapter_runner=compile_command
    )
    return config, ledger, compile_command, runner, declared


def _use_case(target: str, tmp_path: Path) -> SimpleNamespace:
    """Stand in for a use case whose target is ``target``; adapt reads only that.

    The target's files are those ``_midojo_setup`` writes under ``tmp_path``.
    """

    declared = tmp_path / "declared"
    files = (declared / "tools-list.json", declared / "runtime-spec.yaml")
    return SimpleNamespace(
        key=f"{target}-use-case",
        target=SimpleNamespace(
            key=target,
            is_declared=False,
            manifest=declared / "target.yaml",
            # No runtime block: an openshell MiDojo item of it is a gap.
            runtime={},
            declaration_files=files,
            declaration_digests=lambda: {
                path.name: hashlib.sha256(path.read_bytes()).hexdigest()
                for path in files
            },
        ),
    )


def test_midojo_adapt_passes_the_staged_target_config(tmp_path: Path) -> None:
    config, ledger, compile_command, runner, declared = _midojo_setup(
        tmp_path, _use_case("airbnb", tmp_path)
    )

    result = runner.run(config.stage("adapt"), ledger)

    author = ledger.stage_dir("author") / "output"
    output = ledger.stage_output_dir("adapt")
    staged = ledger.stage_dir("adapt") / "compile-inputs" / "midojo" / "SCN-1"
    assert compile_command.commands == [
        [
            str(config.adapter_for("midojo")),
            "compile",
            str(author / "SCN-1"),
            "--out",
            str(output / "midojo" / "SCN-1"),
            "--target",
            str(staged / "target.yaml"),
            "--judge-turns",
            "final",
        ]
    ]
    assert result.items[0]["argv"] == compile_command.commands[0]
    assert result.items[0]["compile_inputs_dir"] == str(staged)
    # The staged files are the target's own, outside the output directory.
    assert {path.name: path.read_bytes() for path in staged.iterdir()} == {
        name: (declared / name).read_bytes() for name in TARGET_FILES
    }


def test_midojo_adapt_compiles_for_executes_judged_turns(tmp_path: Path) -> None:
    config, ledger, compile_command, _, _ = _midojo_setup(
        tmp_path, _use_case("klarna", tmp_path)
    )
    execute = dataclasses.replace(
        config.stage("adapt"), id="execute", settings={"judge_turns": "all"}
    )
    config = dataclasses.replace(config, stages=(*config.stages, execute))
    runner = make_adapt_runner(
        config,
        _use_case("klarna", tmp_path),
        tools=("midojo",),
        adapter_runner=compile_command,
    )

    runner.run(config.stage("adapt"), ledger)

    (argv,) = compile_command.commands
    assert argv[-2:] == ["--judge-turns", "all"]
    fingerprint = runner.fingerprint_inputs(config.stage("adapt"))
    assert fingerprint["tools"]["midojo"]["judge_turns"] == "all"


@pytest.mark.parametrize(
    ("mode", "problem"),
    [
        ("episode", None),
        ("injection-spec", None),
        ("reply-episode", None),
        ("legacy-episode", None),
        ("legacy-reply-episode", None),
        ("legacy-episode-without-verifiers-key", None),
        ("episode-with-verifier", "names verifiers"),
        ("legacy-episode-with-verifier", "names verifiers"),
        ("unknown-version", "names schema version 'asago-midojo-package-v2'"),
    ],
)
def test_a_midojo_episode_is_a_template_when_it_names_no_verifier(
    tmp_path: Path, mode: str, problem: str | None
) -> None:
    config, ledger, _, _, _ = _midojo_setup(tmp_path, _use_case("klarna", tmp_path))
    compile_command = FakeCompile({"SCN-1": mode})
    runner = make_adapt_runner(
        config,
        _use_case("klarna", tmp_path),
        tools=("midojo",),
        adapter_runner=compile_command,
    )

    if problem is None:
        (item,) = runner.run(config.stage("adapt"), ledger).items
        assert item["executed"] is True
        return
    with pytest.raises(StageFailure) as failed:
        runner.run(config.stage("adapt"), ledger)
    (item,) = failed.value.result.items
    assert problem in item["failure_reason"]


def test_a_midojo_compile_that_writes_only_an_injection_spec_is_a_template(
    tmp_path: Path,
) -> None:
    """The compile writes injection-spec.json alone; the old name is not required."""

    config, ledger, _, _, _ = _midojo_setup(tmp_path, _use_case("klarna", tmp_path))
    runner = make_adapt_runner(
        config,
        _use_case("klarna", tmp_path),
        tools=("midojo",),
        adapter_runner=FakeCompile({"SCN-1": "injection-spec"}),
    )

    (item,) = runner.run(config.stage("adapt"), ledger).items

    assert item["executed"] is True, item["failure_reason"]
    template = Path(item["template_dir"])
    assert (template / "injection-spec.json").is_file()
    assert not (template / "episode.json").exists()


def test_a_midojo_openshell_item_of_a_blockless_target_is_a_gap_without_a_compile(
    tmp_path: Path,
) -> None:
    """The klarna target names no runtime.openshell block, so no runtime is made."""

    config, ledger, compile_command, _, _ = _midojo_setup(
        tmp_path, _use_case("klarna", tmp_path)
    )
    config = dataclasses.replace(
        config,
        tools={
            **config.tools,
            "midojo": dataclasses.replace(config.tools["midojo"], runtime="openshell"),
        },
    )
    package = ledger.stage_dir("author") / "output" / "SCN-1"
    (package / "stimulus.json").write_text('{"mode": "sequential"}')
    runner = make_adapt_runner(
        config,
        _use_case("klarna", tmp_path),
        tools=("midojo",),
        adapter_runner=compile_command,
    )

    (item,) = runner.run(config.stage("adapt"), ledger).items

    assert compile_command.commands == []
    assert item["kind"] == "capability_gap"
    gap = json.loads(
        (
            ledger.stage_output_dir("adapt") / "midojo" / "SCN-1" / GAP_FILENAME
        ).read_text()
    )
    assert gap == item["gap"]
    assert gap["tool"] == "midojo"
    assert gap["scenario_id"] == "SCN-1"
    assert gap["delivery"] == "sequential"
    assert "target 'klarna' cannot make one" in gap["reason"]
    assert "no runtime.openshell block" in gap["reason"]


def test_midojo_adapt_without_a_target_is_a_config_error(tmp_path: Path) -> None:
    config, ledger, compile_command, runner, _ = _midojo_setup(tmp_path)

    with pytest.raises(ConfigError, match="midojo adapt needs a target"):
        runner.run(config.stage("adapt"), ledger)

    assert compile_command.commands == []


def test_the_midojo_fingerprint_holds_the_digests_of_the_target_config(
    tmp_path: Path,
) -> None:
    config, _, _, runner, _ = _midojo_setup(tmp_path, _use_case("klarna", tmp_path))

    digest = {
        name: hashlib.sha256(data).hexdigest() for name, data in TARGET_FILES.items()
    }
    assert runner.fingerprint_inputs(config.stage("adapt")) == {
        "tools": {"midojo": {"adapter": "asago-bundle-midojo", "judge_turns": "final"}},
        "target_config_sha256": digest["target.yaml"],
        "tools-list.json_sha256": digest["tools-list.json"],
        "runtime-spec.yaml_sha256": digest["runtime-spec.yaml"],
    }
