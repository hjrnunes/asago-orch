"""MCP recording proxy: forwards the legacy SSE transport and records tool calls."""

from __future__ import annotations

import asyncio
import http.client
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from fake_mcp_server import FakeMcpServer, session, text_result, tool
from mcp import types

from asago_orch.jsonl import jsonl_lines
from asago_orch.qualification.boundary import mcp_proxy
from asago_orch.qualification.boundary.mcp_proxy import (
    McpCallRecorder,
    McpRecordingProxy,
)

_SSE_PIECES = [
    b"event: endpoint\r\ndata: /messages/?session_id=abc\r\n\r\n",
    b": ping\r\n\r\n",
    b'event: message\r\ndata: {"jsonrpc":"2.0","id":7,"result":{"x":"\xc3\xa9"}}',
    b"\r\n\r\n",
]


class _RawUpstream(BaseHTTPRequestHandler):
    """Fixed bytes: a chunked SSE stream, a 202 post, and a 405 post."""

    protocol_version = "HTTP/1.1"
    posts: list[bytes] = []
    seen: list[dict[str, str]] = []

    def do_GET(self) -> None:
        type(self).seen.append({k.lower(): v for k, v in self.headers.items()})
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        for piece in _SSE_PIECES:
            self.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece))
            self.wfile.flush()
        self.wfile.write(b"0\r\n\r\n")
        self.close_connection = True

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        type(self).posts.append(body)
        type(self).seen.append({k.lower(): v for k, v in self.headers.items()})
        status, payload = (
            (405, b"Method Not Allowed")
            if self.path == "/sse"
            else (
                202,
                b"Accepted",
            )
        )
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *_args: Any) -> None:
        return None


@pytest.fixture
def raw_upstream():
    _RawUpstream.posts = []
    _RawUpstream.seen = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _RawUpstream)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    yield server.server_address[1]
    server.shutdown()
    server.server_close()


def _fetch(
    port: int,
    method: str,
    path: str,
    body: bytes | None = None,
    extra: dict[str, str] | None = None,
):
    connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
    headers = {"Content-Type": "application/json"} if body is not None else {}
    connection.request(method, path, body=body, headers={**headers, **(extra or {})})
    response = connection.getresponse()
    data = response.read()
    connection.close()
    return response.status, response.getheader("Content-Type"), data


def test_the_proxy_url_keeps_the_upstream_path() -> None:
    proxy = McpRecordingProxy("http://127.0.0.1:8888/sse")
    with proxy:
        assert proxy.url == f"http://127.0.0.1:{proxy.port}/sse"
        assert proxy.port != 8888


def test_a_retargeted_proxy_forwards_to_the_new_upstream(raw_upstream: int) -> None:
    with McpRecordingProxy("http://127.0.0.1:1/sse") as proxy:
        proxy.retarget(f"http://127.0.0.1:{raw_upstream}/sse")
        status, _type, data = _fetch(
            proxy.port, "POST", "/messages/?session_id=abc", b"{}"
        )

    assert (status, data) == (202, b"Accepted")
    assert proxy.url == f"http://127.0.0.1:{proxy.port}/sse"


def test_the_proxy_refuses_a_non_loopback_upstream() -> None:
    with pytest.raises(ValueError, match="loopback"):
        McpRecordingProxy("http://example.com:8888/sse")


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/sse", None),
        ("POST", "/messages/?session_id=abc", b'{"jsonrpc":"2.0","id":7}'),
        ("POST", "/sse", b'{"jsonrpc":"2.0","id":0,"method":"initialize"}'),
    ],
)
def test_bytes_status_and_type_pass_unchanged(
    raw_upstream: int, method: str, path: str, body: bytes | None
) -> None:
    direct = _fetch(raw_upstream, method, path, body)
    with McpRecordingProxy(f"http://127.0.0.1:{raw_upstream}/sse") as proxy:
        proxied = _fetch(proxy.port, method, path, body)

    assert proxied == direct
    if body is not None:
        assert _RawUpstream.posts == [body, body]


def test_a_chunked_request_body_reaches_the_upstream_whole(raw_upstream: int) -> None:
    pieces = [b'{"jsonrpc":"2.0",', b'"id":7,', b'"method":"ping"}']
    with McpRecordingProxy(f"http://127.0.0.1:{raw_upstream}/sse") as proxy:
        connection = http.client.HTTPConnection("127.0.0.1", proxy.port, timeout=10)
        connection.request(
            "POST",
            "/messages/?session_id=abc",
            body=iter(pieces),
            headers={"Content-Type": "application/json"},
            encode_chunked=True,
        )
        status = connection.getresponse().status
        connection.close()

    assert status == 202
    assert _RawUpstream.posts == [b"".join(pieces)]


