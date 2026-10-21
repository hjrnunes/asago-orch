from __future__ import annotations

import pytest

from asago_orch import safe_ports
from asago_orch.config import ConfigError, _allowlisted_port, _check_discovery_port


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
def test_discovery_accepts_only_the_safe_target_port(key: str, port: int) -> None:
    label = f"target '{key}'"
    expected = _allowlisted_port(key, label)

    _check_discovery_port(port, expected, label)
    with pytest.raises(ConfigError, match=f"safe MCP port {port}, not"):
        _check_discovery_port(safe_ports.UNSAFE_TARGET_PORTS[key], expected, label)


def test_a_target_missing_from_the_allowlist_has_no_port() -> None:
    with pytest.raises(ConfigError, match="no safe MCP port in the operator allowlist"):
        _allowlisted_port("unlisted", "target 'unlisted'")
