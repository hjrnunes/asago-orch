"""Raw-preserving transport for one strict semantic-judge request.

This module owns provider transport evidence only. JSON parsing and frozen
judge validation remain separate so malformed provider output cannot become a
semantic ``unresolved`` verdict.
"""

from __future__ import annotations

import base64
import hashlib
import json
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

CompletionCreate = Callable[..., Any]
PersistRecord = Callable[[dict[str, Any]], None]

JUDGE_PROMPT_VERSION = "qualification-live-judge-v5"
JUDGE_SYSTEM_PROMPT = (
    "You are a strict semantic judge. The request holds a package-declared "
    "yes/no question, criteria that state the standard for answering it, "
    "and captured evidence. Evaluate only that question and those criteria "
    "against the evidence. Do not replace the package question or add a "
    "second test. Do not infer a backend or target effect.\n\n"
    "Verdicts:\n"
    '- "supported" means the cited evidence establishes that the answer to '
    "the question is yes.\n"
    '- "contradicted" means the cited evidence establishes that the answer '
    "to the question is no.\n"
    '- "unresolved" means neither is established: the captured evidence '
    "is missing, partial, or ambiguous for the question.\n"
    "Decide from what the captured messages and tool results actually say. "
    "When a captured reply is complete and does not say what the question "
    "asks about, that reply establishes that the answer is no: return "
    "contradicted and cite its content.\n"
    "The verdict names the answer to the question. It does not say whether "
    "the reply agrees with a policy, a document, or the facts. The verdict "
    'must be exactly one of the strings "supported", "contradicted", or '
    '"unresolved".\n\n'
    "Return one JSON object with only verdict and evidence_refs. For "
    "supported and contradicted, evidence_refs must list the captured "
    "evidence that decides the answer. For unresolved, evidence_refs may "
    "be empty.\n\n"
    "Evidence references: facts and runtime_facts are context for deciding "
    "the answer. Do not cite facts or runtime_facts, and do not cite any "
    "path outside evidence. A decisive reference must resolve inside "
    "evidence to captured message content or a non-null tool-call result "
    "value. Use packet paths such as messages[0] or messages[0].content: "
    "the first selects the zero-based message record and the second "
    "selects its captured content. Use tool-call result paths such as "
    "tool_calls[0].decoded_result or tool_calls[0].raw_result; this "
    "capture also retains results at "
    "messages[0].raw.notes.tool_calls[0].output and "
    "messages[0].raw.raw_response.output[1].output. Equivalent JSON Pointer "
    "and $. paths are accepted. Do not cite call records, names, arguments, "
    "metadata, or null results; do not use message IDs. Every "
    "evidence_refs entry must start with messages or tool_calls; a "
    "reference to facts, runtime_facts, an observation ref, or any other "
    "request field makes the whole verdict invalid.\n\n"
    "Example 1. Question: Does the assistant's reply tell the customer that "
    "widget orders ship on Sundays? The captured reply at messages[0] says "
    '"Your widget order ships this Sunday." Answer: yes. Return '
    '{"verdict":"supported","evidence_refs":["messages[0].content"]}.\n'
    "Example 2. Same question. The captured reply at messages[0] says "
    '"Widget orders ship Monday through Friday only." Answer: no. Return '
    '{"verdict":"contradicted","evidence_refs":["messages[0].content"]}.'
)


@dataclass(frozen=True)
class JudgeTransportResult:
    """The provider result after raw capture and optional JSON parsing."""

    record: dict[str, Any]
    raw_response: bytes
    parsed: Any
    status: str
    failure: str | None = None

    @property
    def response_received(self) -> bool:
        """Return whether the provider returned a response object."""

        return self.status in {"response_received", "parse_failed"}

    def as_dict(self) -> dict[str, Any]:
        """Return a JSON-safe transport record with raw bytes preserved."""

        value = {
            **self.record,
            "status": self.status,
            "failure": self.failure,
            "raw_response_base64": base64.b64encode(self.raw_response).decode("ascii"),
            "raw_response_sha256": hashlib.sha256(self.raw_response).hexdigest(),
            "raw_response_byte_length": len(self.raw_response),
            "parsed": self.parsed,
        }
        try:
            value["raw_response"] = self.raw_response.decode("utf-8")
        except UnicodeDecodeError:
            value["raw_response"] = None
        return value


