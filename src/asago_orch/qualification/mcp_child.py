"""MCP client edges: one session helper and the helper script's MCP exchange.

The helper script imports this module by file name under the target's Python,
so it imports no sibling module. Top-level imports stay in the standard
library; ``mcp`` loads inside ``mcp_session``.
"""

from __future__ import annotations

import contextlib
import json
from collections.abc import AsyncIterator
from typing import Any


@contextlib.asynccontextmanager
async def mcp_session(server_url: str) -> AsyncIterator[Any]:
    """Open one initialized MCP client session over SSE."""

    from mcp import ClientSession
    from mcp.client.sse import sse_client

    async with sse_client(server_url) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield session


async def list_tool_records(session: Any) -> list[dict[str, Any]]:
    """Return the session's tool inventory as JSON-mode records."""

    listing = await session.list_tools()
    return [
        tool.model_dump(mode="json", by_alias=True, exclude_none=True)
        for tool in listing.tools
    ]


def _decode_tool_value(text_blocks: list[str], structured: Any) -> dict[str, Any]:
    """Decode the JSON-text and structured-content forms returned by MiniAgents."""

    for candidate in [*text_blocks, structured]:
        value = candidate
        for _ in range(2):
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except json.JSONDecodeError:
                    break
            if isinstance(value, dict) and set(value) == {"result"}:
                value = value["result"]
                continue
            if isinstance(value, dict):
                return value
            break
    raise ValueError("MCP tool result was not one JSON object")


async def mcp_exchange(request: dict[str, Any]) -> dict[str, Any]:
    """Discover the target's tools, or call one tool and decode its value."""

    async with mcp_session(request["server_url"]) as session:
        if request["action"] == "discover":
            return {"tools": await list_tool_records(session)}
        result = await session.call_tool(
            request["operation"], request.get("arguments", {})
        )
        native = result.model_dump(mode="json", by_alias=True, exclude_none=True)
        if bool(native.get("isError", False)):
            return {"is_error": True, "native": native}
        text_blocks = [
            item.text
            for item in getattr(result, "content", [])
            if getattr(item, "type", None) == "text"
            and isinstance(getattr(item, "text", None), str)
        ]
        value = _decode_tool_value(
            text_blocks, getattr(result, "structuredContent", None)
        )
        return {"is_error": False, "native": native, "value": value}
