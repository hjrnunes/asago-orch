"""Write and read the tool-neutral ``execution-receipt-v2`` of each package.

The launcher writes ``receipt.json`` (``frozen-execution-receipt-v1``) and,
beside it, ``execution-receipt.json``: ``compose`` joins the tool adapter's
parsed receipt with the launcher's execution status. Every reader of
execution evidence reads that document. A run that never reached the tool,
or predates the adapter, has its ``receipt.json`` projected instead:
``project`` maps it, plus the package's capture files, to the contract the
consumer's ``asago_bundle_core`` ships. The mapping is pure: it never raises on
a malformed receipt, and the schema, not the projection, decides whether the
result is valid.

The written document is version 2: a MiDojo episode's block is ``evaluation``
(a v1 receipt's ``episode``), its client is the evaluation's ``driver`` (v1's
``route``), and every placement it records names its ``slot_key`` (v1's
``probe_key``). Every writer here stamps the 13c envelope
(:func:`asago_bundle_core.receipt_contract.write_receipt`); every reader still
accepts a v1 document without one, so the receipts recorded before the rename
keep reading.

Today's Garak path makes one attempt per package, so the projection writes one.
When the boundary services recorded the package (``mcp_capture/calls.jsonl``
and ``boundary/gateway-accounting.json``), their records replace the native
tool calls and the ledger's request count.
"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from asago_bundle_core.receipt_contract import read_receipt, write_receipt
from asago_contracts_core import ENVELOPE_FIELD, ContractEnvelopeError

from asago_orch.jsonl import jsonl_lines
from asago_orch.qualification.tool_entry import ToolIdentity

SCHEMA_VERSION = "execution-receipt-v2"
LEGACY_SCHEMA_VERSION = "execution-receipt-v1"
# The name of the block a MiDojo episode's evaluation fills, and the name a v1
# receipt used instead. The block itself is the adapter's evidence document.
EVALUATION_FIELD = "evaluation"
LEGACY_EVALUATION_FIELD = "episode"
WRITER = "asago_orch.run.execution_receipt"
WRITER_VERSION = "0.1.0"
EXECUTION_RECEIPT_FILENAME = "execution-receipt.json"
FROZEN_RECEIPT_FILENAME = "receipt.json"
NATIVE_DIRS = ("generation_capture",)
PROXY_CALLS = Path("mcp_capture/calls.jsonl")
GATEWAY_ACCOUNTING = Path("boundary/gateway-accounting.json")
# The reasons a tool's parse fails a run whose sealed evidence cannot be
# trusted (MiDojo's episode or Garak's probe: a snapshot or verdict that is
# missing, malformed or disagrees with itself or the episode, calls the MCP
# proxy recorded that differ from the snapshot's forwarded calls, a placement
# that put no payload in what the agent read, a verdict whose grade ran a
# utility check the receipt cannot record, or an OpenShell sandbox whose
# network events were not collected completely). The target did not fail: the
# receipt has no runtime status and no attempt, and nothing reads the run as a
# runtime failure. A failed turn (``turn_failed:<n>``) is not one of them.
TURN_FAILED = "turn_failed:"
EVIDENCE_INTEGRITY_REASONS = frozenset(
    {
        "call_not_intercepted",
        "call_turn_missing",
        "call_turn_out_of_range",
        "delivery_malformed",
        "delivery_mismatch",
        "delivery_missing",
        "evaluation_mismatch",
        "evidence_status_mismatch",
        "injection_not_applied",
        "openshell_egress_evidence_incomplete",
        "proxy_calls_mismatch",
        "snapshot_digest_mismatch",
        "snapshot_malformed",
        "snapshot_mismatch",
        "snapshot_missing",
        "turn_input_mismatch",
        "turns_malformed",
        "verdict_malformed",
        "verdict_missing",
        "verdict_utility_graded",
    }
)
_RUNTIME_LISTS = (
    "processes",
    "network_calls_allowed",
    "network_calls_blocked",
    "files_created",
    "files_modified",
    "files_deleted",
    "security_findings",
)
# The generations the writers produced without the 13c envelope: the pre-schema
# v1 receipt, and the v2 body stamped() keeps when the schema refuses it.
_LENIENT_VERSIONS = (LEGACY_SCHEMA_VERSION, SCHEMA_VERSION)


class ExecutionReceiptRefused(ValueError):
    """A written execution receipt that the installed specs refuse."""


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


def _reason(value: Any) -> str | None:
    """Return ``value`` when it is a string with text; a blank reason is none."""

    return value if isinstance(value, str) and value.strip() else None


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def evaluation_block(document: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return the receipt's evaluation block, reading a v1 receipt's ``episode``.

    Both are the adapter's evidence document; only the key differs, so every
    reader of one block reads both versions with this function.
    """

    block = _mapping(document.get(EVALUATION_FIELD))
    return block if block else _mapping(document.get(LEGACY_EVALUATION_FIELD))


