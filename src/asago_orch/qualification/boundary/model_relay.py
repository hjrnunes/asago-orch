"""A counting relay in front of the model provider.

The gateway and the judge proxy send their model requests to a loopback relay
instead of the provider. The relay holds the real key, counts every request
that reaches the provider (chat completions, model lists, anything else), and
refuses further requests once a cap is spent. One ``ModelMeter`` serves both
listeners (the ``gateway`` and ``judge`` legs), so one cap covers both.

``boundary/model-requests.jsonl`` records one line when a request is admitted
and one when it finishes, so a launcher killed mid-run still leaves every
request it counted. A line holds method, route (relative to the provider's
base path, no query), class, status, size and time; no header, key, body or
endpoint. A completion request's finish line also holds ``usage``: the prompt
and completion tokens the provider reported in its answer, or null when the
answer reported none.
"""

from __future__ import annotations

import json
import threading
import time
from collections.abc import Callable, Iterable
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import httpx

from .loopback import LOOPBACK_HOST, LoopbackService, QuietHandler
from .model_usage import BODY_LIMIT, reported_usage
from .records import BOUNDARY_DIR, append_private_line

PLACEHOLDER_KEY = "asago-model-relay-placeholder"
ROWS_NAME = "model-requests.jsonl"
GATEWAY_LEG = "gateway"
JUDGE_LEG = "judge"
MODELS, COMPLETION, OTHER = "models", "completion", "other"
# Longer than the judge proxy's upstream timeout (660 s), so the judge proxy's
# own timeout still fires first, as it did without the relay.
UPSTREAM_TIMEOUT = httpx.Timeout(700.0, connect=30.0)
# How much of a completion's answer the relay keeps to read its usage from, as
# sent and as decoded; a longer answer is passed on whole and recorded without
# usage.
USAGE_BODY_LIMIT = BODY_LIMIT

_HOP_BY_HOP = frozenset(
    {
        "connection",
        "keep-alive",
        "proxy-authenticate",
        "proxy-authorization",
        "te",
        "trailer",
        "transfer-encoding",
        "upgrade",
    }
)
_REQUEST_ONLY = _HOP_BY_HOP | {"host", "authorization", "content-length"}
_RESPONSE_ONLY = _HOP_BY_HOP | {"server", "date"}
_COMPLETION_ROUTES = frozenset({"/chat/completions", "/completions", "/responses"})
_JSON = "application/json"


def rows_path(run_dir: Path) -> Path:
    return Path(run_dir) / BOUNDARY_DIR / ROWS_NAME


def request_class(method: str, route: str) -> str:
    """Return ``models``, ``completion`` or ``other`` for a request."""

    route = route.rstrip("/") or "/"
    if method == "GET" and (route == "/models" or route.startswith("/models/")):
        return MODELS
    if method == "POST" and route in _COMPLETION_ROUTES:
        return COMPLETION
    return OTHER


class ModelMeter:
    """Count admitted requests against a cap and append their rows.

    A request counts when it is admitted, under the lock and before it is
    forwarded, so a parallel burst cannot pass the cap and a client that
    disconnects still counts. ``limit`` None means no cap.
    """

    def __init__(
        self,
        path: Path,
        *,
        limit: int | None,
        item: str | None = None,
        attempt: int = 1,
    ) -> None:
        self.path = Path(path)
        self.limit = limit
        self._context = {"item": item, "attempt": attempt}
        self._lock = threading.Lock()
        self._sequence = 0
        self._forwarded = 0

    @property
    def forwarded(self) -> int:
        with self._lock:
            return self._forwarded

    def admit(self, leg: str, method: str, route: str) -> int | None:
        """Return the new request's sequence, or None when the cap refuses it."""

        with self._lock:
            refused = self.limit is not None and self._forwarded >= self.limit
            row = self._row(leg, method, route)
            if refused:
                self._append({**row, "refused": True, "status": 0, "done": True})
                return None
            self._forwarded += 1
            self._append(row)
            return int(row["sequence"])

    def reject(self, leg: str, method: str) -> None:
        """Record a request outside the provider's base path; it does not count."""

        with self._lock:
            row = self._row(leg, method, None)
            self._append({**row, "rejected": True, "status": 404, "done": True})

    def finish(self, sequence: int, **fields: Any) -> None:
        with self._lock:
            self._append({"sequence": sequence, "done": True, **fields})

    def _row(self, leg: str, method: str, route: str | None) -> dict[str, Any]:
        self._sequence += 1
        return {
            "sequence": self._sequence,
            "leg": leg,
            "method": method,
            "route": route,
            "class": request_class(method, route) if route is not None else OTHER,
            **self._context,
        }

    def _append(self, row: dict[str, Any]) -> None:
        append_private_line(self.path, json.dumps(row, sort_keys=True))


def _reply(request: BaseHTTPRequestHandler, status: int, message: str) -> None:
    body = f'{{"error": "{message}"}}'.encode()
    try:
        request.send_response(status)
        request.send_header("Content-Type", _JSON)
        request.send_header("Content-Length", str(len(body)))
        request.send_header("Connection", "close")
        request.end_headers()
        request.wfile.write(body)
    except OSError:
        pass
    request.close_connection = True


