"""An OpenAI-compatible chat-completions proxy in front of the judge model.

The tool sends judge requests to a loopback URL with a placeholder key; the
proxy holds the judge endpoint and key. It counts and records every exchange
and serves a saved reply for a request whose ``judge_request_key`` it holds.

The proxy owns the judge's one retry; the tool's judge client makes none.
After an upstream HTTP 5xx status, or a transport error that is not a
timeout, the proxy sends the request once more, and records both exchanges
(``attempt`` 1 and 2). A timeout, every 4xx status (429 included), and a
failed retry pass back as the tool would see them without the proxy: the
upstream status unchanged, or a transport failure as a connection closed
unanswered.
"""

from __future__ import annotations

import copy
import json
import threading
import time
from collections.abc import Mapping
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

import httpx

from ..judge_transport import judge_request_key
from ..safe_lifecycle import scrub_service_log
from .loopback import LoopbackService, QuietHandler
from .records import BOUNDARY_DIR, write_jsonl

PLACEHOLDER_KEY = "asago-judge-proxy-placeholder"
RECORD_NAME = "judge-exchanges.jsonl"
RETRY_DELAY_SECONDS = 1.0
# Longer than the OpenAI SDK's default read timeout (600 s), so the tool's
# own timeout fires first, as it did without the proxy.
UPSTREAM_TIMEOUT = httpx.Timeout(660.0, connect=5.0)

_DROPPED_HEADERS = {
    "authorization",
    "host",
    "content-length",
    "connection",
    "keep-alive",
    "transfer-encoding",
    "accept-encoding",
}


def retryable(status: int | None, error: BaseException | None) -> bool:
    """Return whether an upstream answer earns the one retry."""

    if error is not None:
        return isinstance(error, httpx.TransportError) and not isinstance(
            error, httpx.TimeoutException
        )
    return status is not None and 500 <= status <= 599


def completion_body(content: str, model: Any) -> dict[str, Any]:
    """Return a chat completion whose one choice carries ``content``."""

    return {
        "id": "judge-proxy-replay",
        "object": "chat.completion",
        "created": 0,
        "model": model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": content},
                "finish_reason": "stop",
            }
        ],
    }


def _request_fields(body: bytes) -> tuple[Any, Any, str | None]:
    try:
        payload = json.loads(body)
    except ValueError:
        return None, None, None
    if not isinstance(payload, dict) or not isinstance(payload.get("messages"), list):
        return None, None, None
    messages, model = payload["messages"], payload.get("model")
    return messages, model, judge_request_key(messages, model)


def _reply_text(payload: bytes) -> Any:
    try:
        return json.loads(payload)["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        return None


def secret_values(base_url: str, api_key: str) -> list[str]:
    """Return the judge endpoint, its host forms, and the key."""

    parsed = urlparse(base_url)
    values = [base_url, base_url.rstrip("/"), api_key]
    return [value for value in (*values, parsed.netloc, parsed.hostname) if value]


class _Handler(QuietHandler):
    def do_POST(self) -> None:
        proxy: JudgeProxy = self.server.service  # type: ignore[attr-defined]
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        answer = proxy.exchange(self.path, body, dict(self.headers.items()))
        if answer is None:
            self.close_connection = True
            return
        status, content_type, payload = answer
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)


class JudgeProxy(LoopbackService):
    """Serve judge chat completions on loopback.

    ``upstream`` is the judge ``(base_url, api_key)``; without it, only saved
    replies are served and every other request is a recorded miss (404).
    ``saved`` maps ``judge_request_key`` to a saved raw reply.
    """

    handler = _Handler

    def __init__(
        self,
        *,
        upstream: tuple[str, str] | None = None,
        saved: Mapping[str, str] | None = None,
        transport: httpx.BaseTransport | None = None,
        retry_delay: float = RETRY_DELAY_SECONDS,
    ) -> None:
        super().__init__()
        self._retry_delay = retry_delay
        self._upstream = upstream
        self._saved = dict(saved or {})
        self._client = (
            httpx.Client(timeout=UPSTREAM_TIMEOUT, transport=transport)
            if upstream is not None
            else None
        )
        self._lock = threading.Lock()
        self._exchanges: list[dict[str, Any]] = []

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def exchange(
        self, path: str, body: bytes, headers: dict[str, str]
    ) -> tuple[int, str, bytes] | None:
        """Answer one request; None closes the connection unanswered."""

        messages, model, key = _request_fields(body)
        record: dict[str, Any] = {
            "key": key,
            "model": model,
            "messages": messages,
            "status": None,
            "reply": None,
            "error": None,
        }
        saved = self._saved.get(key) if key is not None else None
        if saved is not None:
            record.update(source="replay", status=200, reply=saved)
            self._append(record, attempt=1)
            return 200, "application/json", self._encode(saved, model)
        if self._client is None:
            record.update(source="miss", status=404)
            self._append(record, attempt=1)
            return 404, "application/json", b'{"error":{"message":"no reply"}}'
        record["source"] = "upstream"
        answer, error = self._forward(path, body, headers, record)
        self._append(record, attempt=1)
        if not retryable(answer[0] if answer else None, error):
            return answer
        time.sleep(self._retry_delay)
        retry = {**record, "status": None, "reply": None, "error": None}
        answer, _error = self._forward(path, body, headers, retry)
        self._append(retry, attempt=2)
        return answer

    @staticmethod
    def _encode(content: str, model: Any) -> bytes:
        return json.dumps(completion_body(content, model)).encode("utf-8")

    def _forward(
        self, path: str, body: bytes, headers: dict[str, str], record: dict[str, Any]
    ) -> tuple[tuple[int, str, bytes] | None, httpx.HTTPError | None]:
        """Send the request upstream; return the answer, or None and the error."""

        assert self._client is not None and self._upstream is not None
        base_url, api_key = self._upstream
        forwarded = {
            name: value
            for name, value in headers.items()
            if name.lower() not in _DROPPED_HEADERS
        }
        forwarded["Authorization"] = f"Bearer {api_key}"
        try:
            response = self._client.post(
                base_url.rstrip("/") + path, content=body, headers=forwarded
            )
        except httpx.HTTPError as error:
            record["error"] = type(error).__name__
            return None, error
        record.update(status=response.status_code, reply=_reply_text(response.content))
        content_type = response.headers.get("content-type", "application/json")
        return (response.status_code, content_type, response.content), None

    def _append(self, record: dict[str, Any], *, attempt: int) -> None:
        with self._lock:
            self._exchanges.append(
                {"sequence": len(self._exchanges) + 1, **record, "attempt": attempt}
            )

    def exchanges(self) -> list[dict[str, Any]]:
        with self._lock:
            return copy.deepcopy(self._exchanges)

    def request_count(self) -> int:
        """Return the judge requests the tool made: each first attempt."""

        return sum(1 for item in self.exchanges() if item["attempt"] == 1)

    def upstream_calls(self) -> int:
        return sum(1 for item in self.exchanges() if item["source"] == "upstream")

    def write_exchanges(self, run_dir: Path) -> Path:
        """Write ``boundary/judge-exchanges.jsonl``, scrubbed, and return it."""

        path = write_jsonl(Path(run_dir) / BOUNDARY_DIR / RECORD_NAME, self.exchanges())
        if self._upstream is not None:
            scrub_service_log(path, secret_values(*self._upstream))
        return path

    def stop(self) -> None:
        super().stop()
        if self._client is not None:
            self._client.close()
