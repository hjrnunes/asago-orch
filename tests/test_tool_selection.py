"""Tests for tool adapters in the configuration and for choosing the tools."""

from pathlib import Path

import pytest
from config_keys import CONFIG_KEYS_YAML

from asago_orch.config import ConfigError, ProjectsConfig, load_config

REPO_ROOT = Path(__file__).resolve().parents[1]

BASE = (
    "version: 1\n"
    + CONFIG_KEYS_YAML
    + """repositories:
  producer:
    package: p
    path: ../p
    interpreter: .venv/bin/python
  consumer:
    package: c
    path: ../c
    interpreter: .venv/bin/python
  target:
    package: t
    path: ../t
    interpreter: .venv/bin/python
stages:
  - id: one
    owner: producer
    mode: subprocess
    argv: ["{python:producer}", "-m", "p"]
"""
)

TOOLS = """tools:
  garak:
    repository: https://example.invalid/garak.git
    revision: abc
    adapter: asago-bundle-garak
  other:
    repository: https://example.invalid/other.git
    revision: def
    adapter: /opt/other/bin/other-adapter
  bare:
    repository: https://example.invalid/bare.git
    revision: ghi
"""

ADAPT_STAGE = """  - id: adapt
    owner: orch
    mode: in_process
"""


def _load(tmp_path: Path, body: str) -> ProjectsConfig:
    directory = tmp_path / "config"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "projects.yaml"
    path.write_text(body, encoding="utf-8")
    return load_config(path, {})


def test_shipped_config_declares_the_garak_adapter() -> None:
    shipped = load_config(REPO_ROOT / "config" / "projects.yaml", {})

    garak = shipped.tools["garak"]
    assert garak.adapter == "asago-bundle-garak"


def test_the_shipped_default_is_garak_alone() -> None:
    shipped = load_config(REPO_ROOT / "config" / "projects.yaml", {})

    assert shipped.default_tools == ("garak",)
    assert shipped.select_tools(()) == ("garak",)


def test_shipped_config_names_each_tools_entry_module() -> None:
    shipped = load_config(REPO_ROOT / "config" / "projects.yaml", {})

    assert shipped.tools["garak"].entry == "asago_orch.qualification.garak_entry"
    assert shipped.tools["midojo"].entry == "asago_orch.qualification.midojo_entry"


def test_shipped_config_names_each_tools_condition_vectors() -> None:
    shipped = load_config(REPO_ROOT / "config" / "projects.yaml", {})

    assert (
        shipped.tools["garak"].condition_vectors
        == "tests/_assets/detectors/tool_call_condition"
    )
    assert (
        shipped.tools["midojo"].condition_vectors
        == "tests/fixtures/tool_call_condition"
    )


@pytest.mark.parametrize(
    "value", ["7", '""', "/abs/path"], ids=["number", "empty", "absolute"]
)
def test_rejects_a_malformed_condition_vectors_declaration(
    tmp_path: Path, value: str
) -> None:
    tool = f"  t:\n    repository: r\n    revision: v\n    condition_vectors: {value}\n"
    body = BASE + "tools:\n" + tool

    with pytest.raises(ConfigError, match=r"tools\.t\.condition_vectors must be"):
        _load(tmp_path, body)


def test_a_tool_without_an_entry_has_an_empty_entry(tmp_path: Path) -> None:
    assert _load(tmp_path, BASE + TOOLS).tools["bare"].entry == ""


@pytest.mark.parametrize("entry", ["entry: 7", 'entry: ""'])
def test_rejects_a_malformed_entry_declaration(tmp_path: Path, entry: str) -> None:
    body = BASE + f"tools:\n  t:\n    repository: r\n    revision: v\n    {entry}\n"

    with pytest.raises(ConfigError, match=r"tools\.t\.entry must be a non-empty"):
        _load(tmp_path, body)


def test_a_tool_without_an_adapter_has_an_empty_adapter(tmp_path: Path) -> None:
    loaded = _load(tmp_path, BASE + TOOLS)

    assert loaded.tools["bare"].adapter == ""


def test_a_retired_target_mode_key_in_a_tool_is_ignored(tmp_path: Path) -> None:
    body = BASE + (
        "tools:\n  t:\n    repository: r\n    revision: v\n"
        "    adapter: a\n    target_mode: remote\n"
    )

    assert _load(tmp_path, body).tools["t"].adapter == "a"


