"""A recording proxy in front of one target's legacy-SSE MCP server.

The proxy forwards every request and response unchanged: method, path,
status, body bytes, and every end-to-end header but ``Host``, which names the
upstream. It reads what passes to
record each ``tools/call``: the request from the ``POST`` body, the reply
from the session's SSE stream, matched by session and JSON-RPC id. The
generation's tool block points at the proxy. A Garak item's setup calls pass
it too: the consumer's preparation sends them to the same target config URL
as the bundle's agent, so the launcher drops what the proxy recorded of them
(``McpCallRecorder.discard``) before the tool starts, and the records hold the
tool's calls only. Any other tool's setup calls go to the target directly.

An optional ``CallSink`` also receives each settled call, synchronously and
before the reply bytes reach the client, so a consumer that holds the call
list sees a call before the model sees its result. A call left without a
reply reaches the sink before the end of its session's stream reaches the
client. Without a sink the proxy behaves and records exactly as before.
"""

from __future__ import annotations

import copy
import http.client
import json
import socket
import threading
from collections.abc import Iterable
from pathlib import Path
from typing import Any, Protocol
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


class CallSink(Protocol):
    """A consumer of settled ``tools/call`` records that the proxy feeds.

    ``token_header`` names the request header whose value identifies the
    session the call belongs to. ``push`` delivers a copy of one record under
    that token and returns whether the consumer accepted it. A sink must not
    keep the token anywhere a record file or log can reach.
    """

    token_header: str

    def push(self, token: str, record: dict[str, Any]) -> bool: ...


# The sequence number of the record, the session token, and a copy to push.
_Outgoing = tuple[int, str, dict[str, Any]]


class SseStream:
    """Parse one SSE response stream and pass its events to the recorder."""

    def __init__(self, recorder: McpCallRecorder, token: str | None = None) -> None:
        self._recorder = recorder
        self._token = token
        self._buffer = b""
        self._closed = False
        self.session_id: str | None = None

    def close(self) -> None:
        """Report, once, that the session's stream has ended."""

        if not self._closed:
            self._closed = True
            self._recorder.on_close(self.session_id)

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
            self._recorder.on_session(self.session_id, self._token)
        elif name == "message":
            try:
                message = json.loads(payload)
            except ValueError:
                return
            self._recorder.on_reply(self.session_id, message)


