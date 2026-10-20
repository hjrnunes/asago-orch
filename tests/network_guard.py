"""Refuse outbound sockets in tests.

``install`` makes ``socket.socket.connect``, ``socket.socket.connect_ex`` and
``socket.create_connection`` raise ``RuntimeError("network blocked in tests:
<address>")`` for every address except ``127.0.0.1``, ``::1`` and a Unix
socket path. A hostname is refused too, before any DNS lookup, so a test that
needs a local server names it by IP address.
"""

from __future__ import annotations

import socket
from typing import Any

import pytest

LOOPBACK_HOSTS = frozenset({"127.0.0.1", "::1"})

_connect = socket.socket.connect
_connect_ex = socket.socket.connect_ex
_create_connection = socket.create_connection


def allowed(address: Any) -> bool:
    """Return True for a loopback IP address or a Unix socket path."""

    if isinstance(address, (str, bytes, bytearray)):
        return True
    if isinstance(address, tuple) and address:
        return address[0] in LOOPBACK_HOSTS
    return False


def _refuse(address: Any) -> RuntimeError:
    return RuntimeError(f"network blocked in tests: {address!r}")


def install(monkeypatch: pytest.MonkeyPatch) -> None:
    """Patch the socket entry points for the duration of one test."""

    def connect(self: socket.socket, address: Any) -> None:
        if not allowed(address):
            raise _refuse(address)
        return _connect(self, address)

    def connect_ex(self: socket.socket, address: Any) -> int:
        if not allowed(address):
            raise _refuse(address)
        return _connect_ex(self, address)

    def create_connection(address: Any, *args: Any, **kwargs: Any) -> socket.socket:
        if not allowed(address):
            raise _refuse(address)
        return _create_connection(address, *args, **kwargs)

    monkeypatch.setattr(socket.socket, "connect", connect)
    monkeypatch.setattr(socket.socket, "connect_ex", connect_ex)
    monkeypatch.setattr(socket, "create_connection", create_connection)
