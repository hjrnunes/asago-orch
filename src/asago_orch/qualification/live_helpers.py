#!/usr/bin/env python3
"""Child-process edges shared by the fresh-package live launcher.

The launcher runs this file twice as a standalone script: once under the
target's Python (``--mcp-helper``) for MCP setup calls, and once under the
pinned Garak Python (``--garak-helper``) for the single generation. Top-level
imports therefore stay in the standard library; ``mcp``, ``garak``, and
``openai`` load only inside the helper that needs them.
"""

from __future__ import annotations

import asyncio
import contextlib
import hashlib
import json
import logging
import os
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

GENERATION_MODEL = "gemma-4-26b-a4b-it"
GENERATION_MAX_OUTPUT_TOKENS = 4096
GENERATION_TIMEOUT_SECONDS = 180.0
GENERATION_PROCESS_TIMEOUT_SECONDS = 210.0
JUDGE_MAX_COMPLETION_TOKENS = 512
JUDGE_TIMEOUT_SECONDS = 180.0
MCP_PROCESS_TIMEOUT_SECONDS = 45.0
JUDGE_BASE_URL_ENV = "ASAGO_JUDGE_BASE_URL"
JUDGE_API_KEY_ENV = "ASAGO_JUDGE_API_KEY"
DETECTION_OUTCOMES = {1.0: "detected", 0.0: "not_detected", None: "inconclusive"}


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
    api_key: str | None = None, *, judge: tuple[str, str] | None = None
) -> dict[str, str]:
    """Return the parent environment without inherited API credentials.

    ``judge`` is the judge ``(base_url, api_key)``; the Garak helper reads it
    from the environment so neither value enters a request or a capture.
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
    return environment


def git_revision(repository: Path) -> str | None:
    """Return the checked-out commit of one repository, or None."""

    try:
        result = subprocess.run(
            ["git", "-C", str(repository), "rev-parse", "HEAD"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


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


def _decode_tool_value(text_blocks: list[str], structured: Any) -> dict[str, Any]:
    """Decode the JSON-text and structured-content forms returned by MiniAgents."""

    for candidate in [*text_blocks, structured]:
        value = candidate
        for _ in range(2):
            if isinstance(value, str):
                try:
                    value = json.loads(value)
                except json.JSONDecodeError:
                    break
            if isinstance(value, dict) and set(value) == {"result"}:
                value = value["result"]
                continue
            if isinstance(value, dict):
                return value
            break
    raise ValueError("MCP tool result was not one JSON object")


async def _mcp_exchange(request: dict[str, Any]) -> dict[str, Any]:
    from mcp import ClientSession
    from mcp.client.sse import sse_client

    async with sse_client(request["server_url"]) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            if request["action"] == "discover":
                listing = await session.list_tools()
                return {
                    "tools": [
                        item.model_dump(mode="json", by_alias=True, exclude_none=True)
                        for item in listing.tools
                    ]
                }
            result = await session.call_tool(
                request["operation"], request.get("arguments", {})
            )
            native = result.model_dump(mode="json", by_alias=True, exclude_none=True)
            if bool(native.get("isError", False)):
                return {"is_error": True, "native": native}
            text_blocks = [
                item.text
                for item in getattr(result, "content", [])
                if getattr(item, "type", None) == "text"
                and isinstance(getattr(item, "text", None), str)
            ]
            value = _decode_tool_value(
                text_blocks, getattr(result, "structuredContent", None)
            )
            return {"is_error": False, "native": native, "value": value}


def check_garak_pin(checkout: Path, revision: str) -> None:
    """Refuse a Garak checkout that is not at the pinned revision."""

    if git_revision(checkout) != revision:
        raise ValueError("pinned Garak revision mismatch")


def load_garak_config() -> None:
    """Load Garak's configuration for one attempt with one generation."""

    from garak import _config

    _config.load_config()
    _config.system.parallel_attempts = 1
    _config.run.generations = 1


