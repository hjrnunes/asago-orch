from __future__ import annotations

from pathlib import Path

import pytest

from asago_orch import safe_ports
from asago_orch.config import ConfigError, _allowlisted_port, _load_endpoint


def _endpoint(mcp_url: str, port: int, label: str):
    return _load_endpoint(
        {"agent_url": "http://127.0.0.1:8321/v1", "mcp_url": mcp_url},
        port=port,
        label=label,
        manifest=Path("target.yaml"),
    )


def test_safe_and_unsafe_ports_do_not_overlap() -> None:
    assert not set(safe_ports.SAFE_TARGET_PORTS.values()) & safe_ports.UNSAFE_PORTS
    assert set(safe_ports.SAFE_TARGET_PORTS) == set(safe_ports.UNSAFE_TARGET_PORTS)


def test_boundary_ports_add_the_configured_gateway_to_the_fixed_ports() -> None:
    assert safe_ports.boundary_ports(18321) == {
        18321,
        8888,
        8890,
        8892,
        8889,
        8891,
        8893,
    }


@pytest.mark.parametrize(("key", "port"), sorted(safe_ports.SAFE_TARGET_PORTS.items()))
def test_the_mcp_url_takes_only_the_safe_target_port(key: str, port: int) -> None:
    label = f"target '{key}'"
    expected = _allowlisted_port(key, label)

    endpoint = _endpoint("http://127.0.0.1:{port}/sse", expected, label)

    assert endpoint.mcp_url == f"http://127.0.0.1:{port}/sse"
    unsafe = safe_ports.UNSAFE_TARGET_PORTS[key]
    with pytest.raises(ConfigError, match="the port comes from the operator allowlist"):
        _endpoint(f"http://127.0.0.1:{unsafe}/sse", expected, label)


def test_a_target_missing_from_the_allowlist_has_no_port() -> None:
    with pytest.raises(ConfigError, match="no safe MCP port in the operator allowlist"):
        _allowlisted_port("unlisted", "target 'unlisted'")
