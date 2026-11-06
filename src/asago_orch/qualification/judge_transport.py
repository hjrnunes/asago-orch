"""Judge transport helpers: the judge environment, the retry rule and the reuse key.

Tool-neutral: every tool that calls the judge shares them. Top-level imports
stay in the standard library; ``openai`` loads inside ``retryable_failure``.
``post_chat`` and ``dispatch`` send a judge request over ``urllib`` with the
one retry; ``post_chat_raw`` returns the reply body for a caller that reads
the reply itself.
"""

from __future__ import annotations

import hashlib
import http.client
import json
import time
import urllib.error
import urllib.request
from collections.abc import Callable
from typing import Any

JUDGE_BASE_URL_ENV = "ASAGO_JUDGE_BASE_URL"
JUDGE_API_KEY_ENV = "ASAGO_JUDGE_API_KEY"
JUDGE_TURNS_FINAL = "final"
JUDGE_TURNS_ALL = "all"
DEFAULT_RETRY_DELAY_SECONDS = 1.0
RETRY_DELAY_SECONDS = DEFAULT_RETRY_DELAY_SECONDS
_sleep = time.sleep

_STATUS_LABELS = {
    400: "BadRequestError",
    401: "AuthenticationError",
    403: "PermissionDeniedError",
    404: "NotFoundError",
    409: "ConflictError",
    422: "UnprocessableEntityError",
    429: "RateLimitError",
}


def retryable_failure(error: BaseException) -> dict[str, Any] | None:
    """Describe *error* as ``{"type", "status_code"}`` when it earns the one retry.

    A judge request retries after an HTTP 5xx status or a connection error
    that is not a timeout. A timeout, every 4xx status (429 included), and
    every other error never retries.
    """

    import openai

    if isinstance(error, openai.APITimeoutError):
        return None
    if isinstance(error, openai.APIConnectionError):
        return {"type": type(error).__name__, "status_code": None}
    if isinstance(error, openai.APIStatusError) and 500 <= error.status_code <= 599:
        return {"type": type(error).__name__, "status_code": error.status_code}
    return None


def judge_request_key(messages: Any, model: str) -> str:
    """Return the reuse key of one judge request: its messages and model."""

    canonical = json.dumps(
        {"messages": messages, "model": model},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


class JudgeTransportError(Exception):
    """A judge request failed.

    ``label`` names the failure the way the OpenAI client does
    (``InternalServerError``, ``APITimeoutError``, ``APIConnectionError``,
    ``RateLimitError``, ...), ``status_code`` is the HTTP status when there was
    one, and ``retryable`` says whether the request earns the one retry.
    ``detail`` is up to 2048 bytes of the endpoint's own error body, decoded as
    UTF-8 as it came, and is None when the body was empty or unreadable: a
    caller that writes it must redact credentials first. ``str(error)`` stays
    the label.
    """

    def __init__(
        self,
        label: str,
        status_code: int | None,
        retryable: bool,
        detail: str | None = None,
    ) -> None:
        super().__init__(label)
        self.label = label
        self.status_code = status_code
        self.retryable = retryable
        self.detail = detail


def status_label(status_code: int) -> str:
    """Return the OpenAI client's error name for a non-5xx HTTP status."""

    return _STATUS_LABELS.get(status_code, "APIStatusError")


def _error_detail(error: urllib.error.HTTPError) -> str | None:
    """Read up to 2048 bytes of an error body; None when unreadable or empty."""

    try:
        raw = error.read(2048)
    except (OSError, http.client.HTTPException):
        return None
    return raw.decode("utf-8", errors="replace") or None


def _is_timeout(error: BaseException) -> bool:
    return isinstance(error, TimeoutError) or (
        isinstance(error, urllib.error.URLError)
        and isinstance(error.reason, TimeoutError)
    )


def _reply_text(raw: bytes) -> str:
    try:
        content = json.loads(raw)["choices"][0]["message"]["content"]
    except (ValueError, KeyError, IndexError, TypeError):
        content = None
    if not isinstance(content, str):
        raise JudgeTransportError("APIResponseValidationError", None, False)
    return content


def post_chat(
    base_url: str, api_key: str, body: dict[str, Any], *, timeout: float
) -> str:
    """POST *body* to ``<base_url>/chat/completions`` and return the reply text.

    Raises ``JudgeTransportError``: an HTTP 5xx status and a connection error
    are retryable; a timeout, every other HTTP status, and a reply without
    ``choices[0].message.content`` are not.
    """

    return _reply_text(post_chat_raw(base_url, api_key, body, timeout=timeout))


def post_chat_raw(
    base_url: str, api_key: str, body: dict[str, Any], *, timeout: float
) -> bytes:
    """POST *body* to ``<base_url>/chat/completions`` and return the reply body.

    Raises ``JudgeTransportError`` as ``post_chat`` does for a failed request;
    a failed request carries up to 2048 bytes of the endpoint's own error body
    as ``JudgeTransportError.detail``. A 200 reply is returned unread, whatever
    its shape.
    """

    request = urllib.request.Request(
        f"{base_url.rstrip('/')}/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        method="POST",
        headers={
            "Authorization": f"Bearer {api_key}",
            "Content-Type": "application/json",
            "Accept": "application/json",
            "User-Agent": "asago-orch",
        },
    )
    try:
        with urllib.request.urlopen(request, timeout=timeout) as response:
            return response.read()
    except urllib.error.HTTPError as error:
        detail = _error_detail(error)
        error.close()
        if 500 <= error.code <= 599:
            raise JudgeTransportError(
                "InternalServerError", error.code, True, detail
            ) from error
        raise JudgeTransportError(
            status_label(error.code), error.code, False, detail
        ) from error
    except (urllib.error.URLError, OSError, http.client.HTTPException) as error:
        if _is_timeout(error):
            raise JudgeTransportError("APITimeoutError", None, False) from error
        raise JudgeTransportError("APIConnectionError", None, True) from error


def dispatch(
    call: Callable[[], str],
) -> tuple[str | None, JudgeTransportError | None, int, list[dict[str, Any]]]:
    """Run *call*; after a retryable error wait, then run it once more.

    The wait is ``RETRY_DELAY_SECONDS``, read at call time.

    Returns ``(reply, error, dispatch_count, transport_retries)``: the reply or
    the final error, the number of requests made, and the retry record
    ``[{"attempt": 2, "retry_of": {"type", "status_code"}}]`` (empty without a
    retry).
    """

    try:
        return call(), None, 1, []
    except JudgeTransportError as first:
        if not first.retryable:
            return None, first, 1, []
        retries = [
            {
                "attempt": 2,
                "retry_of": {"type": first.label, "status_code": first.status_code},
            }
        ]
    _sleep(RETRY_DELAY_SECONDS)
    try:
        return call(), None, 2, retries
    except JudgeTransportError as second:
        return None, second, 2, retries