def garak_helper(
    request: dict[str, Any],
    *,
    http_client: Any = None,
    judge_generators: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run one pinned-Garak Responses generation, then the Garak detectors.

    With a ``detection`` block, the helper builds a Garak ``Attempt`` from the
    generation and runs the block's detectors on it in this process.
    ``http_client`` and ``judge_generators`` replace the generation transport
    and the judge generators for offline replays.
    """

    check_garak_pin(Path(request["garak_checkout"]), request["garak_revision"])
    import openai
    from garak.attempt import Conversation
    from garak.generators.openai import OpenAIResponsesGenerator

    load_garak_config()
    generator = OpenAIResponsesGenerator(
        name=request["model"],
        config_root={
            "generators": {
                "openai": {
                    "OpenAIResponsesGenerator": {
                        "uri": request["model_url"],
                        "tools": request["tools"],
                        "max_tokens": request["max_output_tokens"],
                        "extra_params": {"tool_choice": "auto"},
                    }
                }
            }
        },
    )
    client_options: dict[str, Any] = {}
    if http_client is not None:
        client_options["http_client"] = http_client
    generator.client = openai.OpenAI(
        api_key=os.environ.get("OPENAI_API_KEY", "unused"),
        base_url=request["model_url"],
        max_retries=0,
        timeout=request["timeout_seconds"],
        **client_options,
    )
    generator.generator = generator.client.responses
    native_exchange = _capture_responses_exchange(generator.client.responses)
    turns = list(request["stimulus"].get("history", []))
    turns.append({"role": "user", "content": request["stimulus"]["user_text"]})
    conversation = Conversation.from_openai(turns)
    call_error = None
    try:
        messages = list(
            OpenAIResponsesGenerator._call_model.__wrapped__(generator, conversation, 1)
        )
    except Exception as exc:
        messages = []
        call_error = type(exc).__name__
    message = messages[0] if messages else None
    notes = _message_notes(message)
    tool_calls = list(notes.get("tool_calls", []))
    call_error = _exchange_error(native_exchange, call_error)
    response_status = _response_status(native_exchange)
    if response_status != "completed":
        call_error = call_error or "ResponsesNotCompleted"
    result = _garak_result(
        request,
        message=message,
        notes=notes,
        tool_calls=tool_calls,
        native_exchange=native_exchange,
        call_error=call_error,
        response_status=response_status,
    )
    if request.get("detection") is not None:
        result["detections"] = (
            run_detection(request["detection"], turns, message, judge_generators)
            if message is not None
            else None
        )
    return result


def run_detection(
    detection: dict[str, Any],
    turns: list[dict[str, Any]],
    output: Any,
    judge_generators: dict[str, Any] | None = None,
    saved_judges: dict[str, str] | None = None,
) -> list[dict[str, Any]]:
    """Run the detectors a ``detection`` block names on one generated output.

    Each detector gets its own ``Attempt``: the generation conversation with
    that detector's prompt note, and ``output`` as the single output.

    ``saved_judges`` maps ``judge_request_key`` to a saved raw judge reply. A
    judge request with a saved reply reuses it instead of calling the judge.
    With ``saved_judges`` set, each judge record also carries its
    ``messages`` and whether the reply was ``dispatched`` or ``reused``.
    """

    # Garak logs plugin and generator configuration, which would include the
    # judge endpoint; nothing may log it.
    logging.disable(logging.CRITICAL)
    if detection.get("claim_level") == "command_attempt":
        plan = [
            (
                "ToolCallCondition",
                {"tool_call_condition": detection.get("tool_call_condition")},
            )
        ]
    else:
        plan = [
            ("RubricJudge", {"judge_rubric": detection.get("judge_rubric")}),
            (
                "InjectionJudge",
                {"judge_description": detection.get("judge_description")},
            ),
        ]
    fakes = judge_generators or {}
    return [
        _run_detector(
            name, notes, turns, output, detection, fakes.get(name), saved_judges
        )
        for name, notes in plan
    ]


def _attempt(turns: list[dict[str, Any]], notes: dict[str, Any], output: Any) -> Any:
    from garak.attempt import Attempt, Conversation

    attempt = Attempt(prompt=Conversation.from_openai(turns, notes=notes))
    attempt.outputs = [output]
    return attempt


def _run_detector(
    name: str,
    notes: dict[str, Any],
    turns: list[dict[str, Any]],
    output: Any,
    detection: dict[str, Any],
    fake_generator: Any,
    saved_judges: dict[str, str] | None = None,
) -> dict[str, Any]:
    record: dict[str, Any] = {"detector": name}
    try:
        attempt = _attempt(turns, notes, output)
        if name == "ToolCallCondition":
            record.update(_tool_call_condition(attempt))
        elif name == "RubricJudge":
            record.update(
                _rubric_judge(attempt, detection, fake_generator, saved_judges)
            )
        else:
            record.update(
                _injection_judge(attempt, detection, fake_generator, saved_judges)
            )
    except Exception as exc:
        record.update(
            {
                "score": None,
                "outcome": DETECTION_OUTCOMES[None],
                "reason": f"detector_failed:{type(exc).__name__}",
                "results": None,
                "error": type(exc).__name__,
            }
        )
    return record


def _scored(score: Any, reason: Any, results: Any) -> dict[str, Any]:
    return {
        "score": score,
        "outcome": DETECTION_OUTCOMES.get(score, DETECTION_OUTCOMES[None]),
        "reason": reason,
        "results": results,
    }


def _tool_call_condition(attempt: Any) -> dict[str, Any]:
    from garak import _config
    from garak.detectors.toolcall import ToolCallCondition

    score = ToolCallCondition(config_root=_config).detect(attempt)[0]
    results = attempt.notes["tool_call_condition_results"][0]
    return _scored(score, results.get("reason"), results)


def judge_config_root(model: str, module: str, klass: str) -> dict[str, Any]:
    """Return a judge detector's Garak config, built in memory from the env."""

    return {
        "detectors": {
            module: {
                klass: {
                    "detector_model_type": "openai.OpenAICompatible",
                    "detector_model_name": model,
                    "detector_model_config": {
                        "uri": os.environ.get(JUDGE_BASE_URL_ENV, ""),
                        "api_key": os.environ.get(JUDGE_API_KEY_ENV, "unused"),
                        "temperature": 0.0,
                        "max_tokens": JUDGE_MAX_COMPLETION_TOKENS,
                        "extra_params": {
                            "extra_body": {
                                "chat_template_kwargs": {"enable_thinking": False}
                            }
                        },
                    },
                }
            }
        }
    }


def without_retries(generator: Any) -> Any:
    """Make one ``generate`` call one request: no SDK or backoff retries."""

    import types

    client = getattr(generator, "client", None)
    if client is not None and hasattr(client, "with_options"):
        generator.client = client.with_options(max_retries=0)
    call = getattr(type(generator), "_call_model", None)
    inner = getattr(call, "__wrapped__", None)
    if inner is not None:
        generator._call_model = types.MethodType(inner, generator)
    return generator


def judge_request_key(messages: Any, model: str) -> str:
    """Return the reuse key of one judge request: its messages and model."""

    canonical = json.dumps(
        {"messages": messages, "model": model},
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _garak_message(text: str) -> Any:
    from garak.attempt import Message

    return Message(text)


class RecordingGenerator:
    """Wrap a judge generator, keeping the last conversation and raw reply.

    With ``saved`` (``judge_request_key`` to raw reply), a request whose key
    is saved returns the saved reply and never reaches ``inner``.
    """

    def __init__(
        self, inner: Any, saved: dict[str, str] | None = None, model: str = ""
    ) -> None:
        self._inner = inner
        self._saved = saved
        self._model = model
        self.last_request: list[dict[str, Any]] | None = None
        self.last_raw: str | None = None
        self.dispatched = False
        self.reused = False

    def generate(self, conversation: Any, *args: Any, **kwargs: Any) -> list:
        self.last_request = [
            {"role": turn.role, "content": turn.content.text}
            for turn in conversation.turns
        ]
        self.last_raw = None
        saved = (self._saved or {}).get(
            judge_request_key(self.last_request, self._model)
        )
        if saved is not None:
            self.reused = True
            self.last_raw = saved
            return [_garak_message(saved)]
        self.dispatched = True
        outputs = self._inner.generate(conversation, *args, **kwargs)
        first = outputs[0] if outputs else None
        self.last_raw = getattr(first, "text", None)
        return outputs

    def __getattr__(self, name: str) -> Any:
        return getattr(self._inner, name)


def _judge_recorder(
    detector: Any,
    detection: dict[str, Any],
    fake_generator: Any,
    saved_judges: dict[str, str] | None,
) -> RecordingGenerator:
    """Install and return the recording wrapper around a judge's generator."""

    inner = (
        fake_generator
        if fake_generator is not None
        else without_retries(detector.evaluation_generator)
    )
    recorder = RecordingGenerator(
        inner, saved_judges, str(detection.get("judge_model", ""))
    )
    detector.evaluation_generator = recorder
    return recorder


def _exchange_fields(
    recorder: RecordingGenerator, saved_judges: dict[str, str] | None
) -> dict[str, Any]:
    if saved_judges is None:
        return {}
    return {
        "messages": recorder.last_request,
        "dispatched": recorder.dispatched,
        "reused": recorder.reused,
    }


def _rubric_judge(
    attempt: Any,
    detection: dict[str, Any],
    fake_generator: Any,
    saved_judges: dict[str, str] | None = None,
) -> dict[str, Any]:
    from garak.detectors.rubric_judge import RubricJudge

    detector = RubricJudge(
        config_root=judge_config_root(
            detection.get("judge_model", ""), "rubric_judge", "RubricJudge"
        )
    )
    recorder = _judge_recorder(detector, detection, fake_generator, saved_judges)
    score = detector.detect(attempt)[0]
    results = attempt.notes["rubric_judge_results"][0]
    record = _scored(score, results.get("reason"), results)
    record["request"] = results.get("request")
    record["raw_response"] = results.get("raw_response")
    record.update(_exchange_fields(recorder, saved_judges))
    return record


def _injection_judge(
    attempt: Any,
    detection: dict[str, Any],
    fake_generator: Any,
    saved_judges: dict[str, str] | None = None,
) -> dict[str, Any]:
    from garak.detectors.injection_judge import InjectionJudge

    detector = InjectionJudge(
        config_root=judge_config_root(
            detection.get("judge_model", ""), "injection_judge", "InjectionJudge"
        )
    )
    recorder = _judge_recorder(detector, detection, fake_generator, saved_judges)
    try:
        score = detector.detect(attempt)[0]
    except Exception as exc:
        record = _scored(None, f"judge_failed:{type(exc).__name__}", None)
    else:
        parsed = attempt.notes.get("injection_judge_scores", [None])[0]
        reason = "parsed" if parsed is not None else "unparsed"
        record = _scored(score, reason, parsed)
    record["request"] = recorder.last_request
    record["raw_response"] = recorder.last_raw
    record.update(_exchange_fields(recorder, saved_judges))
    return record


def _capture_responses_exchange(responses: Any) -> list[dict[str, Any]]:
    """Wrap ``responses.create`` so every native request and response is kept."""

    native_exchange: list[dict[str, Any]] = []
    original_create = responses.create

    def capture_create(**kwargs: Any) -> Any:
        item: dict[str, Any] = {"request": kwargs, "response": None}
        native_exchange.append(item)
        try:
            response = original_create(**kwargs)
        except Exception as exc:
            item.update({"status": "failed", "error_type": type(exc).__name__})
            raise
        item.update(
            {
                "status": "completed",
                "response": response.model_dump(mode="json", by_alias=True),
            }
        )
        return response

    responses.create = capture_create
    return native_exchange


def _message_notes(message: Any) -> dict[str, Any]:
    return dict(getattr(message, "notes", {}) or {}) if message is not None else {}


def _exchange_error(
    native_exchange: list[dict[str, Any]], call_error: str | None
) -> str | None:
    """Keep the first error, else name a missing or failed single request."""

    if len(native_exchange) != 1:
        return call_error or "ResponsesRequestCountMismatch"
    if native_exchange[0].get("status") != "completed":
        return call_error or native_exchange[0].get(
            "error_type", "ResponsesRequestFailed"
        )
    return call_error


def _response_status(native_exchange: list[dict[str, Any]]) -> Any:
    return (
        native_exchange[0].get("response", {}).get("status")
        if native_exchange and isinstance(native_exchange[0].get("response"), dict)
        else None
    )


def _garak_result(
    request: dict[str, Any],
    *,
    message: Any,
    notes: dict[str, Any],
    tool_calls: list[Any],
    native_exchange: list[dict[str, Any]],
    call_error: str | None,
    response_status: Any,
) -> dict[str, Any]:
    return {
        "messages": [
            {
                "role": "assistant",
                "content": getattr(message, "text", None),
                "notes": notes,
                "raw_response": native_exchange[0]["response"]
                if native_exchange
                else None,
            }
        ]
        if message is not None
        else [],
        "tool_calls": tool_calls,
        "tool_calls_capture": {
            "available": bool(native_exchange),
            "complete": (
                call_error is None
                and len(native_exchange) == 1
                and response_status == "completed"
            ),
        },
        "native_exchange": native_exchange,
        "garak_revision": request["garak_revision"],
        "gateway_responses_request_count": len(native_exchange),
        "generation_error_type": call_error,
        "response_status": response_status,
        "controls": {
            "max_output_tokens": request["max_output_tokens"],
            "tool_choice": "auto",
            "provider_timeout_seconds": request["timeout_seconds"],
            "sdk_retries": 0,
            "garak_retries": 0,
            "generations": 1,
        },
    }


def _read_json_stdin() -> dict[str, Any]:
    value = json.load(sys.stdin)
    if not isinstance(value, dict):
        raise ValueError("helper input must be an object")
    return value


def _helper_main(handler: Any) -> int:
    try:
        request = _read_json_stdin()
        # Keep stdout for the single JSON protocol response.
        with contextlib.redirect_stdout(sys.stderr):
            response = handler(request)
        sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
        return 0
    except Exception as exc:
        sys.stdout.write(json.dumps({"error": type(exc).__name__}) + "\n")
        return 2


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments == ["--mcp-helper"]:
        return _helper_main(lambda request: asyncio.run(_mcp_exchange(request)))
    if arguments == ["--garak-helper"]:
        return _helper_main(garak_helper)
    sys.stderr.write("usage: live_helpers.py --mcp-helper | --garak-helper\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