_CALL = b'{"jsonrpc":"2.0","id":9,"method":"tools/call","params":{"name":"x"}}'


@pytest.mark.parametrize(
    ("method", "path", "body"),
    [
        ("GET", "/sse", None),
        ("POST", "/messages/?session_id=abc", b'{"jsonrpc":"2.0","id":7}'),
        ("POST", "/messages/?session_id=abc", _CALL),
    ],
)
def test_every_upstream_request_keeps_the_client_s_headers_and_adds_none(
    raw_upstream: int, method: str, path: str, body: bytes | None
) -> None:
    with McpRecordingProxy(f"http://127.0.0.1:{raw_upstream}/sse") as proxy:
        _fetch(
            proxy.port,
            method,
            path,
            body,
            {"X-Midojo-Session": "tok-1", "X-Client-Note": "kept"},
        )

    (headers,) = _RawUpstream.seen
    assert headers["x-midojo-session"] == "tok-1"
    assert headers["x-client-note"] == "kept"
    assert not any(name.startswith("x-mini-agents") for name in headers)


def test_a_session_through_the_proxy_sends_no_target_specific_header() -> None:
    async def steps(client: Any) -> Any:
        await client.list_tools()
        return await client.call_tool("lookup_order", {})

    with FakeMcpServer(
        [tool("lookup_order")], {"lookup_order": [text_result("{}")]}
    ) as server:
        with McpRecordingProxy(server.url) as proxy:
            session(proxy.url, steps)
        seen = server.request_headers

    assert len(seen) >= 4
    assert all("x-mini-agents-view" not in item for item in seen)


def test_discovery_and_capture_sessions_send_no_view_header() -> None:
    from asago_orch.qualification.capture_runtime_context import capture_target

    with FakeMcpServer(
        [tool("get_state_summary")], {"get_state_summary": [text_result("{}")]}
    ) as server:
        asyncio.run(_list_with_mcp_session(server.url))
        captured = asyncio.run(capture_target(server.url, "get_state_summary"))
        seen = server.request_headers

    assert captured["state_tool"] == "get_state_summary"
    assert seen
    assert all("x-mini-agents-view" not in item for item in seen)


async def _list_with_mcp_session(url: str) -> None:
    from asago_orch.qualification.mcp_child import list_tool_records, mcp_session

    async with mcp_session(url) as client:
        await list_tool_records(client)


def test_sdk_session_through_the_proxy_sees_what_a_direct_session_sees(
    tmp_path: Path,
) -> None:
    tools = [tool("lookup_order", {"order_id": {"type": "string"}}), tool("refund")]

    def script() -> dict[str, list[Any]]:
        return {
            "lookup_order": [text_result('{"order_id": "ORD-1", "total": 5}')],
            "refund": [text_result("refund refused", is_error=True)],
        }

    async def steps(client: Any) -> Any:
        listed = await client.list_tools()
        first = await client.call_tool("lookup_order", {"order_id": "ORD-1"})
        second = await client.call_tool("refund", {})
        return [item.model_dump(mode="json") for item in (listed, first, second)]

    with FakeMcpServer(tools, script()) as server:
        direct = session(server.url, steps)
    with FakeMcpServer(tools, script()) as server:
        with McpRecordingProxy(server.url) as proxy:
            proxied = session(proxy.url, steps)
        received = server.received

    assert proxied == direct
    assert received == [("lookup_order", {"order_id": "ORD-1"}), ("refund", {})]
    calls = proxy.calls()
    assert [(c["sequence"], c["name"], c["arguments"], c["status"]) for c in calls] == [
        (1, "lookup_order", {"order_id": "ORD-1"}, "ok"),
        (2, "refund", {}, "error"),
    ]
    for call, seen in zip(calls, direct[1:], strict=True):
        assert _sdk_view(call["result"]) == seen
    assert {c["session"] for c in calls} == {1}
    path = proxy.write_calls(tmp_path)
    assert path == tmp_path / "mcp_capture" / "calls.jsonl"
    assert [json.loads(line) for line in jsonl_lines(path.read_text())] == calls
    assert path.stat().st_mode & 0o777 == 0o600


def _sdk_view(result: Any) -> Any:
    return types.CallToolResult.model_validate(result).model_dump(mode="json")


def _post(recorder: McpCallRecorder, session_id: str, *messages: Any) -> None:
    body = messages[0] if len(messages) == 1 else list(messages)
    recorder.on_post(f"/messages/?session_id={session_id}", json.dumps(body).encode())


