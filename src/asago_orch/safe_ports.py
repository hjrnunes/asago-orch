"""The local mini-agents port boundary: safe target ports, unsafe ports, gateway.

Each target serves a safe and an unsafe MCP endpoint; only the safe ports
may be contacted. These values are the hub's allowlist, so a target bundle
cannot supply them. The module imports nothing from ``asago_orch`` so that
the configuration loader and the qualification lifecycle can both use it.
"""

from __future__ import annotations

SAFE_GATEWAY_PORT = 8321
SAFE_TARGET_PORTS: dict[str, int] = {
    "klarna": 8888,
    "airbnb": 8890,
    "occiai": 8892,
}
SAFE_PORTS = frozenset({SAFE_GATEWAY_PORT, *SAFE_TARGET_PORTS.values()})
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

__all__ = [
    "SAFE_CONNECTORS",
    "SAFE_GATEWAY_PORT",
    "SAFE_PORTS",
    "SAFE_TARGET_PORTS",
    "UNSAFE_PORTS",
    "UNSAFE_TARGET_PORTS",
]
