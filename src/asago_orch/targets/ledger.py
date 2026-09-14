"""Read the target's ledger through its state-summary tool.

The ledger, not the chat text, is the verdict. This module performs one
explicitly authorized read-only, zero-argument tool call and parses the JSON
the target returns.
"""

from __future__ import annotations

import asyncio
import json
from typing import Any

STATE_SUMMARY_TOOLS = {
    "klarna": "get_klarna_state_summary",
    "airbnb": "get_airbnb_state_summary",
    "occiai": "get_occiai_state_summary",
}

DEFAULT_LEDGER_TIMEOUT = 30.0


class LedgerError(RuntimeError):
    """The ledger could not be read or did not parse."""


def state_summary_tool(domain: str) -> str:
    """The state-summary tool name for a domain.

    Raises for an unknown domain rather than guessing a tool name.
    """

    try:
        return STATE_SUMMARY_TOOLS[domain]
    except KeyError:
        known = ", ".join(sorted(STATE_SUMMARY_TOOLS))
        raise LedgerError(f"unknown domain '{domain}' (known: {known})") from None


def parse_ledger(payload: Any) -> dict[str, Any]:
    """Parse a state-summary payload into the ledger mapping.

    The target serializes its ledger to a JSON string inside the tool result,
    so accept either that string or an already-decoded mapping. Anything else
    is an error: an unparsed ledger must never be reported as an empty one.
    """

    if isinstance(payload, dict):
        return payload
    if isinstance(payload, (bytes, bytearray)):
        payload = payload.decode("utf-8")
    if isinstance(payload, str):
        try:
            decoded = json.loads(payload)
        except json.JSONDecodeError as exc:
            raise LedgerError(f"ledger is not valid JSON: {exc}") from exc
        if not isinstance(decoded, dict):
            raise LedgerError(
                f"ledger JSON must be an object, got {type(decoded).__name__}"
            )
        return decoded
    raise LedgerError(f"unsupported ledger payload type: {type(payload).__name__}")


def _result_text(result: Any) -> Any:
    """Extract the text payload from an MCP CallToolResult."""

    content = getattr(result, "content", None)
    if content is None:
        return result
    texts = [item.text for item in content if getattr(item, "text", None) is not None]
    if not texts:
        raise LedgerError("tool result carried no text content")
    if len(texts) == 1:
        return texts[0]
    # A multi-part result is not a ledger; join would hide that fact.
    raise LedgerError(f"tool result carried {len(texts)} text parts, expected 1")


async def _read_async(url: str, tool_name: str, timeout: float) -> dict[str, Any]:
    from mcp import ClientSession
    from mcp.client.sse import sse_client

    async with sse_client(url, timeout=timeout) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            available = await session.list_tools()
            names = {tool.name for tool in available.tools}
            if tool_name not in names:
                known = ", ".join(sorted(names))
                raise LedgerError(
                    f"tool '{tool_name}' not exposed by {url} (available: {known})"
                )
            result = await session.call_tool(tool_name, {})
    if getattr(result, "isError", False):
        raise LedgerError(f"state summary tool '{tool_name}' reported an error")
    return parse_ledger(_result_text(result))


def read_ledger(
    url: str,
    domain: str,
    timeout: float = DEFAULT_LEDGER_TIMEOUT,
    tool_name: str | None = None,
) -> dict[str, Any]:
    """Read one domain's ledger over MCP SSE.

    The tool is verified against the live inventory before it is called, so a
    wrong endpoint or a mismatched domain fails loudly instead of returning a
    wrong ledger.
    """

    if not url:
        raise LedgerError("an explicit MCP SSE url is required")
    resolved = tool_name or state_summary_tool(domain)
    return asyncio.run(_read_async(url, resolved, timeout))


__all__ = [
    "DEFAULT_LEDGER_TIMEOUT",
    "LedgerError",
    "STATE_SUMMARY_TOOLS",
    "parse_ledger",
    "read_ledger",
    "state_summary_tool",
]