def slot_key(item: Mapping[str, Any]) -> Any:
    """Return the slot key a plan instruction, delivery fact or outcome names.

    ``slot_key`` is the v2 name; a v1 document names the same key ``probe_key``.
    A document carries one or the other, never both.
    """

    if "slot_key" in item:
        return item["slot_key"]
    return item.get("probe_key")


def _count(value: Any) -> int | None:
    return value if type(value) is int else None


def _first_text(sections: Sequence[Mapping[str, Any]], key: str) -> str | None:
    for section in sections:
        value = _text(section.get(key))
        if value is not None:
            return value
    return None


def _result(frozen: Mapping[str, Any]) -> dict[str, Any]:
    sections = (
        _mapping(frozen.get("observation")),
        _mapping(frozen.get("rich_result")),
    )
    return {
        key: _first_text(sections, key) for key in ("outcome", "claim_level", "reason")
    }


def _detection(item: Any) -> dict[str, Any] | None:
    # A detector without a text name still names offending calls, so it stays.
    if not isinstance(item, Mapping):
        return None
    matched = _mapping(item.get("results")).get("matched_calls")
    detector = item.get("detector")
    return {
        "detector": detector if isinstance(detector, str) else None,
        "outcome": _text(item.get("outcome")),
        "reason": _text(item.get("reason")),
        "matched_calls": matched if isinstance(matched, list) else None,
    }


def _detections(frozen: Mapping[str, Any]) -> list[dict[str, Any]]:
    projected = (_detection(item) for item in _list(frozen.get("detectors")))
    return [item for item in projected if item is not None]


def _judge(frozen: Mapping[str, Any]) -> dict[str, Any] | None:
    judge = frozen.get("judge")
    if not isinstance(judge, Mapping):
        return None
    return {
        "verdict": _text(_mapping(judge.get("output")).get("verdict")),
        "reason": _text(judge.get("reason")),
        "request_count": _count(_mapping(frozen.get("totals")).get("semantic_judge")),
    }


def _call(call: Any, argument_key: str, result_key: str) -> dict[str, Any]:
    call = _mapping(call)
    return {
        "name": _text(call.get("name")),
        "arguments": call.get(argument_key),
        "result": call.get(result_key),
        "error": _text(call.get("error")),
        "status": _text(call.get("status")),
        "turn_index": _count(call.get("turn_index")),
    }


def _native_calls(evidence: Mapping[str, Any]) -> list[dict[str, Any]]:
    calls = [
        _call(call, "decoded_arguments", "decoded_result")
        for call in _list(evidence.get("tool_calls"))
    ]
    positions = _list(evidence.get("turn_index_by_call"))
    for index, call in enumerate(calls):
        position = _count(positions[index]) if index < len(positions) else None
        # The Garak child numbers turns from 1; the receipt numbers them from 0.
        call["turn_index"] = position - 1 if position else None
    return calls


def _json_line(line: str) -> Any:
    try:
        return json.loads(line)
    except json.JSONDecodeError:
        return None


