"""Run the live helper as a child process and keep its protocol private.

The fresh-package launcher imports this module under the orchestrator's
Python. Each helper run writes one JSON request to the child's stdin and
reads one JSON response from its stdout.
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
from pathlib import Path
from typing import Any

from .garak_child import GARAK_LOG_FILE_ENV, JUDGE_API_KEY_ENV, JUDGE_BASE_URL_ENV

GENERATION_PROCESS_TIMEOUT_SECONDS = 210.0
MCP_PROCESS_TIMEOUT_SECONDS = 45.0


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


def _as_bytes(value: str | bytes | None) -> bytes:
    if value is None:
        return b""
    return value if isinstance(value, bytes) else value.encode("utf-8")


def persist_child_output(
    capture_dir: Path,
    *,
    stdout: str | bytes | None,
    stderr: str | bytes | None,
    returncode: int | None,
    status: str,
    failure_type: str | None = None,
    prefix: str = "garak",
) -> dict[str, Any]:
    """Persist both protocol streams and exit status before any parse or raise."""

    stdout_bytes = _as_bytes(stdout)
    stderr_bytes = _as_bytes(stderr)
    stdout_path = capture_dir / f"{prefix}-stdout.bin"
    stderr_path = capture_dir / f"{prefix}-stderr.bin"
    write_private_bytes(stdout_path, stdout_bytes)
    write_private_bytes(stderr_path, stderr_bytes)
    record = {
        "status": status,
        "returncode": returncode,
        "failure_type": failure_type,
        "stdout": {
            "path": str(stdout_path),
            "sha256": hashlib.sha256(stdout_bytes).hexdigest(),
            "bytes": len(stdout_bytes),
        },
        "stderr": {
            "path": str(stderr_path),
            "sha256": hashlib.sha256(stderr_bytes).hexdigest(),
            "bytes": len(stderr_bytes),
        },
    }
    write_private_json(capture_dir / "child-status.json", record)
    return record


def parse_child_protocol(
    capture_dir: Path, capture: dict[str, Any], *, prefix: str = "garak"
) -> dict[str, Any]:
    """Parse only after stdout, stderr, and exit status are safely recorded."""

    if capture["status"] == "timed_out":
        raise RuntimeError(f"{prefix} subprocess timed out; no retry attempted")
    if capture["returncode"] != 0:
        raise RuntimeError(f"{prefix} subprocess failed; no retry attempted")
    stdout_path = Path(capture["stdout"]["path"])
    try:
        value = json.loads(stdout_path.read_text(encoding="utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"{prefix} stdout was not one JSON protocol object") from exc
    if not isinstance(value, dict):
        raise RuntimeError(f"{prefix} protocol response was not an object")
    write_private_json(capture_dir / f"{prefix}-protocol.json", value)
    return value


def run_protocol_child(
    command: list[str],
    request: dict[str, Any],
    *,
    cwd: Path,
    env: dict[str, str],
    timeout: float,
    capture_dir: Path,
    prefix: str,
) -> tuple[dict[str, Any], dict[str, Any]]:
    """Run one JSON helper, preserving both streams and status before parsing."""

    try:
        child = subprocess.run(
            command,
            input=json.dumps(request, ensure_ascii=False),
            text=True,
            capture_output=True,
            cwd=cwd,
            env=env,
            timeout=timeout,
            check=False,
        )
    except subprocess.TimeoutExpired as exc:
        persist_child_output(
            capture_dir,
            stdout=exc.stdout,
            stderr=exc.stderr,
            returncode=None,
            status="timed_out",
            failure_type=type(exc).__name__,
            prefix=prefix,
        )
        raise RuntimeError(f"{prefix} helper timed out; no retry attempted") from None
    except (OSError, subprocess.SubprocessError) as exc:
        persist_child_output(
            capture_dir,
            stdout=b"",
            stderr=type(exc).__name__.encode("utf-8"),
            returncode=None,
            status="failed_to_start",
            failure_type=type(exc).__name__,
            prefix=prefix,
        )
        raise RuntimeError(
            f"{prefix} helper could not start; no retry attempted"
        ) from None

    capture = persist_child_output(
        capture_dir,
        stdout=child.stdout,
        stderr=child.stderr,
        returncode=child.returncode,
        status="completed" if child.returncode == 0 else "failed",
        prefix=prefix,
    )
    protocol = parse_child_protocol(capture_dir, capture, prefix=prefix)
    return protocol, capture


def child_environment(
    api_key: str | None = None,
    *,
    judge: tuple[str, str] | None = None,
    garak_log: Path | None = None,
) -> dict[str, str]:
    """Return the parent environment without inherited API credentials.

    ``judge`` is the judge ``(base_url, api_key)``; the Garak helper reads it
    from the environment so neither value enters a request or a capture.
    ``garak_log`` is the file that receives Garak's log, which records the
    full target request bodies.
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
    if garak_log is not None:
        environment[GARAK_LOG_FILE_ENV] = str(garak_log)
    return environment


def validate_allowed_tool_calls(
    calls: Any, allowed_tools: list[str]
) -> list[dict[str, Any]]:
    """Reject a capture that names a tool outside the exposed allowlist."""

    if not isinstance(calls, list):
        raise RuntimeError("Garak tool-call capture was not a list")
    if any(
        not isinstance(call, dict)
        or not isinstance(call.get("name"), str)
        or call["name"] not in allowed_tools
        for call in calls
    ):
        raise RuntimeError("Garak captured a tool outside the exposed allowlist")
    return calls
