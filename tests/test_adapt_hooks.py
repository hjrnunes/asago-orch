"""The adapt stage asks each tool's entry module for its compile needs."""

from __future__ import annotations

import ast
import dataclasses
import hashlib
import sys
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from adapt_support import FakeCompile, adapt_config, ledger_with_packages

from asago_orch.config import (
    RUNTIME_OPENSHELL,
    RUNTIME_UNMANAGED,
    ConfigError,
    Tool,
)
from asago_orch.qualification import tool_entry
from asago_orch.qualification.midojo_entry import stage_midojo_compile_inputs
from asago_orch.qualification.target_inputs import stage_compile_inputs
from asago_orch.qualification.tool_entry import adapt_hooks
from asago_orch.run import adapt as adapt_module
from asago_orch.run.adapt import compile_inputs_dir, make_adapt_runner
from asago_orch.run.stage_runner import StageFailure

FAKE = Tool(
    key="fake",
    repository="https://example.invalid/fake.git",
    revision="0" * 40,
    adapter="asago-bundle-fake",
    entry="fake_entry_module",
)
MIDOJO = Tool(
    key="midojo",
    repository="https://example.invalid/midojo.git",
    revision="0" * 40,
    adapter="asago-bundle-midojo",
)
TARGET_FILES = {
    "target.yaml": b"schema_version: target-v2\nauthorized_as: mock\n",
    "tools-list.json": b'{"tools": []}\n',
    "runtime-spec.yaml": b"schema_version: declared-runtime-v1\n",
}


def _target(key: str, root: Path | None = None) -> SimpleNamespace:
    """Stand in for a live target; with ``root``, its three files live there."""

    root = root or Path("/absent")
    tools, spec = root / "tools-list.json", root / "runtime-spec.yaml"

    def digests() -> dict[str, str]:
        return {
            path.name: hashlib.sha256(path.read_bytes()).hexdigest()
            for path in (tools, spec)
        }

    return SimpleNamespace(
        key=key,
        is_declared=False,
        manifest=root / "target.yaml",
        declaration_files=(tools, spec),
        declaration_digests=digests,
    )


def _use_case(key: str, root: Path | None = None) -> SimpleNamespace:
    """Stand in for a use case whose target has the same key."""

    return SimpleNamespace(key=key, target=_target(key, root))


def _write_target(root: Path) -> Path:
    root.mkdir(parents=True)
    for name, content in TARGET_FILES.items():
        (root / name).write_bytes(content)
    return root


def _staged() -> list[tuple[str, Path]]:
    module: Any = sys.modules["fake_entry_module"]
    return module.STAGED


def _fake_setup(tmp_path: Path, target: object = None):
    config = adapt_config(tmp_path)
    config = dataclasses.replace(config, tools={**config.tools, "fake": FAKE})
    ledger = ledger_with_packages(config, tmp_path, ("SCN-1",))
    compile_command = FakeCompile()
    runner = make_adapt_runner(
        config, target, tools=("fake",), adapter_runner=compile_command
    )
    return config, ledger, compile_command, runner


def test_a_tool_whose_hooks_need_a_target_is_refused_without_one(
    isolated_registry: None, tmp_path: Path
) -> None:
    config, ledger, compile_command, runner = _fake_setup(tmp_path)

    with pytest.raises(ConfigError, match="fake adapt needs a target"):
        runner.run(config.stage("adapt"), ledger)

    assert compile_command.commands == []


def test_extra_compile_options_come_from_the_entry(
    isolated_registry: None, tmp_path: Path
) -> None:
    config, ledger, compile_command, runner = _fake_setup(tmp_path, _use_case("airbnb"))

    runner.run(config.stage("adapt"), ledger)

    inputs = ledger.stage_dir("adapt") / "compile-inputs" / "fake" / "SCN-1"
    assert compile_command.commands[0][5:] == [
        "--fake-target",
        "airbnb",
        "--fake-inputs",
        str(inputs),
    ]


def test_adapt_stages_the_compile_inputs_once_per_item_before_the_compile(
    isolated_registry: None, tmp_path: Path
) -> None:
    config, ledger, compile_command, runner = _fake_setup(tmp_path, _use_case("airbnb"))
    seen: list[int] = []

    def compile_after_staging(argv: list[str], **options: Any) -> Any:
        seen.append(len(_staged()))
        return compile_command(argv, **options)

    runner.adapter_runner = compile_after_staging

    result = runner.run(config.stage("adapt"), ledger)

    inputs = ledger.stage_dir("adapt") / "compile-inputs" / "fake" / "SCN-1"
    assert _staged() == [("airbnb", inputs)]
    # The inputs were staged before the compile ran.
    assert seen == [1]
    (item,) = result.items
    assert item["compile_inputs_dir"] == str(inputs)


def test_the_plan_stages_nothing(isolated_registry: None, tmp_path: Path) -> None:
    config, ledger, _, runner = _fake_setup(tmp_path, _use_case("airbnb"))

    (command,) = runner.plan(config.stage("adapt"), ledger)

    assert "--fake-inputs" in command
    assert "compile-inputs/fake/<SCN-ID>" in command
    assert _staged() == []