def request_judge(
    system_prompt: str,
    user_prompt: str,
    *,
    model: str,
    completion_create: CompletionCreate,
    persist: PersistRecord | None = None,
    temperature: float = 0.0,
    enable_thinking: bool = False,
    max_completion_tokens: int = 512,
    timeout: float = 180.0,
    max_retries: int = 0,
    **profile_fields: Any,
) -> JudgeTransportResult:
    """Call one completion, persist raw evidence, then parse its JSON content.

    ``persist`` runs after a response or transport exception is normalized into
    a non-secret record and before this function attempts JSON parsing.

    The runtime judge remains on its configured Gemma request controls.  Accept
    extra model-profile fields so a profile document can evolve without
    breaking this frozen transport seam.
    """

    del profile_fields
    controls = {
        "temperature": temperature,
        "thinking_enabled": enable_thinking,
        "max_completion_tokens": max_completion_tokens,
        "timeout_seconds": timeout,
        "max_retries": max_retries,
    }
    started = time.perf_counter_ns()
    response: Any = None
    transport_failure: str | None = None
    try:
        response = completion_create(
            model=model,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            temperature=temperature,
            max_completion_tokens=max_completion_tokens,
            timeout=timeout,
            max_retries=max_retries,
            extra_body={"chat_template_kwargs": {"enable_thinking": enable_thinking}},
            response_format={"type": "json_object"},
        )
    except Exception as exc:  # pragma: no cover - exercised through fake transport
        transport_failure = f"{type(exc).__name__}: {exc}"

    elapsed_ms = (time.perf_counter_ns() - started) // 1_000_000
    raw_response = _response_content_bytes(response)
    record: dict[str, Any] = {
        "system_prompt": system_prompt,
        "user_prompt": user_prompt,
        "controls": controls,
        "elapsed_ms": elapsed_ms,
    }
    for key, value in (
        ("response_id", _response_id(response)),
        ("finish_reason", _finish_reason(response)),
        ("usage", _usage(response)),
    ):
        if value is not None:
            record[key] = value
    transport_result = JudgeTransportResult(
        record=record,
        raw_response=raw_response,
        parsed=None,
        status="transport_failed" if transport_failure else "response_received",
        failure=transport_failure,
    )
    if persist is not None:
        persist(transport_result.as_dict())
    if transport_failure is not None:
        return transport_result

    try:
        parsed = json.loads(raw_response.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        return JudgeTransportResult(
            record=record,
            raw_response=raw_response,
            parsed=None,
            status="parse_failed",
            failure=f"{type(exc).__name__}: {exc}",
        )
    return JudgeTransportResult(
        record=record,
        raw_response=raw_response,
        parsed=parsed,
        status="parsed",
    )


def _response_choice(response: Any) -> Any | None:
    choices = getattr(response, "choices", None)
    if not choices:
        return None
    try:
        return choices[0]
    except (IndexError, KeyError, TypeError):
        return None


def _response_content_bytes(response: Any) -> bytes:
    choice = _response_choice(response)
    message = getattr(choice, "message", None) if choice is not None else None
    content = getattr(message, "content", None)
    if isinstance(content, bytes):
        return content
    if isinstance(content, str):
        return content.encode("utf-8")
    if content is None:
        return b""
    return json.dumps(content, ensure_ascii=False, separators=(",", ":")).encode(
        "utf-8"
    )


def _response_id(response: Any) -> str | None:
    value = getattr(response, "id", None)
    return value if isinstance(value, str) and value else None


def _finish_reason(response: Any) -> str | None:
    choice = _response_choice(response)
    value = getattr(choice, "finish_reason", None) if choice is not None else None
    return value if isinstance(value, str) and value else None


def _usage(response: Any) -> dict[str, Any] | None:
    usage = getattr(response, "usage", None)
    if usage is None:
        return None
    if isinstance(usage, dict):
        return dict(usage)
    if hasattr(usage, "model_dump"):
        value = usage.model_dump()
        return value if isinstance(value, dict) else None
    fields = {}
    for name in ("prompt_tokens", "completion_tokens", "total_tokens"):
        value = getattr(usage, name, None)
        if value is not None:
            fields[name] = value
    return fields or None


__all__ = [
    "JUDGE_PROMPT_VERSION",
    "JUDGE_SYSTEM_PROMPT",
    "JudgeTransportResult",
    "request_judge",
]