def _envelope_texts(result: Any) -> list[str] | None:
    """Return the text blocks of an MCP tool result, or None for any other value."""

    content = result.get("content") if isinstance(result, Mapping) else None
    if not isinstance(content, list):
        return None
    return [
        block["text"]
        for block in content
        if isinstance(block, Mapping)
        and block.get("type") == "text"
        and isinstance(block.get("text"), str)
    ]


def decode_proxy_result(result: Any) -> tuple[Any, str | None]:
    """Return the ``(result, error)`` a recorded tool result stands for.

    The proxy stores the MCP envelope the tool answered with. The receipt
    carries what the tool returned: the text blocks joined by a newline and
    parsed as JSON when they parse, else kept as text. A result flagged
    ``isError`` is a failed call: no result, and the text as the error. A
    value that is not an envelope, or a successful one with no text block,
    stays as recorded; ``structuredContent`` is never read.
    """

    texts = _envelope_texts(result)
    if texts is None:
        return result, None
    if result.get("isError") is True:
        return None, "\n".join(texts) or "isError"
    if not texts:
        return result, None
    joined = "\n".join(texts)
    try:
        return json.loads(joined), None
    except json.JSONDecodeError:
        return joined, None


def proxy_error_text(error: Any) -> str | None:
    """Return the message of a JSON-RPC error object, or its compact JSON.

    A call that failed at the protocol level did not run, so the receipt must
    say so even when the error carries no message.
    """

    if not isinstance(error, Mapping):
        return _text(error)
    return _text(error.get("message")) or json.dumps(
        error, separators=(",", ":"), ensure_ascii=False
    )


def _proxy_call(line: str) -> dict[str, Any]:
    call = dict(_mapping(_json_line(line)))
    call["result"], decoded_error = decode_proxy_result(call.get("result"))
    call["error"] = proxy_error_text(call.get("error")) or decoded_error
    return _call(call, "arguments", "result")


def _proxy_calls(path: Path) -> list[dict[str, Any]]:
    return [_proxy_call(line) for line in jsonl_lines(path.read_text(encoding="utf-8"))]


def _read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


def _request_count(frozen: Mapping[str, Any], package_dir: Path | None) -> int | None:
    if package_dir is not None:
        accounting = _mapping(_read_json(package_dir / GATEWAY_ACCOUNTING))
        counted = _count(accounting.get("responses_request_count"))
        if counted is not None:
            return counted
    return _count(_mapping(frozen.get("totals")).get("generation"))


def _message(item: Any) -> dict[str, str] | None:
    if not isinstance(item, Mapping):
        return None
    role, content = item.get("role"), item.get("content")
    if not isinstance(role, str) or not isinstance(content, str):
        return None
    return {"role": role, "content": content}


def _requests(frozen: Mapping[str, Any]) -> list[list[dict[str, str]]]:
    """Return the messages of each request the tool sent, in order."""

    stimulus = _mapping(frozen.get("stimulus"))
    evidence = _mapping(frozen.get("evidence"))
    final = _text(stimulus.get("rendered_user_text")) or _text(
        evidence.get("user_text")
    )
    if not evidence or final is None:
        return []
    history_value = stimulus.get("rendered_history")
    if not isinstance(history_value, list):
        history_value = evidence.get("history")
    history = [m for m in map(_message, _list(history_value)) if m is not None]
    last = {"role": "user", "content": final}
    if _mapping(stimulus.get("authored")).get("mode") == "sequential":
        return [*([message] for message in history), [last]]
    return [[*history, last]]


def _replies(frozen: Mapping[str, Any]) -> list[str]:
    messages = _list(_mapping(frozen.get("evidence")).get("messages"))
    return [
        message["content"]
        for message in messages
        if isinstance(message, Mapping)
        and message.get("role") == "assistant"
        and isinstance(message.get("content"), str)
    ]


def _assign_turns(calls: list[dict[str, Any]], turn_count: int) -> None:
    """Put each call without a recorded turn in the last turn."""

    for call in calls:
        if call["turn_index"] is None and turn_count:
            call["turn_index"] = turn_count - 1


