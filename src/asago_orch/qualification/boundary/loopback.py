"""A threaded HTTP service on a free loopback port."""

from __future__ import annotations

import errno
import threading
from collections.abc import Iterable
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from typing import Any
from urllib.parse import urlsplit

from asago_orch.qualification.safe_lifecycle import select_free_port

LOOPBACK_HOST = "127.0.0.1"
_LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1"}
# How an OpenShell sandbox names the host: it reaches a host loopback service
# at this name and the service's port.
SANDBOX_HOST = "host.openshell.internal"
# How many times a service retries a port another process took between the
# free probe and the bind before it gives up.
BIND_ATTEMPTS = 5


def loopback_address(url: str) -> tuple[str, int]:
    """Return the host and port of a loopback ``http`` URL, or refuse it."""

    parts = urlsplit(url)
    if parts.scheme != "http" or parts.hostname not in _LOOPBACK_HOSTS:
        raise ValueError("boundary upstream must be a loopback http URL")
    return parts.hostname, parts.port or 80


def sandbox_url(url: str) -> str:
    """Return a loopback ``http`` URL as an OpenShell sandbox reaches it.

    The port, path and query stay; only the host becomes ``SANDBOX_HOST``.
    """

    _, port = loopback_address(url)
    return urlsplit(url)._replace(netloc=f"{SANDBOX_HOST}:{port}").geturl()


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    block_on_close = False
    # The default backlog of 5 resets a burst of parallel connections.
    request_queue_size = 128


class LoopbackService:
    """Run ``handler`` on ``127.0.0.1`` at a port the run's free-port range allows.

    The port comes from
    :func:`~asago_orch.qualification.safe_lifecycle.select_free_port`, so it
    lies in the range in force (``ASAGO_ORCH_FREE_PORT_RANGE``, the projects
    overlay, else 20000-32767) and never takes a port ``excluded`` names. A
    port another process takes between the free probe and the bind is retried
    with a fresh candidate, up to ``attempts`` times.

    The handler reaches this object as ``self.server.service``.
    """

    handler: type[BaseHTTPRequestHandler]

    def __init__(
        self,
        *,
        excluded: Iterable[int] = (),
        attempts: int = BIND_ATTEMPTS,
    ) -> None:
        self._server: _Server | None = None
        self._thread: threading.Thread | None = None
        self.excluded = tuple(excluded)
        self.attempts = attempts
        self.port = 0

    def start(self) -> None:
        """Bind the first candidate that stays free, or raise why none did."""

        taken: OSError | None = None
        for _ in range(self.attempts):
            port = select_free_port(host=LOOPBACK_HOST, excluded=self.excluded)
            try:
                server = _Server((LOOPBACK_HOST, port), self.handler)
            except OSError as error:
                if error.errno != errno.EADDRINUSE:
                    raise
                taken = error
                continue
            server.service = self  # type: ignore[attr-defined]
            self._server = server
            self.port = server.server_address[1]
            self._thread = threading.Thread(
                target=server.serve_forever,
                kwargs={"poll_interval": 0.05},
                daemon=True,
            )
            self._thread.start()
            return
        raise RuntimeError(
            f"no free loopback port stayed free after {self.attempts} binds: {taken}"
        ) from taken

    def stop(self) -> None:
        server, self._server = self._server, None
        if server is None:
            return
        server.shutdown()
        server.server_close()
        self.release()
        if self._thread is not None:
            self._thread.join(timeout=5)

    def release(self) -> None:
        """Unblock handler threads still waiting on an upstream."""

    def __enter__(self) -> Any:
        self.start()
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.stop()


class QuietHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, *_args: Any) -> None:
        return None
