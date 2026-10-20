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

from asago_orch.config import ConfigError, Tool
from asago_orch.qualification import tool_entry
from asago_orch.qualification.tool_entry import AdaptHooks, adapt_hooks
from asago_orch.run import adapt as adapt_module
from asago_orch.run.adapt import make_adapt_runner

FAKE = Tool(
    key="fake",
    repository="https://example.invalid/fake.git",
    revision="0" * 40,
    adapter="asago-bundle-fake",
    entry="fake_entry_module",
)


@pytest.fixture
def isolated_registry(monkeypatch: pytest.MonkeyPatch) -> Any:
    """Keep the fake module's registration, and its import, out of other tests."""

    kept = {k: v for k, v in tool_entry._FACTORIES.items() if k != "fake"}
    monkeypatch.setattr(tool_entry, "_FACTORIES", kept)
    monkeypatch.setattr(tool_entry, "_ADAPT", dict(tool_entry._ADAPT))
    monkeypatch.syspath_prepend(str(Path(__file__).parent / "qualification"))
    sys.modules.pop("fake_entry_module", None)
    yield
    sys.modules.pop("fake_entry_module", None)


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
    config, ledger, compile_command, runner = _fake_setup(
        tmp_path, SimpleNamespace(key="airbnb")
    )

    runner.run(config.stage("adapt"), ledger)

    target_root = config.repository("target").path
    assert compile_command.commands[0][5:] == [
        "--fake-root",
        str(target_root),
        "--fake-target",
        "airbnb",
    ]


def test_extra_fingerprint_inputs_come_from_the_entry(
    isolated_registry: None, tmp_path: Path
) -> None:
    config, _, _, runner = _fake_setup(tmp_path, SimpleNamespace(key="airbnb"))

    assert runner.fingerprint_inputs(config.stage("adapt")) == {
        "tools": {"fake": {"adapter": "asago-bundle-fake"}},
        "fake_root": str(config.repository("target").path),
    }


def test_a_tool_with_default_hooks_adds_nothing(tmp_path: Path) -> None:
    assert adapt_hooks("garak") == AdaptHooks()
    config = adapt_config(tmp_path)
    runner = make_adapt_runner(config, None, tools=("garak",))

    assert runner.fingerprint_inputs(config.stage("adapt")) == {
        "tools": {"garak": {"adapter": "asago-bundle-garak"}}
    }


def test_the_midojo_hooks_need_a_target_and_pass_the_base_and_domain() -> None:
    hooks = adapt_hooks("midojo")

    assert hooks.needs_target is True
    assert hooks.compile_options is not None
    assert hooks.compile_options(Path("/t"), "airbnb") == (
        "--midojo-base",
        str(Path("/t") / "src" / "mini_agents" / "midojo-base.json"),
        "--domain",
        "airbnb",
    )


def test_the_midojo_fingerprint_keeps_its_key(tmp_path: Path) -> None:
    base_bytes = b'{"schema_version": "mini-agents-midojo-base-v1", "targets": {}}\n'
    config = adapt_config(tmp_path)
    config = dataclasses.replace(
        config,
        tools={
            **config.tools,
            "midojo": Tool(
                key="midojo",
                repository="https://example.invalid/midojo.git",
                revision="0" * 40,
                adapter="asago-bundle-midojo",
            ),
        },
    )
    base = tmp_path / "target" / "src" / "mini_agents" / "midojo-base.json"
    base.parent.mkdir(parents=True)
    base.write_bytes(base_bytes)
    runner = make_adapt_runner(config, SimpleNamespace(key="klarna"), tools=("midojo",))

    inputs = runner.fingerprint_inputs(config.stage("adapt"))

    assert inputs["midojo_base_sha256"] == hashlib.sha256(base_bytes).hexdigest()


def test_an_unreadable_midojo_base_is_a_config_error(tmp_path: Path) -> None:
    config = adapt_config(tmp_path)
    config = dataclasses.replace(
        config,
        tools={
            **config.tools,
            "midojo": Tool(
                key="midojo",
                repository="https://example.invalid/midojo.git",
                revision="0" * 40,
                adapter="asago-bundle-midojo",
            ),
        },
    )
    runner = make_adapt_runner(config, SimpleNamespace(key="klarna"), tools=("midojo",))

    with pytest.raises(ConfigError, match="cannot read the target's MiDojo base"):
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