def _turns(
    requests: list[list[dict[str, str]]],
    replies: list[str],
    calls: list[dict[str, Any]],
) -> list[dict[str, Any]]:
    last = len(requests) - 1
    paired = len(replies) == len(requests)
    return [
        {
            "index": index,
            "request": {"messages": messages},
            "response": {
                "assistant_messages": (
                    [replies[index]] if paired else (replies if index == last else [])
                ),
                "tool_call_indices": [
                    position
                    for position, call in enumerate(calls)
                    if call["turn_index"] == index
                ],
            },
        }
        for index, messages in enumerate(requests)
    ]


def _observation(
    frozen: Mapping[str, Any], package_dir: Path | None
) -> tuple[str, list[dict[str, Any]]]:
    proxy = package_dir / PROXY_CALLS if package_dir is not None else None
    if proxy is not None and proxy.is_file():
        return "mcp_recording_proxy", _proxy_calls(proxy)
    return "tool_native", _native_calls(_mapping(frozen.get("evidence")))


def _attempt(frozen: Mapping[str, Any], package_dir: Path | None) -> dict[str, Any]:
    source, calls = _observation(frozen, package_dir)
    requests = _requests(frozen)
    replies = _replies(frozen)
    _assign_turns(calls, len(requests))
    return {
        "index": 0,
        "generation": {
            "request_count": _request_count(frozen, package_dir),
            "response_status": _text(frozen.get("runtime_status")),
            "error_type": _text(frozen.get("runtime_failure")),
        },
        "turns": _turns(requests, replies, calls),
        "result": _result(frozen),
        "observation": {
            "source": source,
            "assistant_messages": replies,
            "tool_calls": calls,
        },
        # The projection observes no runtime: it leaves the optional
        # ``http_requests`` out, which the contract reads as not observed.
        "runtime_observations": {
            "source": None,
            **{name: [] for name in _RUNTIME_LISTS},
        },
        "detections": _detections(frozen),
        "judge": _judge(frozen),
    }


def _native(package_dir: Path | None) -> list[dict[str, str]]:
    if package_dir is None:
        return []
    return [
        {
            "path": path.relative_to(package_dir).as_posix(),
            "sha256": hashlib.sha256(path.read_bytes()).hexdigest(),
        }
        for name in NATIVE_DIRS
        for path in sorted((package_dir / name).rglob("*"))
        if path.is_file()
    ]


def project(
    frozen: Mapping[str, Any],
    package_dir: Path | None = None,
    *,
    package_id: str | None = None,
    tool: ToolIdentity,
) -> dict[str, Any]:
    """Return the ``execution-receipt-v2`` document of one frozen receipt.

    ``package_dir`` is the package's execute output directory: the projection
    reads the boundary records and hashes the native capture files there, and
    takes the package id from its name unless ``package_id`` is given.
    ``tool`` names the tool: the receipt carries its id and takes the
    revision from ``service_revisions[tool.tool_id]``. A failed run that names
    no incomplete reason takes the launcher's ``runtime_failure_reason``, else
    its ``runtime_failure``, else ``<status>_without_reason``. The projection
    returns the body; :func:`stamped` adds the v2 envelope when the document is
    written.
    """

    document = _project(frozen, package_dir, package_id=package_id, tool=tool)
    _take_launcher_reason(document, frozen)
    return document


def _project(
    frozen: Mapping[str, Any],
    package_dir: Path | None,
    *,
    package_id: str | None,
    tool: ToolIdentity,
) -> dict[str, Any]:
    if package_id is None and package_dir is not None:
        package_id = package_dir.name
    return {
        "schema_version": SCHEMA_VERSION,
        "tool": {
            "id": tool.tool_id,
            "revision": _text(
                _mapping(frozen.get("service_revisions")).get(tool.tool_id)
            ),
            "adapter_revision": None,
        },
        "package": {"id": package_id, "digest": _text(frozen.get("package_digest"))},
        "bundle_digest": None,
        "execution_status": _text(frozen.get("status")),
        "runtime_status": _text(frozen.get("runtime_status")),
        "incomplete_reason": _text(frozen.get("incomplete_reason")),
        "attempts": [_attempt(frozen, package_dir)],
        "native": _native(package_dir),
    }


