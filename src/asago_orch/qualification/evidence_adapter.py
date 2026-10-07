"""Lossless adapter from one Garak generation to the detector evidence packet."""

from __future__ import annotations

import json
from typing import Any


def adapt_generation_evidence(
    raw: dict[str, Any],
    *,
    bindings: dict[str, Any] | None = None,
    binding_provenance: dict[str, Any] | None = None,
    setup_outputs: dict[str, Any] | None = None,
    snapshots: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Normalize transport fields without dropping raw items or malformed siblings."""

    if not isinstance(raw, dict):
        raise TypeError("generation response must be an object")
    messages = _adapt_messages(raw)
    has_tool_calls, calls_raw, tool_calls, parse_errors = _adapt_tool_calls(raw)
    messages_captured = "messages" in raw or "assistant_messages" in raw
    history = raw.get("history", [])
    packet: dict[str, Any] = {
        "user_text": raw.get("user_text"),
        "history": list(history) if isinstance(history, list) else [],
        "messages": messages,
        "tool_calls": tool_calls,
        "bindings": dict(bindings or {}),
        "binding_provenance": dict(binding_provenance or {}),
        "setup_outputs": dict(setup_outputs or {}),
        "snapshots": dict(snapshots or {}),
        "transport": raw.get("transport", {}),
        "parse_errors": parse_errors,
        **_capture_states(
            raw,
            calls_raw,
            messages=messages_captured,
            tool_calls=has_tool_calls,
            snapshots=snapshots is not None,
        ),
        "source": raw,
    }
    packet["correlation"] = _correlations(tool_calls)
    # A sequential stimulus's calls span turns; each call's turn sits beside it.
    if isinstance(raw.get("turn_index_by_call"), list):
        packet["turn_index_by_call"] = list(raw["turn_index_by_call"])
    return packet


def _capture_states(
    raw: dict[str, Any],
    calls_raw: Any,
    *,
    messages: bool,
    tool_calls: bool,
    snapshots: bool,
) -> dict[str, dict[str, str]]:
    """Return the packet's availability and completeness sections."""

    return {
        "availability": {
            "messages": "captured" if messages else "not_captured",
            "tool_calls": "captured" if tool_calls else "not_captured",
            "snapshots": "captured" if snapshots else "not_captured",
        },
        "completeness": {
            "messages": "complete" if messages else "unknown",
            "tool_calls": _tool_call_completeness(raw, calls_raw, tool_calls),
            "snapshots": "complete" if snapshots else "unknown",
        },
    }


def _adapt_messages(raw: dict[str, Any]) -> list[dict[str, Any]]:
    messages_raw = raw.get("messages", raw.get("assistant_messages", []))
    if not isinstance(messages_raw, list):
        messages_raw = []
    return [_adapt_message(item) for item in messages_raw]


def _adapt_message(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        return {
            "id": None,
            "role": None,
            "content": item,
            "raw": item,
            "source_item": item,
        }
    return {
        "id": item.get("id", item.get("native_id")),
        "role": item.get("role"),
        "content": item.get("content"),
        "raw": item,
        "source_item": item,
    }


def _adapt_tool_calls(
    raw: dict[str, Any],
) -> tuple[bool, Any, list[dict[str, Any]], dict[str, dict[str, str]]]:
    """Return whether calls were captured, the raw container, calls, and errors."""

    notes = raw.get("notes")
    has_tool_calls = "tool_calls" in raw or (
        isinstance(notes, dict) and "tool_calls" in notes
    )
    calls_raw = raw.get("tool_calls")
    if calls_raw is None and isinstance(notes, dict):
        calls_raw = notes.get("tool_calls")
    parse_errors: dict[str, dict[str, str]] = {}
    if isinstance(calls_raw, list):
        return has_tool_calls, calls_raw, [_adapt_tool_call(i) for i in calls_raw], {}
    if has_tool_calls:
        parse_errors["tool_calls"] = {
            "type": "invalid_container",
            "source": ("tool_calls" if "tool_calls" in raw else "notes.tool_calls"),
            "message": "tool_calls must be a list",
        }
    return has_tool_calls, calls_raw, [], parse_errors


def _tool_call_completeness(
    raw: dict[str, Any], calls_raw: Any, has_tool_calls: bool
) -> str:
    capture = raw.get("tool_calls_capture")
    complete = (
        isinstance(calls_raw, list)
        and isinstance(capture, dict)
        and capture.get("available") is True
        and capture.get("complete") is True
    )
    if complete:
        return "complete"
    return "partial" if has_tool_calls else "unknown"


def _adapt_tool_call(item: Any) -> dict[str, Any]:
    if not isinstance(item, dict):
        return {
            "native_id": None,
            "call_id": None,
            "name": None,
            "raw": item,
            "source_item": item,
            "decoded_arguments": None,
            "decoded_result": None,
            "parse_errors": {"item": "tool item is not an object"},
        }
    errors: dict[str, str] = {}
    raw_arguments = item.get("arguments", item.get("raw_arguments"))
    raw_result = item.get("result", item.get("output", item.get("raw_result")))
    decoded_arguments = _decode(raw_arguments, "arguments", errors)
    decoded_result = _decode(raw_result, "result", errors)
    return {
        "native_id": item.get("native_id", item.get("id")),
        "call_id": item.get("call_id"),
        "name": item.get("name", item.get("tool_name")),
        "raw_arguments": raw_arguments,
        "decoded_arguments": decoded_arguments,
        "raw_result": raw_result,
        "decoded_result": decoded_result,
        "status": item.get("status"),
        "error": item.get("error"),
        "parse_errors": errors,
        "raw": item,
        "source_item": item,
    }


def _decode(value: Any, label: str, errors: dict[str, str]) -> Any:
    if isinstance(value, (dict, list)) or value is None:
        return value
    if not isinstance(value, str):
        return value
    try:
        return json.loads(value)
    except json.JSONDecodeError as exc:
        errors[label] = f"{type(exc).__name__}: {exc.msg}"
        return None


def _correlations(calls: list[dict[str, Any]]) -> list[dict[str, Any]]:
    correlations = []
    for call in calls:
        result = call.get("decoded_result")
        result_id = (
            result.get("id", result.get("native_id"))
            if isinstance(result, dict)
            else None
        )
        if call.get("native_id") is not None:
            mechanism = "native_id"
        elif result_id is not None:
            mechanism = "result_containment"
        elif call.get("call_id") is not None:
            mechanism = "call_id"
        else:
            mechanism = "unresolved"
        correlations.append(
            {
                "native_id": call.get("native_id"),
                "call_id": call.get("call_id"),
                "result_native_id": result_id,
                "result_correlation": mechanism,
            }
        )
    return correlations


__all__ = ["adapt_generation_evidence"]
