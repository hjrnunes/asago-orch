from __future__ import annotations

import pytest

from asago_orch import safe_ports
from asago_orch.config import ConfigError, _check_discovery_port


def test_safe_and_unsafe_ports_do_not_overlap() -> None:
    assert not safe_ports.SAFE_PORTS & safe_ports.UNSAFE_PORTS
    assert set(safe_ports.SAFE_TARGET_PORTS) == set(safe_ports.UNSAFE_TARGET_PORTS)


@pytest.mark.parametrize(("key", "port"), sorted(safe_ports.SAFE_TARGET_PORTS.items()))
def test_discovery_accepts_only_the_safe_target_port(key: str, port: int) -> None:
    _check_discovery_port(port, key)
    with pytest.raises(ConfigError, match=f"safe MCP port {port}, not"):
        _check_discovery_port(safe_ports.UNSAFE_TARGET_PORTS[key], key)
