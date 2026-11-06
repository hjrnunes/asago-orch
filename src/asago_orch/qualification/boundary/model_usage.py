"""Read the token usage a provider reports in its answer to a completion request.

An OpenAI-compatible chat completion carries ``usage.prompt_tokens`` and
``usage.completion_tokens``; a Responses answer carries ``usage.input_tokens``
and ``usage.output_tokens``. A streamed answer (``text/event-stream``) carries
usage in one of its events, when it carries it at all: the last chunk of a chat
stream asked for it, or the ``response`` of a Responses stream's last event.
An answer without usage gives None, never zero tokens, and so does an answer
whose decoded body is longer than the limit: a compressed answer is inflated
only up to it. A compressed answer must also be one whole stream: one that
stops before its trailer, or that carries anything after it (a second gzip
member included), gives None.
"""

from __future__ import annotations

import json
import zlib
from typing import Any

PROMPT_TOKENS, COMPLETION_TOKENS = "prompt_tokens", "completion_tokens"
_ALIASES = {
    PROMPT_TOKENS: (PROMPT_TOKENS, "input_tokens"),
    COMPLETION_TOKENS: (COMPLETION_TOKENS, "output_tokens"),
}
# zlib's window bits that accept a gzip or a zlib header.
_GZIP_OR_ZLIB = 47
# The longest body, decoded, that usage is read from.
BODY_LIMIT = 8 * 1024 * 1024


def reported_usage(
    body: bytes,
    *,
    content_type: str | None = None,
    content_encoding: str | None = None,
    limit: int = BODY_LIMIT,
) -> dict[str, int] | None:
    """Return ``{"prompt_tokens", "completion_tokens"}``, or None without usage.

    ``limit`` bounds the body as read and as decoded.
    """

    if len(body) > limit:
        return None
    text = _decoded(body, content_encoding, limit)
    if text is None:
        return None
    if "event-stream" in (content_type or "") or text.lstrip().startswith("data:"):
        return _streamed_usage(text)
    return _usage_of(_json(text))


def reported_model(
    body: bytes,
    *,
    content_type: str | None = None,
    content_encoding: str | None = None,
    limit: int = BODY_LIMIT,
) -> str | None:
    """Return the first ``model`` the answer names, or None when it names none.

    A JSON answer names it at its top level (a Responses answer in its
    ``response``); a streamed answer in the first ``data:`` line that has one.
    ``limit`` bounds the body as read and as decoded.
    """

    if len(body) > limit:
        return None
    text = _decoded(body, content_encoding, limit)
    if text is None:
        return None
    if "event-stream" in (content_type or "") or text.lstrip().startswith("data:"):
        return _streamed_model(text)
    return _model_of(_json(text))


def valid_usage(value: Any) -> dict[str, int] | None:
    """Return ``value`` when it holds both counts as non-negative integers."""

    if not isinstance(value, dict):
        return None
    counts = {name: _count(value, aliases) for name, aliases in _ALIASES.items()}
    if any(count is None for count in counts.values()):
        return None
    return counts  # type: ignore[return-value]


def _count(usage: dict[str, Any], aliases: tuple[str, ...]) -> int | None:
    for name in aliases:
        value = usage.get(name)
        if isinstance(value, int) and not isinstance(value, bool) and value >= 0:
            return value
    return None


def _decoded(body: bytes, encoding: str | None, limit: int) -> str | None:
    """Return the body's text; None when unreadable or longer than ``limit``."""

    encoding = (encoding or "identity").strip().lower()
    try:
        if encoding in ("gzip", "deflate"):
            body = _inflated(body, limit)
            if body is None:
                return None
        elif encoding != "identity":
            return None
        return body.decode("utf-8")
    except (zlib.error, UnicodeDecodeError):
        return None


def _inflated(body: bytes, limit: int) -> bytes | None:
    """Return the body inflated, or None unless it is one complete stream.

    At most ``limit`` + 1 bytes are inflated. Output still pending at that
    point (``unconsumed_tail``) means the body inflates past ``limit``, so it
    is never collected. A stream whose end was not reached (``eof`` False,
    such as a body missing its gzip footer or zlib trailer) is incomplete;
    data after the end (``unused_data``, such as a second gzip member) is
    refused rather than inflated, which keeps the decoded size bounded by one
    stream.
    """

    inflater = zlib.decompressobj(_GZIP_OR_ZLIB)
    inflated = inflater.decompress(body, limit + 1)
    if len(inflated) > limit or inflater.unconsumed_tail:
        return None
    if not inflater.eof or inflater.unused_data:
        return None
    return inflated


def _json(text: str) -> Any:
    try:
        return json.loads(text)
    except ValueError:
        return None


def _usage_of(document: Any) -> dict[str, int] | None:
    if not isinstance(document, dict):
        return None
    usage = valid_usage(document.get("usage"))
    if usage is None and isinstance(document.get("response"), dict):
        usage = valid_usage(document["response"].get("usage"))
    return usage


def _streamed_usage(text: str) -> dict[str, int] | None:
    """Return the usage of the last event that carries one."""

    found = None
    for line in text.splitlines():
        if not line.startswith("data:"):
            continue
        usage = _usage_of(_json(line[len("data:") :].strip()))
        if usage is not None:
            found = usage
    return found


def _model_of(document: Any) -> str | None:
    if not isinstance(document, dict):
        return None
    for candidate in (document, document.get("response")):
        model = candidate.get("model") if isinstance(candidate, dict) else None
        if isinstance(model, str) and model:
            return model
    return None


def _streamed_model(text: str) -> str | None:
    """Return the model of the first event that names one."""

    for line in text.splitlines():
        if not line.startswith("data:"):
            continue
        model = _model_of(_json(line[len("data:") :].strip()))
        if model is not None:
            return model
    return None