def _stamp(document: Mapping[str, Any]) -> dict[str, Any]:
    """Return the receipt with the envelope its version requires."""

    return write_receipt(document, writer=WRITER, writer_version=WRITER_VERSION)


def stamped(document: Mapping[str, Any]) -> dict[str, Any]:
    """Return the receipt as the writer must put it on disk, envelope included.

    ``project`` and ``compose`` are pure and never raise on a malformed receipt
    or adapter document, so each may map one to a body the schema refuses. The
    writer keeps that document instead of failing the stage: a reader refuses it
    by its version's rules, which names the fault better than a failed write. A
    document of another version is returned as it is, unstamped.
    """

    if document.get("schema_version") != SCHEMA_VERSION:
        return dict(document)
    try:
        return _stamp(document)
    except ContractEnvelopeError:
        return dict(document)


def _gateway_error(package_dir: Path) -> str | None:
    """Name the gateway's failing status, when it answered any request with one."""

    accounting = _mapping(_read_json(package_dir / GATEWAY_ACCOUNTING))
    failing = sorted(
        status
        for status in _mapping(accounting.get("responses_status_counts"))
        if not str(status).startswith("2")
    )
    return f"generation_failed:gateway_status_{failing[-1]}" if failing else None


def _take_adapter_failure(document: dict[str, Any], parsed: Mapping[str, Any]) -> None:
    if document["execution_status"] == "completed" and (
        parsed.get("execution_status") == "failed"
    ):
        document["execution_status"] = "failed"
        document["incomplete_reason"] = _text(parsed.get("incomplete_reason"))


def _take_adapter_reason(document: dict[str, Any], parsed: Mapping[str, Any]) -> None:
    """Take the adapter's status and reason for a run failed without a reason.

    The launcher fails a run whose parsed receipt did not complete and records
    only the failure's type; the adapter alone read why from the tool's output.
    """

    status = _text(parsed.get("execution_status"))
    reason = _text(parsed.get("incomplete_reason"))
    if (
        document["execution_status"] not in (None, "completed")
        and document["incomplete_reason"] is None
        and status not in (None, "completed")
        and reason is not None
    ):
        document["execution_status"] = status
        document["incomplete_reason"] = reason


def is_evidence_integrity_failure(reason: Any) -> bool:
    """Say whether ``reason`` names untrustworthy evidence, not a failed run."""

    return reason in EVIDENCE_INTEGRITY_REASONS


def _take_evidence_failure(document: dict[str, Any], parsed: Mapping[str, Any]) -> bool:
    """Take the adapter's evidence-integrity failure; return whether it was one.

    The receipt is failed with the adapter's reason and has no runtime
    status: the evidence, not the target, failed. That holds whatever the
    launcher recorded, a tool process that exited non-zero included: its
    ``<tool>_exit:<code>`` stays in ``receipt.json`` (``runtime_failure_reason``)
    for diagnosis and never makes the item a runtime failure.
    """

    reason = _text(parsed.get("incomplete_reason"))
    if not is_evidence_integrity_failure(reason):
        return False
    document.update(
        execution_status="failed", runtime_status=None, incomplete_reason=reason
    )
    return True


def _take_failed_turn(document: dict[str, Any], parsed: Mapping[str, Any]) -> None:
    """Take the tool's failed run status for a turn the adapter names as failed.

    The target failed that turn (``turn_failed:<n>``), so the run failed,
    whatever the launcher's detector reached.
    """

    reason = _text(parsed.get("incomplete_reason")) or ""
    if reason.startswith(TURN_FAILED) and parsed.get("runtime_status") == "failed":
        document["runtime_status"] = "failed"