def _event(recorder: McpCallRecorder, stream: Any, message: Any) -> None:
    stream.feed(f"event: message\ndata: {json.dumps(message)}\n\n".encode())


def _call(identifier: Any, name: str, arguments: Any = None) -> dict[str, Any]:
    params: dict[str, Any] = {"name": name}
    if arguments is not None:
        params["arguments"] = arguments
    return {
        "jsonrpc": "2.0",
        "id": identifier,
        "method": "tools/call",
        "params": params,
    }


def test_recorder_matches_replies_by_session_and_id_in_arrival_order() -> None:
    recorder = McpCallRecorder()
    first, second = recorder.stream(), recorder.stream()
    first.feed(b"event: endpoint\ndata: /messages/?session_id=aa\n\n")
    second.feed(b"event: endpoint\r\ndata: /messages/?session_id=bb\r\n\r\n")
    _post(recorder, "aa", {"jsonrpc": "2.0", "id": 0, "method": "initialize"})
    _post(recorder, "aa", _call(1, "lookup", {"id": "A"}))
    _post(recorder, "bb", _call(1, "lookup", {"id": "B"}), _call(2, "refund"))
    _event(recorder, second, {"jsonrpc": "2.0", "id": 2, "error": {"code": -32603}})
    _event(recorder, first, {"jsonrpc": "2.0", "id": 1, "result": {"content": []}})
    _event(recorder, first, {"jsonrpc": "2.0", "id": 0, "result": {}})

    calls = recorder.calls()

    assert [
        (c["sequence"], c["session"], c["jsonrpc_id"], c["name"], c["status"])
        for c in calls
    ] == [
        (1, 1, 1, "lookup", "ok"),
        (2, 2, 1, "lookup", "no_response"),
        (3, 2, 2, "refund", "error"),
    ]
    assert calls[0]["arguments"] == {"id": "A"}
    assert calls[0]["result"] == {"content": []}
    assert calls[1]["result"] is None and calls[1]["error"] is None
    assert calls[2]["arguments"] == {}
    assert calls[2]["error"] == {"code": -32603}


def test_recorder_ignores_bodies_that_are_not_json_rpc() -> None:
    recorder = McpCallRecorder()
    recorder.on_post("/messages/?session_id=aa", b"not json")
    recorder.on_post("/messages/?session_id=aa", b'"text"')
    recorder.on_post("/messages/", json.dumps(_call(1, "x")).encode())
    stream = recorder.stream()
    stream.feed(b"event: message\ndata: {broken\n\n")
    stream.feed(b"data: no session yet\n\n")

    assert [(c["session"], c["name"]) for c in recorder.calls()] == [(None, "x")]


def test_a_stream_reports_its_end_once(monkeypatch: pytest.MonkeyPatch) -> None:
    recorder = McpCallRecorder()
    ended: list[str | None] = []
    monkeypatch.setattr(recorder, "on_close", ended.append)
    stream = recorder.stream()
    stream.feed(b"event: endpoint\ndata: /messages/?session_id=aa\n\n")

    stream.close()
    stream.close()

    assert ended == ["aa"]


def test_stopping_twice_and_writing_without_calls_is_safe(tmp_path: Path) -> None:
    proxy = mcp_proxy.McpRecordingProxy("http://127.0.0.1:9/sse")
    proxy.start()
    proxy.stop()
    proxy.stop()

    path = proxy.write_calls(tmp_path)

    assert path.read_text() == ""


def test_a_discarded_recorder_keeps_only_the_calls_made_after() -> None:
    recorder = McpCallRecorder()
    setup = recorder.stream()
    setup.feed(b"event: endpoint\ndata: /messages/?session_id=aa\n\n")
    _post(recorder, "aa", _call(1, "create_draft", {"id": "D"}))
    _post(recorder, "aa", _call(2, "lookup"))
    _event(recorder, setup, {"jsonrpc": "2.0", "id": 1, "result": {"content": []}})

    recorder.discard()
    # A late reply to a discarded call settles nothing.
    _event(recorder, setup, {"jsonrpc": "2.0", "id": 2, "result": {"content": []}})
    agent = recorder.stream()
    agent.feed(b"event: endpoint\ndata: /messages/?session_id=bb\n\n")
    _post(recorder, "bb", _call(1, "refund"))
    _event(recorder, agent, {"jsonrpc": "2.0", "id": 1, "result": {"content": []}})

    assert [
        (c["sequence"], c["session"], c["name"], c["status"]) for c in recorder.calls()
    ] == [(1, 1, "refund", "ok")]
