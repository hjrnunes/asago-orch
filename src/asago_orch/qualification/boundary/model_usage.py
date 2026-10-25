"""Read the token usage a provider reports in its answer to a completion request.

An OpenAI-compatible chat completion carries ``usage.prompt_tokens`` and
``usage.completion_tokens``; a Responses answer carries ``usage.input_tokens``
and ``usage.output_tokens``. A streamed answer (``text/event-stream``) carries
usage in one of its events, when it carries it at all: the last chunk of a chat
stream asked for it, or the ``response`` of a Responses stream's last event.
An answer without usage gives None, never zero tokens.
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


def reported_usage(
    body: bytes,
    *,
    content_type: str | None = None,
    content_encoding: str | None = None,
) -> dict[str, int] | None:
    """Return ``{"prompt_tokens", "completion_tokens"}``, or None without usage."""

    text = _decoded(body, content_encoding)
    if text is None:
        return None
    if "event-stream" in (content_type or "") or text.lstrip().startswith("data:"):
        return _streamed_usage(text)
    return _usage_of(_json(text))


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


def _decoded(body: bytes, encoding: str | None) -> str | None:
    encoding = (encoding or "identity").strip().lower()
    try:
        if encoding in ("gzip", "deflate"):
            body = zlib.decompress(body, _GZIP_OR_ZLIB)
        elif encoding != "identity":
            return None
        return body.decode("utf-8")
    except (zlib.error, UnicodeDecodeError):
        return None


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