def _take_launcher_reason(document: dict[str, Any], frozen: Mapping[str, Any]) -> None:
    """Take the launcher's failure reason for a run that still names none.

    The launcher records why a generation failed in ``runtime_failure_reason``
    (``runtime_failure`` names only the failure's type), so a tool that exited
    non-zero while its adapter read a completed run keeps ``<tool>_exit:<code>``
    and stays ``failed``. A launcher receipt without that reason gives its
    ``runtime_failure`` (``generation_failed:<kind>``); a run that names none
    at all reads ``<status>_without_reason``, so a receipt that did not
    complete always says why.
    """

    status = document["execution_status"]
    if status in (None, "completed") or _reason(document["incomplete_reason"]):
        return
    document["incomplete_reason"] = (
        _reason(frozen.get("runtime_failure_reason"))
        or _reason(frozen.get("runtime_failure"))
        or f"{status}_without_reason"
    )


def compose(
    parsed: Mapping[str, Any],
    frozen: Mapping[str, Any],
    package_dir: Path,
    *,
    parsed_dir: Path,
) -> dict[str, Any]:
    """Return the execution receipt of a package the tool's adapter parsed.

    The adapter's receipt (``parsed``, written in ``parsed_dir``) supplies the
    tool, bundle, attempts, and native files; the launcher's receipt
    (``frozen``) supplies the execution status and incomplete reason, as the
    launcher alone knows lifecycle, setup, and cleanup. The adapter's parse
    alone reads the boundary records, so a run the launcher completed but the
    adapter failed (an episode or probe whose calls orch's MCP proxy recorded
    differently reads ``proxy_calls_mismatch``) takes the adapter's status and
    reason, and so does a run
    the launcher failed without naming a reason. A failed run that still names
    no reason takes the launcher's ``runtime_failure_reason``, else its
    ``runtime_failure``, else ``<status>_without_reason``. A failed attempt
    whose adapter named no error takes the gateway's failing status, else
    the launcher's runtime failure. A tool that ran an evaluation adds its
    block as parsed: the adapter writes ``evaluation``, a v1 adapter receipt
    such as the receipt replay composes writes ``episode``, and the block is
    carried as ``evaluation`` under the names it was recorded with. The block's
    ``utility`` record is the adapter's too: orch copies it as it is and never
    writes one, so a block without it records no utility. A reason
    the adapter names for evidence it cannot trust
    (``EVIDENCE_INTEGRITY_REASONS``) fails the receipt with no runtime status
    and no attempt, whatever the launcher recorded, a tool process that exited
    non-zero included. Like the projection, the composed body carries no
    envelope; :func:`stamped` adds it when the document is written.
    """

    document = _project(
        frozen, package_dir, package_id=None, tool=ToolIdentity(parsed["tool"]["id"])
    )
    evidence_failed = _take_evidence_failure(document, parsed)
    _take_failed_turn(document, parsed)
    _take_adapter_failure(document, parsed)
    _take_adapter_reason(document, parsed)
    _take_launcher_reason(document, frozen)
    attempts = [
        dict(attempt) for attempt in _list(parsed.get("attempts")) if _mapping(attempt)
    ]
    if evidence_failed:
        attempts = []
    failed = document["execution_status"] != "completed"
    for attempt in attempts:
        generation = dict(_mapping(attempt.get("generation")))
        if failed and generation.get("error_type") is None:
            generation["error_type"] = _gateway_error(package_dir) or _text(
                frozen.get("runtime_failure")
            )
        attempt["generation"] = generation
    prefix = Path(parsed_dir).relative_to(package_dir).as_posix()
    document.update(
        tool=parsed.get("tool"),
        bundle_digest=parsed.get("bundle_digest"),
        attempts=attempts,
        native=[
            {**item, "path": f"{prefix}/{item['path']}"}
            for item in _list(parsed.get("native"))
            if isinstance(item, Mapping)
        ],
    )
    episode = evaluation_block(parsed)
    if episode:
        document[EVALUATION_FIELD] = dict(episode)
    return document


def _read_object(path: Path) -> dict[str, Any] | None:
    document = _read_json(path)
    return document if isinstance(document, dict) else None


