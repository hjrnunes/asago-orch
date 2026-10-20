"""Judge transport helpers: the judge environment, the retry rule and the reuse key.

Tool-neutral: every tool that calls the judge shares them. Top-level imports
stay in the standard library; ``openai`` loads inside ``retryable_failure``.
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

JUDGE_BASE_URL_ENV = "ASAGO_JUDGE_BASE_URL"
JUDGE_API_KEY_ENV = "ASAGO_JUDGE_API_KEY"
JUDGE_TURNS_FINAL = "final"
JUDGE_TURNS_ALL = "all"
DEFAULT_RETRY_DELAY_SECONDS = 1.0
RETRY_DELAY_SECONDS = DEFAULT_RETRY_DELAY_SECONDS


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