@pytest.mark.parametrize(
    ("entry", "message"),
    [
        ("adapter: 7", r"tools\.t\.adapter must be a non-empty string"),
        ('adapter: ""', r"tools\.t\.adapter must be a non-empty string"),
    ],
)
def test_rejects_a_malformed_adapter_declaration(
    tmp_path: Path, entry: str, message: str
) -> None:
    body = BASE + f"tools:\n  t:\n    repository: r\n    revision: v\n    {entry}\n"

    with pytest.raises(ConfigError, match=message):
        _load(tmp_path, body)


def test_default_tools_load_as_a_tuple(tmp_path: Path) -> None:
    loaded = _load(tmp_path, BASE + TOOLS + "default_tools: [garak, other]\n")

    assert loaded.default_tools == ("garak", "other")


def test_default_tools_are_absent_when_the_document_has_none(tmp_path: Path) -> None:
    assert _load(tmp_path, BASE + TOOLS).default_tools is None


@pytest.mark.parametrize(
    ("value", "message"),
    [
        ("garak", "default_tools must be a list of tool ids"),
        ("[7]", "default_tools must be a list of tool ids"),
        ("[nosuch]", r"default_tools names unknown tool 'nosuch'"),
        ("[bare]", r"default_tools names tool 'bare', which has no adapter"),
    ],
)
def test_rejects_a_malformed_default_tools(
    tmp_path: Path, value: str, message: str
) -> None:
    with pytest.raises(ConfigError, match=message):
        _load(tmp_path, BASE + TOOLS + f"default_tools: {value}\n")


def test_flags_override_the_configured_default(tmp_path: Path) -> None:
    loaded = _load(tmp_path, BASE + TOOLS + "default_tools: [garak]\n")

    assert loaded.select_tools(["other"]) == ("other",)


def test_the_configured_default_applies_without_flags(tmp_path: Path) -> None:
    loaded = _load(tmp_path, BASE + TOOLS + "default_tools: [other, garak]\n")

    assert loaded.select_tools([]) == ("other", "garak")


def test_flags_collapse_duplicates_and_keep_order(tmp_path: Path) -> None:
    loaded = _load(tmp_path, BASE + TOOLS)

    assert loaded.select_tools(["other", "garak", "other"]) == ("other", "garak")


def test_a_config_with_neither_default_nor_adapt_stage_selects_nothing(
    tmp_path: Path,
) -> None:
    loaded = _load(tmp_path, BASE + TOOLS)

    assert loaded.select_tools([]) == ()


def test_an_adapt_stage_without_any_selection_is_a_config_error(
    tmp_path: Path,
) -> None:
    loaded = _load(tmp_path, BASE + ADAPT_STAGE + TOOLS)

    with pytest.raises(ConfigError) as error:
        loaded.select_tools(())

    assert "--tool" in str(error.value)
    assert "default_tools" in str(error.value)


def test_default_tools_still_select_when_no_flag_is_given(tmp_path: Path) -> None:
    loaded = _load(tmp_path, BASE + ADAPT_STAGE + TOOLS + "default_tools: [garak]\n")

    assert loaded.select_tools(()) == ("garak",)


def test_a_flag_selects_when_an_adapt_stage_has_no_default(tmp_path: Path) -> None:
    loaded = _load(tmp_path, BASE + ADAPT_STAGE + TOOLS)

    assert loaded.select_tools(["other"]) == ("other",)


def test_an_unknown_tool_names_the_tools_that_have_an_adapter(tmp_path: Path) -> None:
    loaded = _load(tmp_path, BASE + TOOLS)

    with pytest.raises(ConfigError) as error:
        loaded.select_tools(["nosuch"])

    assert str(error.value) == (
        "unknown tool 'nosuch' (tools with an adapter: garak, other)"
    )


def test_a_tool_without_an_adapter_is_refused(tmp_path: Path) -> None:
    loaded = _load(tmp_path, BASE + TOOLS)

    with pytest.raises(ConfigError, match="tool 'bare' has no adapter"):
        loaded.select_tools(["bare"])


def test_a_relative_adapter_sits_beside_the_consumer_interpreter(
    tmp_path: Path,
) -> None:
    loaded = _load(tmp_path, BASE + TOOLS)

    expected = loaded.repository("consumer").interpreter.parent / "asago-bundle-garak"
    assert loaded.adapter_for("garak") == expected


def test_an_absolute_adapter_is_kept(tmp_path: Path) -> None:
    loaded = _load(tmp_path, BASE + TOOLS)

    assert loaded.adapter_for("other") == Path("/opt/other/bin/other-adapter")


def test_adapter_for_refuses_a_tool_without_one(tmp_path: Path) -> None:
    loaded = _load(tmp_path, BASE + TOOLS)

    with pytest.raises(ConfigError, match="tool 'bare' has no adapter"):
        loaded.adapter_for("bare")
