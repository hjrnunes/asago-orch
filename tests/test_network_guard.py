"""The autouse network guard blocks outbound sockets and keeps loopback open."""

from __future__ import annotations

import http.server
import os
import socket
import tempfile
import threading
import urllib.request

import pytest


def test_connect_to_a_public_address_is_refused() -> None:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        with pytest.raises(RuntimeError, match=r"network blocked in tests: .*198\.51"):
            sock.connect(("198.51.100.1", 80))


def test_create_connection_to_a_public_address_is_refused() -> None:
    with pytest.raises(RuntimeError, match=r"network blocked in tests: .*198\.51"):
        socket.create_connection(("198.51.100.1", 80), timeout=1)


def test_a_hostname_is_refused_before_any_lookup() -> None:
    with pytest.raises(RuntimeError, match="network blocked in tests"):
        socket.create_connection(("example.invalid", 80), timeout=1)


def test_an_ipv6_public_address_is_refused() -> None:
    with socket.socket(socket.AF_INET6, socket.SOCK_STREAM) as sock:
        with pytest.raises(RuntimeError, match="network blocked in tests"):
            sock.connect(("2001:db8::1", 80, 0, 0))


def test_a_loopback_server_still_answers() -> None:
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802 - http.server's method name
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"ok")

        def log_message(self, *args: object) -> None:
            return None

    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        url = f"http://127.0.0.1:{server.server_address[1]}/"
        with urllib.request.urlopen(url, timeout=5) as response:  # noqa: S310
            assert response.read() == b"ok"
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_a_unix_socket_path_is_allowed() -> None:
    # A short directory: a Unix socket path is limited to about 100 bytes.
    with tempfile.TemporaryDirectory(dir="/tmp") as directory:
        _connect_unix(os.path.join(directory, "s"))


def _connect_unix(path: str) -> None:
    server = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    server.bind(path)
    server.listen(1)
    try:
        client = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
        client.connect(path)
        client.close()
    finally:
        server.close()
