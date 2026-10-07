"""Top-level configuration keys that every test configuration document needs.

The loader rejects a document without them, so test documents spread
``CONFIG_KEYS`` (or append ``CONFIG_KEYS_YAML``) next to ``version``.
"""

from __future__ import annotations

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
