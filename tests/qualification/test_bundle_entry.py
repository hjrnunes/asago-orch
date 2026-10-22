"""The shared bundle entry lives in a neutral module, not in a tool's."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from asago_orch.qualification import midojo_entry
from asago_orch.qualification.bundle_entry import (
    TOOL_PYTHON_SLOT,
    AdapterFailed,
    bundle_commands,
    fill_tool_python,
    runs_tool_python,
)

IMPORT_PREFIX = "garak_"


def test_midojo_entry_imports_no_garak_module() -> None:
    tree = ast.parse(Path(midojo_entry.__file__).read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
            imported.update(alias.name for alias in node.names)

    assert not {
        name
        for name in imported
        if any(part.startswith(IMPORT_PREFIX) for part in name.split("."))
    }


def test_adapter_failed_requires_the_adapter_name() -> None:
    with pytest.raises(TypeError):
        AdapterFailed("compile", 1)  # type: ignore[call-arg]

    failure = AdapterFailed("compile", 1, "no", adapter="asago-bundle-x")
    assert str(failure) == "asago-bundle-x compile exited 1: no"


def test_a_tool_python_slot_is_filled_with_the_interpreter() -> None:
    command = [TOOL_PYTHON_SLOT, "-m", "tool", "--out", "x"]

    assert fill_tool_python(command, Path("/venv/bin/python"), adapter="a") == [
        "/venv/bin/python",
        "-m",
        "tool",
        "--out",
        "x",
    ]


def test_a_command_without_the_slot_runs_as_written_without_an_interpreter() -> None:
    command = ["/opt/tool/run.sh", "--bundle", "b"]

    assert fill_tool_python(command, None, adapter="a") == command


def test_a_slot_with_no_interpreter_is_the_adapters_failure() -> None:
    with pytest.raises(AdapterFailed, match=r"runs \{tool_python\}") as raised:
        fill_tool_python([TOOL_PYTHON_SLOT, "-m", "tool"], None, adapter="a")

    assert raised.value.step == "instantiate"
    assert str(raised.value).startswith("a instantiate exited 0:")


@pytest.mark.parametrize(
    ("command", "runs"),
    [
        ([TOOL_PYTHON_SLOT, "-m", "tool"], True),
        (["env", TOOL_PYTHON_SLOT], True),
        (["prefix-" + TOOL_PYTHON_SLOT, "-m", "tool"], False),
        (["/opt/tool/run.sh"], False),
    ],
)
def test_only_a_whole_part_is_the_slot(command: list[str], runs: bool) -> None:
    assert runs_tool_python(command) is runs
    if not runs:
        assert fill_tool_python(command, None, adapter="a") == command


def test_a_bundles_commands_are_its_entrypoint_and_serve_argv() -> None:
    manifest = {
        "entrypoint": ["run", "{bundle}"],
        "serve": {"argv": ["serve", "--host", "127.0.0.1"], "ready_url": "u"},
        "native_outputs": [TOOL_PYTHON_SLOT],
        "x-tool": {"argv": [TOOL_PYTHON_SLOT]},
    }

    assert bundle_commands(manifest) == [
        ["run", "{bundle}"],
        ["serve", "--host", "127.0.0.1"],
    ]


@pytest.mark.parametrize(
    "manifest",
    [
        {},
        {"entrypoint": "run", "serve": ["argv"]},
        {"entrypoint": ["run", 1], "serve": {"argv": None}},
    ],
)
def test_a_command_that_is_not_a_list_of_strings_is_left_out(
    manifest: dict,
) -> None:
    assert bundle_commands(manifest) == []
