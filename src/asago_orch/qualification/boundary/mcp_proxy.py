"""A recording proxy in front of one target's legacy-SSE MCP server.

The proxy forwards every request and response unchanged: method, path,
status, body bytes, and every end-to-end header. It reads what passes to
record each ``tools/call``: the request from the ``POST`` body, the reply
from the session's SSE stream, matched by session and JSON-RPC id. Only the
generation's tool block points at the proxy; orch's own setup calls go to the
target directly.
"""

from __future__ import annotations

import copy
import http.client
import json
import socket
import threading
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, urlsplit

from .loopback import LoopbackService, QuietHandler, loopback_address
from .records import write_jsonl

CAPTURE_DIR = "mcp_capture"
RECORD_NAME = "calls.jsonl"

_HOP_BY_HOP = {
    "connection",
    "keep-alive",
    "proxy-authenticate",
    "proxy-authorization",
    "te",
    "trailer",
    "trailers",
    "transfer-encoding",
    "upgrade",
    "content-length",
    "host",
}


# A stream ends early when either side disconnects or ``release`` shuts the
# upstream socket; ``http.client`` then fails mid-chunk with any of these.
_STREAM_CUT = (OSError, ValueError, AttributeError, http.client.HTTPException)


def _session_id(url: str) -> str | None:
    values = parse_qs(urlsplit(url).query).get("session_id")
    return values[0] if values else None


def _messages(payload: Any) -> list[dict[str, Any]]:
    items = payload if isinstance(payload, list) else [payload]
    return [item for item in items if isinstance(item, dict)]


class SseStream:
    """Parse one SSE response stream and pass its events to the recorder."""

    def __init__(self, recorder: McpCallRecorder) -> None:
        self._recorder = recorder
        self._buffer = b""
        self.session_id: str | None = None

    def feed(self, data: bytes) -> None:
        text = self._buffer + data
        # A CR at the end may be the first half of a CRLF split across reads.
        held = b"\r" if text.endswith(b"\r") else b""
        text = text[: len(text) - len(held)]
        text = text.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        *events, rest = text.split(b"\n\n")
        self._buffer = rest + held
        for event in events:
            self._event(event.decode("utf-8", errors="replace"))

    def _event(self, raw: str) -> None:
        name, data = "message", []
        for line in raw.split("\n"):
            field, _, value = line.partition(":")
            value = value.removeprefix(" ")
            if field == "event":
                name = value
            elif field == "data":
                data.append(value)
        payload = "\n".join(data)
        if name == "endpoint":
            self.session_id = _session_id(payload)
        elif name == "message":
            try:
                message = json.loads(payload)
            except ValueError:
                return
            self._recorder.on_reply(self.session_id, message)