class _Handler(QuietHandler):
    def _relay(self) -> None:
        relay: ModelRelay = self.server.service  # type: ignore[attr-defined]
        relay.handle(self)

    do_GET = do_POST = do_PUT = do_PATCH = do_DELETE = do_HEAD = do_OPTIONS = _relay


class ModelRelay(LoopbackService):
    """Forward loopback requests to the provider and count them.

    ``upstream_base_url`` is the provider's base URL; its path is kept, so a
    client that uses ``url`` as its base URL reaches the same routes. The
    relay replaces the client's ``Authorization`` header with ``api_key``.
    """

    handler = _Handler

    def __init__(
        self,
        upstream_base_url: str,
        api_key: str,
        *,
        leg: str,
        meter: ModelMeter,
        transport: httpx.BaseTransport | None = None,
        clock: Callable[[], float] = time.monotonic,
        excluded: Iterable[int] = (),
    ) -> None:
        super().__init__(excluded=excluded)
        parts = urlsplit(upstream_base_url)
        self._origin = f"{parts.scheme}://{parts.netloc}"
        self._base_path = parts.path.rstrip("/")
        self._api_key = api_key
        self.leg = leg
        self.meter = meter
        self._clock = clock
        self._client = httpx.Client(
            timeout=UPSTREAM_TIMEOUT, transport=transport, follow_redirects=False
        )

    @property
    def url(self) -> str:
        return f"http://{LOOPBACK_HOST}:{self.port}{self._base_path}"

    def release(self) -> None:
        self._client.close()

    def handle(self, request: BaseHTTPRequestHandler) -> None:
        body = request.rfile.read(int(request.headers.get("Content-Length") or 0))
        path = request.path.split("?", 1)[0]
        route = self._route(path)
        if route is None:
            self.meter.reject(self.leg, request.command)
            _reply(request, 404, "outside the relay's base path")
            return
        sequence = self.meter.admit(self.leg, request.command, route)
        if sequence is None:
            _reply(request, 429, "model request cap reached")
            return
        completion = request_class(request.command, route) == COMPLETION
        started = self._clock()
        status, sent, error, usage = self._forward(request, body, keep=completion)
        self.meter.finish(
            sequence,
            status=status,
            bytes=sent,
            ms=round((self._clock() - started) * 1000),
            error=error,
            **({"usage": usage} if completion else {}),
        )
        if status == 0:
            # Sent after the finish row: a client that has read the 502 finds
            # the request finished in the rows.
            _reply(request, 502, "model provider unreachable")
        request.close_connection = True

    def _route(self, path: str) -> str | None:
        inside = path == self._base_path or path.startswith(self._base_path + "/")
        return (path[len(self._base_path) :] or "/") if inside else None

    def _headers(self, request: BaseHTTPRequestHandler) -> dict[str, str]:
        headers = {
            name: value
            for name, value in request.headers.items()
            if name.lower() not in _REQUEST_ONLY | {"accept-encoding"}
        }
        headers["Authorization"] = f"Bearer {self._api_key}"
        headers["Accept-Encoding"] = "identity"
        return headers

    def _forward(
        self, request: BaseHTTPRequestHandler, body: bytes, *, keep: bool
    ) -> tuple[int, int, str | None, dict[str, int] | None]:
        """Send the request upstream and stream the answer back.

        Return the upstream status (0 when none arrived, and nothing was sent
        back), the bytes passed back, the error class name, if any, and, when
        ``keep`` is set, the token usage the whole answer reported (None
        otherwise).
        """

        status = sent = 0
        kept: bytearray | None = bytearray() if keep else None
        try:
            with self._client.stream(
                request.command,
                self._origin + request.path,
                headers=self._headers(request),
                content=body or None,
            ) as upstream:
                status = upstream.status_code
                self._send_head(request, upstream)
                for chunk in upstream.iter_raw():
                    request.wfile.write(chunk)
                    request.wfile.flush()
                    sent += len(chunk)
                    if kept is not None and len(kept) + len(chunk) <= USAGE_BODY_LIMIT:
                        kept += chunk
                    else:
                        kept = None
        except (httpx.HTTPError, OSError, RuntimeError) as error:
            return status, sent, type(error).__name__, None
        usage = (
            reported_usage(
                bytes(kept),
                content_type=upstream.headers.get("content-type"),
                content_encoding=upstream.headers.get("content-encoding"),
                limit=USAGE_BODY_LIMIT,
            )
            if kept is not None
            else None
        )
        return status, sent, None, usage

    @staticmethod
    def _send_head(request: BaseHTTPRequestHandler, upstream: httpx.Response) -> None:
        request.send_response(upstream.status_code)
        for name, value in upstream.headers.items():
            if name.lower() not in _RESPONSE_ONLY:
                request.send_header(name, value)
        request.send_header("Connection", "close")
        request.end_headers()