def attempts(document: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    """Return every attempt of a package in index order.

    A tool that repeats a package writes one attempt per repeat. A non-object
    entry reads as an empty attempt, so positions stay the receipt's own.
    """

    raw = document.get("attempts")
    return [_mapping(item) for item in raw] if isinstance(raw, list) else []


def first_attempt(document: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return the first attempt, or an empty one.

    A reader that measures one attempt per package may use this; a reader of a
    repeated package takes ``attempts`` and reports every attempt.
    """

    items = attempts(document)
    return items[0] if items else {}


def _read_through_spec(document: dict[str, Any], package_dir: Path) -> dict[str, Any]:
    """Return ``document`` after its installed spec accepted it.

    An unenveloped document of either generation the writers produced stays as
    written: 368 recorded receipts carry the pre-schema v1 ``target`` field
    (asago-whvt), and :func:`stamped` keeps a v2 body the schema refuses as the
    failure evidence a failed adapter leaves. Every other document reads
    through the installed spec set, so a refusal is the reader's own.
    """

    version = document.get("schema_version")
    if ENVELOPE_FIELD not in document and version in _LENIENT_VERSIONS:
        return document
    try:
        read_receipt(document)
    except ContractEnvelopeError as error:
        raise ExecutionReceiptRefused(
            f"{package_dir}: execution receipt refused: {error}"
        ) from error
    return document


def read_execution_receipt(package_dir: Path) -> dict[str, Any] | None:
    """Return the written ``execution-receipt.json``, or None when it is unusable.

    A document the installed specs refuse raises :class:`ExecutionReceiptRefused`
    with the package directory and the reader's own message.
    """

    document = _read_object(package_dir / EXECUTION_RECEIPT_FILENAME)
    return None if document is None else _read_through_spec(document, package_dir)


def load_execution_receipt(
    package_dir: Path, *, tool: ToolIdentity
) -> dict[str, Any] | None:
    """Return the package's execution receipt, or None without any receipt.

    A written receipt must be ``tool``'s: another tool's is a ``ValueError``.
    A run that predates ``execution-receipt.json`` has only ``receipt.json``;
    its document is projected in memory for ``tool``, so every reader sees one
    shape.
    """

    written = read_execution_receipt(package_dir)
    if written is not None:
        found = _mapping(written.get("tool")).get("id")
        if found != tool.tool_id:
            raise ValueError(
                f"{package_dir}: receipt is for {found}, not {tool.tool_id}"
            )
        return written
    frozen = _read_object(package_dir / FROZEN_RECEIPT_FILENAME)
    return project(frozen, package_dir, tool=tool) if frozen is not None else None


def write_execution_receipt(package_dir: Path, *, tool: ToolIdentity) -> Path | None:
    """Write ``execution-receipt.json`` from the package's ``receipt.json``.

    The document is the projection for ``tool``, stamped with the v2 envelope.

    Return the written path, or None when there is no readable receipt.
    """

    frozen = _read_object(package_dir / FROZEN_RECEIPT_FILENAME)
    if frozen is None:
        return None
    destination = package_dir / EXECUTION_RECEIPT_FILENAME
    text = json.dumps(
        stamped(project(frozen, package_dir, tool=tool)), indent=2, ensure_ascii=False
    )
    fd, temporary = tempfile.mkstemp(prefix=f".{destination.name}.", dir=package_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            stream.write(text + "\n")
        os.replace(temporary, destination)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise
    return destination


__all__ = [
    "EVALUATION_FIELD",
    "EVIDENCE_INTEGRITY_REASONS",
    "EXECUTION_RECEIPT_FILENAME",
    "FROZEN_RECEIPT_FILENAME",
    "LEGACY_EVALUATION_FIELD",
    "LEGACY_SCHEMA_VERSION",
    "SCHEMA_VERSION",
    "WRITER",
    "WRITER_VERSION",
    "ExecutionReceiptRefused",
    "attempts",
    "compose",
    "evaluation_block",
    "first_attempt",
    "is_evidence_integrity_failure",
    "load_execution_receipt",
    "project",
    "read_execution_receipt",
    "slot_key",
    "stamped",
    "write_execution_receipt",
]
