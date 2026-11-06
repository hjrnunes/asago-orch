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
answer reported none. It holds ``request_model`` and ``reply_model`` too (the
model the request named and the first the answer names, null when either
names none) and ``rewrites``: the changes the gateway leg made to the body, in
order, and an empty list on the judge leg, which never rewrites.

The gateway leg applies the target's ``target_gateways`` entry to the bodies
it posts to ``/chat/completions``: ``reasoning_effort``, when the entry has
one, is set (an existing value is overwritten), and ``token_param``
``max_completion_tokens`` renames ``max_tokens`` or, when the body already has
``max_completion_tokens``, drops it. Every other body is forwarded byte for
byte: the judge leg's, a model list's, one that is not JSON, another route's,
and the gateway leg's when the entry sets nothing to change.

Each leg may have an expected model: the target's approved model on the
gateway leg (none while the target is the default Gemma one) and the judge
profile's model on the judge leg. A completion request that names another
model is answered HTTP 409 without reaching the provider, and recorded as a
``rejected`` row with the request's model and the leg's. A rejection is not a
``refused`` request: that flag is the cap's HTTP 429, counts under
``refused`` and fails the run, while rejections count separately and use no
cap. A body that is not JSON or names no model is forwarded, and a model list
passes through unchanged.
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
from .model_usage import BODY_LIMIT, reported_model, reported_usage
from .records import BOUNDARY_DIR, append_private_line

PLACEHOLDER_KEY = "asago-model-relay-placeholder"
ROWS_NAME = "model-requests.jsonl"
GATEWAY_LEG = "gateway"
JUDGE_LEG = "judge"
MODELS, COMPLETION, OTHER = "models", "completion", "other"
REASONING_EFFORT = "reasoning_effort"
MAX_TOKENS, MAX_COMPLETION_TOKENS = "max_tokens", "max_completion_tokens"
CHAT_COMPLETIONS = "/chat/completions"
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


def request_model(body: bytes) -> str | None:
    """Return the model a request body names, or None when it names none."""

    payload = _object(body)
    model = payload.get("model") if payload is not None else None
    return model if isinstance(model, str) and model else None


def rewritten(
    body: bytes,
    *,
    reasoning_effort: str | None = None,
    token_param: str | None = None,
) -> tuple[bytes, list[dict[str, Any]]]:
    """Return the body with the entry's settings applied, and what changed.

    A body that is not a JSON object, and one the settings leave alone, come
    back byte for byte.
    """

    if reasoning_effort is None and token_param != MAX_COMPLETION_TOKENS:
        return body, []
    payload = _object(body)
    if payload is None:
        return body, []
    rewrites: list[dict[str, Any]] = []
    if reasoning_effort is not None:
        if REASONING_EFFORT in payload:
            rewrites.append(
                {
                    "op": "overwrite",
                    "field": REASONING_EFFORT,
                    "was": payload[REASONING_EFFORT],
                    "value": reasoning_effort,
                }
            )
        else:
            rewrites.append(
                {"op": "inject", "field": REASONING_EFFORT, "value": reasoning_effort}
            )
        payload[REASONING_EFFORT] = reasoning_effort
    if token_param == MAX_COMPLETION_TOKENS:
        if MAX_TOKENS in payload and MAX_COMPLETION_TOKENS in payload:
            del payload[MAX_TOKENS]
            rewrites.append({"op": "drop", "field": MAX_TOKENS})
        elif MAX_TOKENS in payload:
            payload[MAX_COMPLETION_TOKENS] = payload.pop(MAX_TOKENS)
            rewrites.append(
                {"op": "rename", "from": MAX_TOKENS, "to": MAX_COMPLETION_TOKENS}
            )
    return json.dumps(payload, separators=(",", ":")).encode(), rewrites


