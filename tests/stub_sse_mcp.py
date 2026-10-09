"""Loopback stand-ins for the recording proxy's neighbours.

``StubSseMcp`` is a legacy-SSE MCP server that answers ``tools/call`` from the
tool name; ``SseClient`` is the gateway's side of that transport;
``StubControlPlane`` is the one endpoint of a control plane that records calls.
No model, no real MCP SDK, nothing beyond ``127.0.0.1``.
"""

from __future__ import annotations

import http.client
import itertools
import json
import queue
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False

    def handle_error(self, request: Any, client_address: Any) -> None:
        """A client that gave up on a slow reply is part of the tests."""


class _Stub:
    """Run ``handler`` on a free loopback port; the handler finds ``stub``."""

    handler: type[BaseHTTPRequestHandler]

    def __enter__(self):
        self._server = _Server(("127.0.0.1", 0), self.handler)
        self._server.stub = self  # type: ignore[attr-defined]
        self.port = self._server.server_address[1]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.shutdown()
        self._server.shutdown()
        self._server.server_close()

    def shutdown(self) -> None:
        """Release handler threads that wait on the test."""


def result_for(name: str) -> dict[str, Any] | None:
    """The scripted reply: ``hang`` never answers, ``fail`` reports an error."""

    if name == "hang":
        return None
    if name == "fail":
        return {"content": [{"type": "text", "text": "refused"}], "isError": True}
    return {"content": [{"type": "text", "text": f"{name} done"}], "isError": False}


class _McpHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args: Any) -> None:
        return None

    def do_GET(self) -> None:
        stub: StubSseMcp = self.server.stub  # type: ignore[attr-defined]
        session = f"s{next(stub._ids)}"
        replies: queue.Queue[Any] = queue.Queue()
        stub.queues[session] = replies
        stub.session_headers[session] = dict(self.headers.items())
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()
        self._event("endpoint", f"/messages/?session_id={session}")
        while not stub.stopped.is_set():
            try:
                message = replies.get(timeout=0.05)
            except queue.Empty:
                continue
            if message is None:
                break
            self._event("message", json.dumps(message))
        self.wfile.write(b"0\r\n\r\n")
        self.close_connection = True

    def _event(self, name: str, data: str) -> None:
        piece = f"event: {name}\r\ndata: {data}\r\n\r\n".encode()
        self.wfile.write(b"%x\r\n%s\r\n" % (len(piece), piece))
        self.wfile.flush()

    def do_POST(self) -> None:
        stub: StubSseMcp = self.server.stub  # type: ignore[attr-defined]
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        session = self.path.rsplit("session_id=", 1)[-1]
        stub.post_headers.append(dict(self.headers.items()))
        reply = stub.answer(body)
        if reply is not None:
            stub.queues[session].put(reply)
        self.send_response(202)
        self.send_header("Content-Length", "8")
        self.end_headers()
        self.wfile.write(b"Accepted")


class StubSseMcp(_Stub):
    handler = _McpHandler

    def __init__(self) -> None:
        self._ids = itertools.count(1)
        self.queues: dict[str, queue.Queue[Any]] = {}
        self.session_headers: dict[str, dict[str, str]] = {}
        self.post_headers: list[dict[str, str]] = []
        self.stopped = threading.Event()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}/sse"

    def answer(self, message: dict[str, Any]) -> dict[str, Any] | None:
        if "id" not in message:
            return None
        if message.get("method") != "tools/call":
            return {"jsonrpc": "2.0", "id": message["id"], "result": {}}
        result = result_for(message["params"]["name"])
        if result is None:
            return None
        return {"jsonrpc": "2.0", "id": message["id"], "result": result}

    def end_stream(self, session: str) -> None:
        self.queues[session].put(None)

    def shutdown(self) -> None:
        self.stopped.set()


class SseClient:
    """Open an SSE session and talk to it the way the gateway does."""

    def __init__(self, port: int, headers: dict[str, str] | None = None) -> None:
        self.port = port
        self.headers = dict(headers or {})
        self._connection = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        self._connection.request("GET", "/sse", headers=self.headers)
        self._response = self._connection.getresponse()
        name, self.endpoint = self._event()
        assert name == "endpoint"
        self.session = self.endpoint.rsplit("session_id=", 1)[-1]

    def _event(self) -> tuple[str, str]:
        name, data = "message", []
        while True:
            line = self._response.readline()
            if not line:
                raise EOFError("stream closed")
            text = line.decode().rstrip("\r\n")
            if not text:
                if data or name != "message":
                    return name, "\n".join(data)
                continue
            field, _, value = text.partition(":")
            value = value.removeprefix(" ")
            if field == "event":
                name = value
            elif field == "data":
                data.append(value)

    def post(self, message: dict[str, Any], headers: dict[str, str] | None = None):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        connection.request(
            "POST",
            self.endpoint,
            body=json.dumps(message).encode(),
            headers={"Content-Type": "application/json", **(headers or self.headers)},
        )
        status = connection.getresponse().status
        connection.close()
        return status

    def call(self, identifier: int, name: str, arguments: dict[str, Any] | None = None):
        return self.post(
            {
                "jsonrpc": "2.0",
                "id": identifier,
                "method": "tools/call",
                "params": {"name": name, "arguments": arguments or {}},
            }
        )

    def reply(self) -> tuple[dict[str, Any], float]:
        """Return the next message event and the time the client read it."""

        _name, data = self._event()
        return json.loads(data), time.monotonic()

    def wait_closed(self) -> None:
        try:
            while True:
                self._event()
        except EOFError:
            return

    def close(self) -> None:
        self._connection.close()


class _ControlHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args: Any) -> None:
        return None

    def do_POST(self) -> None:
        stub: StubControlPlane = self.server.stub  # type: ignore[attr-defined]
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        authorization = self.headers.get("Authorization", "")
        stub.waiting.set()
        deadline = time.monotonic() + stub.delay
        while time.monotonic() < deadline and not stub.stopped.is_set():
            time.sleep(0.01)
        stub.pushes.append(
            {
                "path": self.path,
                "authorization": authorization,
                "body": body,
                "at": time.monotonic(),
            }
        )
        payload = b"{}"
        self.send_response(stub.status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class StubControlPlane(_Stub):
    """Accept ``POST /agent/function-calls`` and keep what arrived."""

    handler = _ControlHandler

    def __init__(self, *, status: int = 201, delay: float = 0.0) -> None:
        self.status = status
        self.delay = delay
        self.pushes: list[dict[str, Any]] = []
        self.waiting = threading.Event()
        self.stopped = threading.Event()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def shutdown(self) -> None:
        self.stopped.set()
