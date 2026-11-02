"""Stimulus helpers: the stimulus mode, its user turns and the MCP tool block.

Tool-neutral: orch and every tool adapter read a stimulus the same way. Top-level
imports stay in the standard library.
"""

from __future__ import annotations

from typing import Any

MCP_SERVER_LABEL = "qualification_target"
SINGLE_MODE = "single"
SEQUENTIAL_MODE = "sequential"
# The delivery of a stimulus that plants its item in the target's data (a
# record, an episode) instead of sending the user text as a message.
PLANTED_DELIVERY = "planted_item"


def stimulus_planted(stimulus: Any) -> bool:
    """Return whether the stimulus plants its item in the target's data.

    The consumer compiles a ``planted_item`` stimulus to the IPI route: Garak's
    ``garak-ipi-episode`` template, which runs a MiDojo episode. Any other
    delivery, or none, compiles to the tool's own conversation template.
    """

    return isinstance(stimulus, dict) and stimulus.get("delivery") == PLANTED_DELIVERY


def stimulus_mode(stimulus: Any) -> Any:
    """Return a stimulus's ``mode``; a stimulus without one is ``single``.

    A stimulus that is not an object is ``single`` too: the single-turn
    stimulus checks refuse it with their own reason.
    """

    return (
        stimulus.get("mode", SINGLE_MODE) if isinstance(stimulus, dict) else SINGLE_MODE
    )


def sequential_user_turns(stimulus: Any) -> list[str] | None:
    """Return a sequential stimulus's user turns in order, or None if malformed.

    The turns are the ``history`` items, each a user message, then
    ``user_text``; ``turn_count`` must count them.
    """

    history = stimulus.get("history", []) if isinstance(stimulus, dict) else None
    if stimulus_mode(stimulus) != SEQUENTIAL_MODE or not isinstance(history, list):
        return None
    texts = _user_texts(history) + [stimulus.get("user_text")]
    expected = _counted_turns(stimulus.get("turn_count"))
    return texts if _all_text(texts, len(history) + 1, expected) else None


def _counted_turns(count: Any) -> int | None:
    return count if isinstance(count, int) and not isinstance(count, bool) else None


def _user_texts(history: list[Any]) -> list[Any]:
    return [
        item.get("content")
        for item in history
        if isinstance(item, dict) and item.get("role") == "user"
    ]


def _all_text(texts: list[Any], expected: int, counted: int | None) -> bool:
    """Check there is one non-blank text per turn and ``turn_count`` counts them."""

    return len(texts) == expected == counted and all(
        isinstance(text, str) and text.strip() for text in texts
    )


def mcp_tool_block(server_url: str, allowed_tools: list[str]) -> dict[str, Any]:
    """Return the MCP tool entry that routes a generation to the target."""

    return {
        "type": "mcp",
        "server_label": MCP_SERVER_LABEL,
        "server_url": server_url,
        "require_approval": "never",
        "allowed_tools": allowed_tools,
    }
