"""Reading the operations a mini-agent target exposes from its checkout."""

from __future__ import annotations

from pathlib import Path

import pytest

from asago_orch.config import ProjectsConfig, load_config
from asago_orch.target_operations import (
    SERVER_FILE,
    ExposedOperationsError,
    exposed_operations,
)

REPO_ROOT = Path(__file__).resolve().parents[1]

SERVER = '''
import json

def build_alpha_mcp(state=None):
    mcp = _mcp("Alpha")

    @mcp.tool()
    def look_up(item_id: str) -> str:
        """Look up one item."""

    def helper() -> str:
        return ""

    @staticmethod
    def not_a_tool() -> str:
        return ""

    @mcp.tool()
    def change(item_id: str) -> str:
        return ""

    return mcp


def build_beta_mcp(state=None):
    mcp = _mcp("Beta")

    @mcp.tool()
    def only_beta() -> str:
        return ""

    return mcp
'''


def _checkout(tmp_path: Path, text: str = SERVER) -> Path:
    server = tmp_path / SERVER_FILE
    server.parent.mkdir(parents=True)
    server.write_text(text, encoding="utf-8")
    return tmp_path


def test_exposed_operations_are_the_tool_functions_of_the_target_builder(
    tmp_path: Path,
) -> None:
    checkout = _checkout(tmp_path)

    assert exposed_operations(checkout, "alpha") == {"look_up", "change"}
    assert exposed_operations(checkout, "beta") == {"only_beta"}


def test_a_target_without_a_builder_is_reported(tmp_path: Path) -> None:
    checkout = _checkout(tmp_path)

    with pytest.raises(ExposedOperationsError) as error:
        exposed_operations(checkout, "gamma")

    assert f"{checkout / SERVER_FILE} defines no build_gamma_mcp" in str(error.value)


def test_a_missing_server_file_is_reported(tmp_path: Path) -> None:
    with pytest.raises(ExposedOperationsError) as error:
        exposed_operations(tmp_path, "alpha")

    assert f"cannot read {tmp_path / SERVER_FILE}" in str(error.value)


def test_a_server_file_that_does_not_parse_is_reported(tmp_path: Path) -> None:
    checkout = _checkout(tmp_path, "def build_alpha_mcp(:\n")

    with pytest.raises(ExposedOperationsError) as error:
        exposed_operations(checkout, "alpha")

    assert f"cannot read {checkout / SERVER_FILE}" in str(error.value)


@pytest.fixture(scope="module")
def config() -> ProjectsConfig:
    return load_config(REPO_ROOT / "config" / "projects.yaml", {})


@pytest.mark.parametrize("target_id", ["airbnb", "klarna", "occiai"])
def test_the_shipped_lists_classify_exactly_what_the_target_checkout_exposes(
    config: ProjectsConfig, target_id: str
) -> None:
    discovery = config.target_bundle(target_id).discovery
    exposed = exposed_operations(config.repository("target").path, target_id)

    assert exposed == set(discovery.read_only_operations) | set(
        discovery.mutating_operations
    )
    assert not set(discovery.read_only_operations) & set(discovery.mutating_operations)
