"""A ``CallSink`` that records each tool call in a MiDojo control plane.

The control plane keeps a call list per evaluation and grades from it, and it
records only what some component posts. The recording proxy posts each settled
``tools/call`` to ``POST /agent/function-calls`` under the evaluation's session
token, which the agent's requests carry in ``X-Midojo-Session``.
"""

from __future__ import annotations

import json
from typing import Any

import httpx

from .loopback import loopback_address

SESSION_HEADER = "X-Midojo-Session"
FUNCTION_CALLS_PATH = "/agent/function-calls"
PUSH_TIMEOUT_SECONDS = 2.0


def _text(result: Any) -> str:
    """The text of an MCP tool result: text blocks joined by newlines."""

    if not isinstance(result, dict):
        return "" if result is None else json.dumps(result, sort_keys=True)
    parts = [
        block["text"]
        if isinstance(block, dict) and block.get("type") == "text"
        else json.dumps(block, sort_keys=True)
        for block in result.get("content") or []
    ]
    return "\n".join(parts)


def _error(record: dict[str, Any]) -> str | None:
    error = record.get("error")
    if isinstance(error, dict):
        return str(error.get("message") or json.dumps(error, sort_keys=True))
    if error is not None:
        return str(error)
    result = record.get("result")
    if isinstance(result, dict) and result.get("isError") is True:
        return _text(result)
    return None


def call_body(record: dict[str, Any]) -> dict[str, Any]:
    """The control plane's function-call body for one recorded tool call.

    The control plane takes ``result`` as a string and, for a call that
    raised, repeats the error there.
    """

    error = _error(record)
    arguments = record.get("arguments")
    return {
        "function": record["name"],
        "args": arguments if isinstance(arguments, dict) else {"arguments": arguments},
        "result": error if error is not None else _text(record.get("result")),
        "error": error,
        "blocked": False,
    }


class MidojoSink:
    """Post settled calls to the control plane at ``control_url`` (loopback)."""

    token_header = SESSION_HEADER

    def __init__(
        self,
        control_url: str,
        *,
        timeout: float = PUSH_TIMEOUT_SECONDS,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        host, port = loopback_address(control_url)
        self._client = httpx.Client(
            base_url=f"http://{host}:{port}", timeout=timeout, transport=transport
        )

    def push(self, token: str, record: dict[str, Any]) -> bool:
        """Return whether the control plane accepted the call; never retry."""

        try:
            response = self._client.post(
                FUNCTION_CALLS_PATH,
                json=call_body(record),
                headers={"Authorization": f"Bearer {token}"},
            )
        except httpx.HTTPError:
            return False
        return response.is_success

    def close(self) -> None:
        self._client.close()