def test_inputs_that_cannot_be_staged_fail_the_item_without_a_compile(
    isolated_registry: None, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, ledger, compile_command, runner = _fake_setup(tmp_path, _use_case("airbnb"))
    hooks = adapt_hooks("fake", "fake_entry_module")

    def refuse(target: Any, directory: Path) -> None:
        raise PermissionError(f"cannot write {directory}")

    monkeypatch.setitem(
        tool_entry._ADAPT,
        "fake",
        dataclasses.replace(hooks, stage_compile_inputs=refuse),
    )

    with pytest.raises(StageFailure) as failure:
        runner.run(config.stage("adapt"), ledger)

    (item,) = failure.value.result.items
    assert item["failure_reason"].startswith("adapter inputs could not be staged: ")
    assert "cannot write" in item["failure_reason"]
    assert compile_command.commands == []


def test_compile_inputs_sit_beside_the_output_under_the_stage() -> None:
    out = Path("/run/stages/adapt/output/midojo/SCN-1")

    assert compile_inputs_dir(out) == Path(
        "/run/stages/adapt/compile-inputs/midojo/SCN-1"
    )


def test_extra_fingerprint_inputs_come_from_the_entry(
    isolated_registry: None, tmp_path: Path
) -> None:
    config, _, _, runner = _fake_setup(tmp_path, _use_case("airbnb"))

    assert runner.fingerprint_inputs(config.stage("adapt")) == {
        "tools": {"fake": {"adapter": "asago-bundle-fake"}},
        "fake_target": "airbnb",
    }


def test_the_garak_hooks_pass_the_staged_config_when_a_target_is_set() -> None:
    hooks = adapt_hooks("garak")
    directory = Path("/run/stages/adapt/compile-inputs/garak/SCN-1")

    # A package without a planted item compiles without a target config, so an
    # adapt run without one still compiles the tool.
    assert hooks.needs_target is False
    assert hooks.compile_options is not None
    assert hooks.compile_options(None, directory) == ()
    assert hooks.compile_options(_target("airbnb"), directory) == (
        "--target",
        str(directory / "target.yaml"),
    )
    assert hooks.stage_compile_inputs is stage_compile_inputs
    # Garak runs a planted package's episode through its own probe on the
    # unmanaged runtime: an item of any other runtime is a named gap, so the
    # item is recorded without a compile and no sandbox starts.
    assert hooks.runtime_gap is not None
    assert hooks.runtime_gap(RUNTIME_UNMANAGED, _target("airbnb")) is None
    gap = hooks.runtime_gap(RUNTIME_OPENSHELL, _target("airbnb"))
    assert gap is not None
    assert "garak openshell" in gap
    assert "unmanaged runtime" in gap


def test_the_garak_staging_copies_the_three_files_byte_for_byte(
    tmp_path: Path,
) -> None:
    target = _target("klarna", _write_target(tmp_path / "declared"))
    directory = tmp_path / "compile-inputs" / "garak" / "SCN-1"

    assert stage_compile_inputs(target, directory) is None  # type: ignore[func-returns-value]

    assert {path.name: path.read_bytes() for path in directory.iterdir()} == (
        TARGET_FILES
    )


def test_the_midojo_hooks_need_a_target_and_pass_the_staged_config() -> None:
    hooks = adapt_hooks("midojo")
    directory = Path("/run/stages/adapt/compile-inputs/midojo/SCN-1")

    assert hooks.needs_target is True
    assert hooks.compile_options is not None
    assert hooks.compile_options(_target("airbnb"), directory) == (
        "--target",
        str(directory / "target.yaml"),
    )
    assert hooks.stage_compile_inputs is stage_midojo_compile_inputs


def test_the_midojo_staging_copies_the_three_files_byte_for_byte(
    tmp_path: Path,
) -> None:
    target = _target("klarna", _write_target(tmp_path / "declared"))
    directory = tmp_path / "compile-inputs" / "midojo" / "SCN-1"

    assert stage_midojo_compile_inputs(target, directory) is None  # type: ignore[func-returns-value]

    assert {path.name: path.read_bytes() for path in directory.iterdir()} == (
        TARGET_FILES
    )


def _midojo_config(tmp_path: Path):
    config = adapt_config(tmp_path)
    return dataclasses.replace(config, tools={**config.tools, "midojo": MIDOJO})


def test_the_midojo_fingerprint_is_the_target_config_and_its_declarations(
    tmp_path: Path,
) -> None:
    config = _midojo_config(tmp_path)
    root = _write_target(tmp_path / "declared")
    runner = make_adapt_runner(config, _use_case("klarna", root), tools=("midojo",))

    inputs = runner.fingerprint_inputs(config.stage("adapt"))

    digest = {
        name: hashlib.sha256(data).hexdigest() for name, data in TARGET_FILES.items()
    }
    assert inputs["target_config_sha256"] == digest["target.yaml"]
    assert inputs["tools-list.json_sha256"] == digest["tools-list.json"]
    assert inputs["runtime-spec.yaml_sha256"] == digest["runtime-spec.yaml"]
    assert "midojo_base_sha256" not in inputs


@pytest.mark.parametrize(
    "missing", ["target.yaml", "tools-list.json", "runtime-spec.yaml"]
)
def test_an_unreadable_target_file_is_a_config_error(
    tmp_path: Path, missing: str
) -> None:
    config = _midojo_config(tmp_path)
    root = _write_target(tmp_path / "declared")
    (root / missing).unlink()
    runner = make_adapt_runner(config, _use_case("klarna", root), tools=("midojo",))

    with pytest.raises(ConfigError, match="cannot read the target config"):
        runner.fingerprint_inputs(config.stage("adapt"))


def test_adapt_imports_no_entry_module() -> None:
    tree = ast.parse(Path(adapt_module.__file__).read_text(encoding="utf-8"))
    imported = []
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)

    assert not [
        name for name in imported if name.endswith(("midojo_entry", "garak_entry"))
    ]
