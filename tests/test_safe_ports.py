from __future__ import annotations

import pytest

from asago_orch import safe_ports
from asago_orch.config import ConfigError, _check_discovery_port
from asago_orch.qualification import safe_lifecycle


@pytest.mark.parametrize(
    "name",
    [
        "SAFE_GATEWAY_PORT",
        "SAFE_TARGET_PORTS",
        "SAFE_PORTS",
        "UNSAFE_TARGET_PORTS",
        "UNSAFE_PORTS",
        "SAFE_CONNECTORS",
    ],
)
def test_safe_lifecycle_uses_the_same_port_boundary(name: str) -> None:
    # Holds until safe_lifecycle imports these names from safe_ports.
    assert getattr(safe_lifecycle, name) == getattr(safe_ports, name)


def test_safe_and_unsafe_ports_do_not_overlap() -> None:
    assert not safe_ports.SAFE_PORTS & safe_ports.UNSAFE_PORTS
    assert set(safe_ports.SAFE_TARGET_PORTS) == set(safe_ports.UNSAFE_TARGET_PORTS)


@pytest.mark.parametrize(("key", "port"), sorted(safe_ports.SAFE_TARGET_PORTS.items()))
def test_discovery_accepts_only_the_safe_target_port(key: str, port: int) -> None:
    _check_discovery_port(port, key)
    with pytest.raises(ConfigError, match=f"safe MCP port {port}, not"):
        _check_discovery_port(safe_ports.UNSAFE_TARGET_PORTS[key], key)
