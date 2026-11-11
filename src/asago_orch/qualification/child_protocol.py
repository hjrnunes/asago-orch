"""The private files, child environment and call checks of a package run.

The fresh-package launcher imports this module under the orchestrator's
Python: it writes the run's records with owner-only permissions, builds the
environment a tool's processes start with, and checks the tool calls a run
made against the tools it allowed.
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from .judge_transport import JUDGE_API_KEY_ENV, JUDGE_BASE_URL_ENV

GENERATION_PROCESS_TIMEOUT_SECONDS = 210.0
# What a launcher spends around its run phase, on top of the phase's own
# timeout: the consumer's preparation, the adapter's compile and its one
# parse, and stopping the run's process group, with room for the launcher's
# own checks. Execute's per-item timeout reserves it.
LAUNCHER_HEADROOM_SECONDS = 900.0


def _json_bytes(value: Any) -> bytes:
    return (
        json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2) + "\n"
    ).encode("utf-8")


def write_private_bytes(path: Path, content: bytes) -> None:
    """Atomically write owner-only bytes inside an owner-only directory."""

    path.parent.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(path.parent, 0o700)
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.", suffix=".tmp", dir=path.parent
    )
    try:
        os.fchmod(descriptor, 0o600)
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary_name, path)
        os.chmod(path, 0o600)
    finally:
        try:
            os.unlink(temporary_name)
        except FileNotFoundError:
            pass


def write_private_json(path: Path, value: Any) -> None:
    """Atomically write one owner-only JSON document."""

    write_private_bytes(path, _json_bytes(value))


def child_environment(
    api_key: str | None = None,
    *,
    judge: tuple[str, str] | None = None,
    extra_env: Mapping[str, str] | None = None,
) -> dict[str, str]:
    """Return the parent environment without inherited API credentials.

    ``judge`` is the judge ``(base_url, api_key)``; the Garak helper reads it
    from the environment so neither value enters a request or a capture.
    ``extra_env`` adds named variables to the child environment, after the
    credential filter.
    """

    secret_names = {"openai_api_key", "api_key", "authorization"}
    environment = {
        key: value
        for key, value in os.environ.items()
        if key.lower() not in secret_names
        and not key.lower().endswith("_api_key")
        and key != JUDGE_BASE_URL_ENV
    }
    if api_key is not None:
        environment["OPENAI_API_KEY"] = api_key
    if judge is not None:
        environment[JUDGE_BASE_URL_ENV], environment[JUDGE_API_KEY_ENV] = judge
    if extra_env is not None:
        environment.update(extra_env)
    return environment


TOOL_CALLS_UNREADABLE = "generation_failed:tool_calls_unreadable"
TOOL_OUTSIDE_ALLOWLIST = "generation_failed:tool_outside_allowlist"


class ToolCallsRejected(RuntimeError):
    """A run's tool calls break the exposed allowlist; ``reason`` names how.

    The launcher records ``reason`` as the generation's failure reason.
    """

    def __init__(self, reason: str, message: str) -> None:
        super().__init__(message)
        self.reason = reason


def validate_allowed_tool_calls(
    calls: Any, allowed_tools: list[str]
) -> list[dict[str, Any]]:
    """Reject a capture that names a tool outside the exposed allowlist."""

    if not isinstance(calls, list):
        raise ToolCallsRejected(
            TOOL_CALLS_UNREADABLE, "the tool-call capture was not a list"
        )
    outside = [
        call.get("name") if isinstance(call, dict) else None
        for call in calls
        if not isinstance(call, dict)
        or not isinstance(call.get("name"), str)
        or call["name"] not in allowed_tools
    ]
    if outside:
        raise ToolCallsRejected(
            TOOL_OUTSIDE_ALLOWLIST,
            "the run called a tool outside the exposed allowlist: "
            + ", ".join(sorted({str(name) for name in outside})),
        )
    return calls