class McpCallRecorder:
    """Keep every ``tools/call`` in arrival order with its matched reply."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._calls: list[dict[str, Any]] = []
        self._pending: dict[tuple[str | None, str], dict[str, Any]] = {}
        self._sessions: dict[str, int] = {}

    def stream(self) -> SseStream:
        return SseStream(self)

    def on_post(self, path: str, body: bytes) -> None:
        try:
            payload = json.loads(body)
        except ValueError:
            return
        session_id = _session_id(path)
        with self._lock:
            for message in _messages(payload):
                if message.get("method") == "tools/call" and "id" in message:
                    self._add(session_id, message)

    def _add(self, session_id: str | None, message: dict[str, Any]) -> None:
        params = message.get("params")
        params = params if isinstance(params, dict) else {}
        record = {
            "sequence": len(self._calls) + 1,
            "session": self._ordinal(session_id),
            "jsonrpc_id": message["id"],
            "name": params.get("name"),
            "arguments": params.get("arguments", {}),
            "status": "no_response",
            "result": None,
            "error": None,
        }
        self._calls.append(record)
        self._pending[(session_id, json.dumps(message["id"]))] = record

    def _ordinal(self, session_id: str | None) -> int | None:
        if session_id is None:
            return None
        return self._sessions.setdefault(session_id, len(self._sessions) + 1)

    def on_reply(self, session_id: str | None, payload: Any) -> None:
        with self._lock:
            for message in _messages(payload):
                key = (session_id, json.dumps(message.get("id")))
                record = self._pending.pop(key, None)
                if record is not None:
                    _settle(record, message)

    def calls(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._calls)


def _settle(record: dict[str, Any], message: dict[str, Any]) -> None:
    if "error" in message:
        record.update(status="error", error=message["error"])
        return
    result = message.get("result")
    failed = isinstance(result, dict) and result.get("isError") is True
    record.update(status="error" if failed else "ok", result=result)


class _Handler(QuietHandler):
    def do_GET(self) -> None:
        self._forward()

    do_POST = do_DELETE = do_PUT = do_PATCH = do_OPTIONS = do_GET

    def _forward(self) -> None:
        proxy: McpRecordingProxy = self.server.service  # type: ignore[attr-defined]
        body = self._request_body()
        if self.command == "POST":
            # Before forwarding: the reply can reach the SSE stream first.
            proxy.recorder.on_post(self.path, body)
        connection = proxy.open_upstream()
        try:
            connection.request(
                self.command,
                self.path,
                body=body if body or self.command != "GET" else None,
                headers=self._upstream_headers(proxy),
            )
            response = connection.getresponse()
        except OSError:
            proxy.close_upstream(connection)
            self._bad_gateway()
            return
        try:
            self._relay(response, proxy)
        finally:
            proxy.close_upstream(connection)

    def _request_body(self) -> bytes:
        length = self.headers.get("Content-Length")
        if length is not None:
            return self.rfile.read(int(length))
        if "chunked" in self.headers.get("Transfer-Encoding", "").lower():
            return self._chunked_body()
        return b""

    def _chunked_body(self) -> bytes:
        body = b""
        while size := int(self.rfile.readline().split(b";")[0].strip() or b"0", 16):
            body += self.rfile.read(size)
            self.rfile.readline()
        while self.rfile.readline() not in (b"\r\n", b"\n", b""):
            pass
        return body

    def _upstream_headers(self, proxy: McpRecordingProxy) -> dict[str, str]:
        headers = {
            name: value
            for name, value in self.headers.items()
            if name.lower() not in _HOP_BY_HOP
        }
        headers["Host"] = proxy.upstream_netloc
        return headers

    def _bad_gateway(self) -> None:
        self.send_response_only(502, "Bad Gateway")
        self.send_header("Content-Length", "0")
        self.end_headers()
        self.close_connection = True

    def _relay(self, response: http.client.HTTPResponse, proxy: Any) -> None:
        self.send_response_only(response.status, response.reason)
        for name, value in response.getheaders():
            if name.lower() not in _HOP_BY_HOP:
                self.send_header(name, value)
        length = response.getheader("Content-Length")
        if not response.chunked and length is not None:
            data = response.read()
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
            return
        stream = (
            proxy.recorder.stream()
            if "text/event-stream" in (response.getheader("Content-Type") or "")
            else None
        )
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self.close_connection = True
        self._stream(response, stream)

    def _stream(
        self, response: http.client.HTTPResponse, stream: SseStream | None
    ) -> None:
        try:
            while data := response.read1(65536):
                if stream is not None:
                    stream.feed(data)
                self.wfile.write(b"%x\r\n%s\r\n" % (len(data), data))
                self.wfile.flush()
            self.wfile.write(b"0\r\n\r\n")
        except _STREAM_CUT:
            return


class McpRecordingProxy(LoopbackService):
    """Forward ``upstream_url``'s server on a loopback port and record calls."""

    handler = _Handler

    def __init__(self, upstream_url: str) -> None:
        super().__init__()
        self.upstream_host, self.upstream_port = loopback_address(upstream_url)
        self.upstream_netloc = f"{self.upstream_host}:{self.upstream_port}"
        self.path = urlsplit(upstream_url).path or "/"
        self.recorder = McpCallRecorder()
        self._lock = threading.Lock()
        self._open: set[http.client.HTTPConnection] = set()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}{self.path}"

    def open_upstream(self) -> http.client.HTTPConnection:
        connection = http.client.HTTPConnection(self.upstream_host, self.upstream_port)
        with self._lock:
            self._open.add(connection)
        return connection

    def close_upstream(self, connection: http.client.HTTPConnection) -> None:
        with self._lock:
            self._open.discard(connection)
        _shut(connection)

    def release(self) -> None:
        with self._lock:
            connections, self._open = list(self._open), set()
        for connection in connections:
            _shut(connection)

    def calls(self) -> list[dict[str, Any]]:
        return self.recorder.calls()

    def write_calls(self, run_dir: Path) -> Path:
        """Write ``mcp_capture/calls.jsonl`` and return its path."""

        return write_jsonl(Path(run_dir) / CAPTURE_DIR / RECORD_NAME, self.calls())


def _shut(connection: http.client.HTTPConnection) -> None:
    sock = connection.sock
    if sock is not None:
        try:
            sock.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
    connection.close()