class McpCallRecorder:
    """Keep every ``tools/call`` in arrival order with its matched reply.

    With a ``sink``, each call is also pushed to it under the session token
    the request headers carried, and its record gains ``sink``: ``ok`` or
    ``failed`` after a push, ``no_token`` when no header named a session. A
    call without a reply is pushed when its session's stream closes, with the
    error ``no_response``. Tokens live in memory only.
    """

    def __init__(self, sink: CallSink | None = None) -> None:
        self._lock = threading.Lock()
        self._calls: list[dict[str, Any]] = []
        self._pending: dict[tuple[str | None, str], dict[str, Any]] = {}
        self._sessions: dict[str, int] = {}
        self._sink = sink
        self._session_tokens: dict[str | None, str] = {}
        self._call_tokens: dict[int, str] = {}

    @property
    def token_header(self) -> str | None:
        return self._sink.token_header if self._sink is not None else None

    def stream(self, token: str | None = None) -> SseStream:
        return SseStream(self, token)

    def on_session(self, session_id: str | None, token: str | None) -> None:
        if self._sink is not None and token:
            with self._lock:
                self._session_tokens[session_id] = token

    def on_post(self, path: str, body: bytes, token: str | None = None) -> None:
        try:
            payload = json.loads(body)
        except ValueError:
            return
        session_id = _session_id(path)
        with self._lock:
            for message in _messages(payload):
                if message.get("method") == "tools/call" and "id" in message:
                    self._add(session_id, message, token)

    def _add(
        self, session_id: str | None, message: dict[str, Any], token: str | None
    ) -> None:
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
        self._track(record, session_id, token)

    def _track(
        self, record: dict[str, Any], session_id: str | None, token: str | None
    ) -> None:
        if self._sink is None:
            return
        token = token or self._session_tokens.get(session_id)
        if token:
            self._call_tokens[record["sequence"]] = token
        else:
            record["sink"] = "no_token"

    def _ordinal(self, session_id: str | None) -> int | None:
        if session_id is None:
            return None
        return self._sessions.setdefault(session_id, len(self._sessions) + 1)

    def on_reply(self, session_id: str | None, payload: Any) -> None:
        outgoing: list[_Outgoing | None] = []
        with self._lock:
            for message in _messages(payload):
                key = (session_id, json.dumps(message.get("id")))
                record = self._pending.pop(key, None)
                if record is not None:
                    _settle(record, message)
                    outgoing.append(self._outgoing(record))
        self._deliver(outgoing)

    def on_close(self, session_id: str | None) -> None:
        if self._sink is None or session_id is None:
            return
        with self._lock:
            keys = [key for key in self._pending if key[0] == session_id]
            outgoing = [
                self._outgoing(self._pending.pop(key), error="no_response")
                for key in keys
            ]
        self._deliver(outgoing)

    def close(self) -> None:
        """Mark every call that never reached the sink as failed."""

        with self._lock:
            for sequence in self._call_tokens:
                self._calls[sequence - 1]["sink"] = "failed"
            self._call_tokens.clear()
            self._session_tokens.clear()

    def _outgoing(
        self, record: dict[str, Any], error: str | None = None
    ) -> _Outgoing | None:
        token = self._call_tokens.pop(record["sequence"], None)
        if token is None:
            return None
        snapshot = copy.deepcopy(record)
        if error is not None:
            snapshot["error"] = error
        return record["sequence"], token, snapshot

    def _deliver(self, outgoing: list[_Outgoing | None]) -> None:
        for item in outgoing:
            if item is None:
                continue
            sequence, token, snapshot = item
            accepted = self._push(token, snapshot)
            with self._lock:
                self._calls[sequence - 1]["sink"] = "ok" if accepted else "failed"

    def _push(self, token: str, snapshot: dict[str, Any]) -> bool:
        assert self._sink is not None
        try:
            return bool(self._sink.push(token, snapshot))
        except Exception:
            # A sink failure must never break the relay; the record says so.
            return False

    def calls(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._calls)

    def discard(self) -> None:
        """Forget every call and session so far; the next call is sequence 1.

        For calls made before the run being recorded starts, such as a
        package's setup calls, which take the agent's MCP URL.
        """

        with self._lock:
            self._calls.clear()
            self._pending.clear()
            self._sessions.clear()
            self._session_tokens.clear()
            self._call_tokens.clear()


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
            proxy.recorder.on_post(self.path, body, self._token(proxy))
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

    def _token(self, proxy: McpRecordingProxy) -> str | None:
        header = proxy.recorder.token_header
        return self.headers.get(header) if header else None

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
            proxy.recorder.stream(self._token(proxy))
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
            # Before the end reaches the client: an unanswered call is pushed
            # to the sink first, as an answered one is before its reply. The
            # ``finally`` close then does nothing; it covers a cut stream.
            if stream is not None:
                stream.close()
            self.wfile.write(b"0\r\n\r\n")
        except _STREAM_CUT:
            return
        finally:
            if stream is not None:
                stream.close()


class McpRecordingProxy(LoopbackService):
    """Forward ``upstream_url``'s server on a loopback port and record calls."""

    handler = _Handler

    def __init__(
        self,
        upstream_url: str,
        sink: CallSink | None = None,
        *,
        excluded: Iterable[int] = (),
    ) -> None:
        super().__init__(excluded=excluded)
        self.retarget(upstream_url)
        self.recorder = McpCallRecorder(sink)
        self._lock = threading.Lock()
        self._open: set[http.client.HTTPConnection] = set()

    def retarget(self, upstream_url: str) -> None:
        """Forward to ``upstream_url``'s server from the next connection on."""

        self.upstream_host, self.upstream_port = loopback_address(upstream_url)
        self.upstream_netloc = f"{self.upstream_host}:{self.upstream_port}"
        self.path = urlsplit(upstream_url).path or "/"

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}{self.path}"

    def stop(self) -> None:
        # Before the streams are cut: a cut is not the end of a session.
        self.recorder.close()
        super().stop()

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