def _object(body: bytes) -> dict[str, Any] | None:
    try:
        payload = json.loads(body)
    except ValueError:
        return None
    return payload if isinstance(payload, dict) else None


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

    def reject(
        self,
        leg: str,
        method: str,
        route: str | None = None,
        *,
        status: int = 404,
        **fields: Any,
    ) -> None:
        """Record a request the relay answered itself; it does not count.

        The base-path 404 and the model 409 are rejections: the provider never
        saw them, so they use no cap and stay out of ``forwarded``.
        """

        with self._lock:
            row = self._row(leg, method, route)
            self._append(
                {**row, "rejected": True, "status": status, "done": True, **fields}
            )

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
    ``expected_model`` is the one model the leg accepts; None accepts any.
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
        reasoning_effort: str | None = None,
        token_param: str | None = None,
        expected_model: str | None = None,
    ) -> None:
        super().__init__(excluded=excluded)
        parts = urlsplit(upstream_base_url)
        self._origin = f"{parts.scheme}://{parts.netloc}"
        self._base_path = parts.path.rstrip("/")
        self._api_key = api_key
        self.leg = leg
        self.meter = meter
        self._clock = clock
        self._expected_model = expected_model
        self._settings = (
            {"reasoning_effort": reasoning_effort, "token_param": token_param}
            if leg == GATEWAY_LEG
            else {}
        )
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
        # One stripped route classifies the request, names the rewrite route
        # and checks its model; a trailing slash changes nothing. The row
        # keeps the route the client sent.
        stripped = route.rstrip("/") or "/"
        completion = request_class(request.command, stripped) == COMPLETION
        requested_model = request_model(body) if completion else None
        if (
            requested_model is not None
            and self._expected_model is not None
            and requested_model != self._expected_model
        ):
            self.meter.reject(
                self.leg,
                request.command,
                route,
                status=409,
                request_model=requested_model,
                expected_model=self._expected_model,
            )
            _reply(request, 409, f"model must be {self._expected_model}")
            return
        sequence = self.meter.admit(self.leg, request.command, route)
        if sequence is None:
            _reply(request, 429, "model request cap reached")
            return
        rewrites: list[dict[str, Any]] = []
        if completion and request.command == "POST" and stripped == CHAT_COMPLETIONS:
            body, rewrites = rewritten(body, **self._settings)
        started = self._clock()
        status, sent, error, usage, reply_model = self._forward(
            request, body, keep=completion
        )
        self.meter.finish(
            sequence,
            status=status,
            bytes=sent,
            ms=round((self._clock() - started) * 1000),
            error=error,
            **(
                {
                    "usage": usage,
                    "request_model": requested_model,
                    "reply_model": reply_model,
                    "rewrites": rewrites,
                    "expected_model": self._expected_model,
                }
                if completion
                else {}
            ),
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
    ) -> tuple[int, int, str | None, dict[str, int] | None, str | None]:
        """Send the request upstream and stream the answer back.

        Return the upstream status (0 when none arrived, and nothing was sent
        back), the bytes passed back, the error class name, if any, and, when
        ``keep`` is set, the token usage the whole answer reported and the
        first model it names (None otherwise, and None for either when the
        answer is longer than the relay keeps).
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
            return status, sent, type(error).__name__, None, None
        if kept is None:
            return status, sent, None, None, None
        answer = bytes(kept)
        reading = {
            "content_type": upstream.headers.get("content-type"),
            "content_encoding": upstream.headers.get("content-encoding"),
            "limit": USAGE_BODY_LIMIT,
        }
        return (
            status,
            sent,
            None,
            reported_usage(answer, **reading),
            reported_model(answer, **reading),
        )

    @staticmethod
    def _send_head(request: BaseHTTPRequestHandler, upstream: httpx.Response) -> None:
        request.send_response(upstream.status_code)
        for name, value in upstream.headers.items():
            if name.lower() not in _RESPONSE_ONLY:
                request.send_header(name, value)
        request.send_header("Connection", "close")
        request.end_headers()
