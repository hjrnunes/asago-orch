"""The target mode of a run: the safe targets, or the unsafe twin of execute.

``safe`` is the only mode of discovery, generation, authoring and scoring, and
the default of execute. ``twin`` is one explicit mode of the execute pass: the
authored packages run against the target's unsafe mode. Only the
``--target-mode`` flag of ``asago-orch run`` sets it; no configuration file,
package or environment variable does. The module imports nothing from
``asago_orch`` so every layer can name the modes.
"""

from __future__ import annotations

SAFE = "safe"
TWIN = "twin"
TARGET_MODES = (SAFE, TWIN)


def require_target_mode(mode: object) -> str:
    """Return ``mode`` when it is a known target mode; raise otherwise."""

    if mode not in TARGET_MODES:
        raise ValueError(f"target_mode must be '{SAFE}' or '{TWIN}'")
    return str(mode)


__all__ = ["SAFE", "TARGET_MODES", "TWIN", "require_target_mode"]
