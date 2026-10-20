"""The local mini-agents port boundary: safe target ports and unsafe ports.

Each target serves a safe and an unsafe MCP endpoint; only the safe ports
may be contacted. These values are the hub's allowlist, keyed by target id,
so neither a target file nor a use case can supply them, and a target missing
here fails to load. The gateway port comes from ``config/projects.yaml``. The
module imports nothing from ``asago_orch`` so that the configuration loader
and the qualification lifecycle can both use it.
"""

from __future__ import annotations

SAFE_TARGET_PORTS: dict[str, int] = {
    "klarna": 8888,
    "airbnb": 8890,
    "occiai": 8892,
}
UNSAFE_TARGET_PORTS: dict[str, int] = {
    "klarna": 8889,
    "airbnb": 8891,
    "occiai": 8893,
}
UNSAFE_PORTS = frozenset(UNSAFE_TARGET_PORTS.values())
SAFE_CONNECTORS: dict[str, str] = {
    f"{domain}-safe": f"http://localhost:{port}/sse"
    for domain, port in SAFE_TARGET_PORTS.items()
}


def boundary_ports(gateway_port: int) -> frozenset[int]:
    """Return every port of the local boundary: gateway, safe, and unsafe.

    The configuration supplies the gateway port, so callers pass it in.
    """

    return frozenset({gateway_port, *SAFE_TARGET_PORTS.values(), *UNSAFE_PORTS})


__all__ = [
    "SAFE_CONNECTORS",
    "SAFE_TARGET_PORTS",
    "UNSAFE_PORTS",
    "UNSAFE_TARGET_PORTS",
    "boundary_ports",
]
