"""Top-level configuration keys that every test configuration document needs.

The loader rejects a document without them, so test documents spread
``CONFIG_KEYS`` (or append ``CONFIG_KEYS_YAML``) next to ``version``.
"""

from __future__ import annotations

from collections.abc import Iterable
from pathlib import Path

from asago_orch.target_operations import SERVER_FILE

CONFIG_KEYS = {
    "default_profile": "gemma4-oc",
    "safe_gateway_port": 8321,
    "gateway_config_name": "ogx-config.yaml",
    "generation_model": "gemma-4-26b-a4b-it",
}
CONFIG_KEYS_YAML = "".join(f"{key}: {value}\n" for key, value in CONFIG_KEYS.items())

# The discovery section every test target manifest needs next to its inputs.
TARGET_DISCOVERY = {
    "target_id": "mini-demo",
    "authorization_scope_id": "demo-safe-local",
    "read_only_operations": ["get_item"],
    "mutating_operations": ["set_item"],
}


def write_target_server(checkout: Path, target: str, tools: Iterable[str]) -> None:
    """Add a ``target`` builder that exposes exactly ``tools`` to the checkout."""

    server = checkout / SERVER_FILE
    server.parent.mkdir(parents=True, exist_ok=True)
    body = "".join(
        f"\n    @mcp.tool()\n    def {name}() -> str:\n        return ''\n"
        for name in tools
    )
    with server.open("a", encoding="utf-8") as handle:
        handle.write(
            f"def build_{target}_mcp():\n    mcp = None{body}\n    return mcp\n\n"
        )
