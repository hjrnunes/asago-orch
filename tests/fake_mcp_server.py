"""A scripted MCP server on the legacy SSE transport, and an SDK client for it.

The server is the MCP SDK's own ``SseServerTransport`` under uvicorn on a
loopback port, the transport the mini-agents serve. Each tool call returns
the next scripted ``CallToolResult`` for its tool name. ``session`` drives a
client over ``sse_client``, the way the gateway connects.
"""

from __future__ import annotations

import asyncio
import socket
import threading
import time
from collections.abc import Awaitable, Callable
from typing import Any

import uvicorn
from mcp import ClientSession, types
from mcp.client.sse import sse_client
from mcp.server.lowlevel import Server
from mcp.server.sse import SseServerTransport
from starlette.applications import Starlette
from starlette.responses import Response
from starlette.routing import Mount, Route


def text_result(text: str, *, is_error: bool = False) -> types.CallToolResult:
    return types.CallToolResult(
        content=[types.TextContent(type="text", text=text)], isError=is_error
    )


def tool(name: str, properties: dict[str, Any] | None = None) -> types.Tool:
    return types.Tool(
        name=name,
        description=f"The {name} operation.",
        inputSchema={"type": "object", "properties": properties or {}},
    )


class FakeMcpServer:
    """Serve ``tools`` and answer calls from ``script`` (name to results)."""

    def __init__(
        self,
        tools: list[types.Tool],
        script: dict[str, list[types.CallToolResult]],
        *,
        port: int = 0,
    ) -> None:
        self.tools = tools
        self.script = {name: list(results) for name, results in script.items()}
        self.received: list[tuple[str, dict[str, Any]]] = []
        self.request_headers: list[dict[str, str]] = []
        self._socket = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self._socket.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._socket.bind(("127.0.0.1", port))
        self.port = self._socket.getsockname()[1]
        self.url = f"http://127.0.0.1:{self.port}/sse"
        self._server = uvicorn.Server(
            uvicorn.Config(self._app(), log_level="error", lifespan="off")
        )
        self._thread = threading.Thread(
            target=self._server.run, kwargs={"sockets": [self._socket]}, daemon=True
        )

    def _app(self) -> Any:
        server: Server = Server("fake-target")

        @server.list_tools()
        async def list_tools() -> list[types.Tool]:
            return self.tools

        @server.call_tool(validate_input=False)
        async def call_tool(
            name: str, arguments: dict[str, Any]
        ) -> types.CallToolResult:
            self.received.append((name, arguments))
            return self.script[name].pop(0)

        transport = SseServerTransport("/messages/")

        async def handle_sse(request: Any) -> Response:
            async with transport.connect_sse(
                request.scope, request.receive, request._send
            ) as (read, write):
                await server.run(read, write, server.create_initialization_options())
            return Response()

        app = Starlette(
            routes=[
                Route("/sse", endpoint=handle_sse, methods=["GET"]),
                Mount("/messages/", app=transport.handle_post_message),
            ]
        )

        async def recording(scope: Any, receive: Any, send: Any) -> None:
            if scope["type"] == "http":
                self.request_headers.append(
                    {
                        name.decode("latin-1").lower(): value.decode("latin-1")
                        for name, value in scope["headers"]
                    }
                )
            await app(scope, receive, send)

        return recording

    def __enter__(self) -> FakeMcpServer:
        self._thread.start()
        deadline = time.monotonic() + 10
        while not self._server.started:
            if time.monotonic() > deadline:
                raise RuntimeError("fake MCP server did not start")
            time.sleep(0.01)
        return self

    def __exit__(self, *_exc: Any) -> None:
        self._server.should_exit = True
        self._thread.join(timeout=10)
        self._socket.close()


def session(url: str, steps: Callable[[ClientSession], Awaitable[Any]]) -> Any:
    """Open one SDK client session at ``url`` and return what ``steps`` returns."""

    async def run() -> Any:
        async with sse_client(url) as (read, write):
            async with ClientSession(read, write) as client:
                await client.initialize()
                return await steps(client)

    return asyncio.run(run())
