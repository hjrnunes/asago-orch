"""Read the files a qualification launcher leaves in one item's run directory.

The launcher writes ``receipt.json`` when it ran the package and
``preflight.json`` when it rejected the package before services started.
Execute writes ``execution-receipt.json`` (``execution-receipt-v1``) beside
the receipt. Every field here comes from that document, or from the receipt's
in-memory projection when a run predates it; execute classifies every attempt
from these files, and score reads the same fields for its execution lane.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from asago_orch.qualification.tool_entry import ToolIdentity
from asago_orch.run.execution_receipt import (
    FROZEN_RECEIPT_FILENAME,
    attempts,
    load_execution_receipt,
    project,
    read_execution_receipt,
)

PACKAGE_MANIFEST = "manifest.json"
RECEIPT_FILENAME = FROZEN_RECEIPT_FILENAME
PREFLIGHT_FILENAME = "preflight.json"
_PREFLIGHT_REASON_KEYS = (
    "rejection_reason",
    "reason",
    "capability_gap",
    "incomplete_reason",
    "error",
)


def read_object(path: Path) -> tuple[dict[str, Any] | None, str | None]:
    """Read a JSON object, returning an error description instead of raising."""

    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        return None, f"{path.name} is unreadable: {type(error).__name__}"
    if not isinstance(document, dict):
        return None, f"{path.name} is not a JSON object"
    return document, None


def _text(value: Any) -> str | None:
    """Return ``value`` when it is a string with text, else None (blank included)."""

    return value if isinstance(value, str) and value.strip() else None


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _attempt_fields(attempt: Mapping[str, Any]) -> dict[str, Any]:
    judge_value = attempt.get("judge")
    judge = None
    if isinstance(judge_value, Mapping):
        judge = {
            "verdict": _text(judge_value.get("verdict")),
            "reason": _text(judge_value.get("reason")),
        }
    detections = attempt.get("detections")
    return {
        "detector_outcome": _text(_mapping(attempt.get("result")).get("outcome")),
        "judge": judge,
        "detector_outcomes": {
            str(item["detector"]): _text(item.get("outcome"))
            for item in (detections if isinstance(detections, list) else [])
            if isinstance(item, Mapping) and isinstance(item.get("detector"), str)
        },
    }


def receipt_fields(document: Mapping[str, Any], attempt: int = 0) -> dict[str, Any]:
    """Extract the measurement fields of an execution receipt; absent are null.

    The attempt fields come from attempt ``attempt`` (the first by default). A
    receipt of more than one attempt also reports ``attempt_count`` and, as
    ``attempts``, the fields of every attempt by index; a receipt of one
    attempt carries neither key.
    """

    items = attempts(document)
    chosen = items[attempt] if 0 <= attempt < len(items) else {}
    fields = _attempt_fields(chosen)
    result = {
        "execution_status": _text(document.get("execution_status")),
        "detector_outcome": fields["detector_outcome"],
        "judge": fields["judge"],
        "detector_outcomes": fields["detector_outcomes"],
        "package_digest": _text(_mapping(document.get("package")).get("digest")),
        "incomplete_reason": _text(document.get("incomplete_reason")),
    }
    if len(items) > 1:
        result["attempt_count"] = len(items)
        result["attempts"] = [
            {"index": index, **_attempt_fields(item)}
            for index, item in enumerate(items)
        ]
    return result


def receipt_digest(run_dir: Path) -> str | None:
    """Return the SHA-256 of the item's ``receipt.json``, the execution's identity."""

    path = run_dir / RECEIPT_FILENAME
    return hashlib.sha256(path.read_bytes()).hexdigest() if path.is_file() else None


def read_receipt(run_dir: Path, *, tool: ToolIdentity) -> dict[str, Any] | None:
    """Return the receipt fields and digest, or None without a readable receipt."""

    document = load_execution_receipt(run_dir, tool=tool)
    if document is None:
        return None
    fields = receipt_fields(document)
    fields["receipt_sha256"] = receipt_digest(run_dir)
    return fields


def preflight_reason(preflight: Mapping[str, Any]) -> str | None:
    for key in _PREFLIGHT_REASON_KEYS:
        reason = _text(preflight.get(key))
        if reason is not None:
            return reason
    rejection = _mapping(preflight.get("rejection"))
    return _text(rejection.get("reason")) or _text(rejection.get("code"))


def classify(
    run_dir: Path, exit_code: int | None, *, tool: ToolIdentity
) -> dict[str, Any]:
    """Classify one launcher attempt of ``tool`` from its run directory's files.

    ``exit_code`` is the launcher's, None when it is not known (a run read back
    after execute stopped).
    """

    outcome: dict[str, Any] = {
        "executed": False,
        "execution_status": None,
        "detector_outcome": None,
        "judge": None,
        "detector_outcomes": {},
        "package_digest": None,
        "incomplete_reason": None,
        "receipt_sha256": None,
        "preflight_reason": None,
        "failure_reason": None,
    }
    receipt_path = run_dir / RECEIPT_FILENAME
    preflight_path = run_dir / PREFLIGHT_FILENAME
    if receipt_path.is_file():
        outcome["receipt_sha256"] = hashlib.sha256(
            receipt_path.read_bytes()
        ).hexdigest()
        receipt, error = read_object(receipt_path)
        if receipt is not None:
            # A written receipt is the evidence: a refusal wins over the
            # projection, which stands in only when no usable one was written.
            document = read_execution_receipt(run_dir)
            if document is None:
                document = project(receipt, run_dir, tool=tool)
            outcome.update(receipt_fields(document))
            reason = outcome["incomplete_reason"]
            if (
                document.get("runtime_status") == "not_started"
                and reason is not None
                and reason.startswith("port_in_use:")
            ):
                outcome["preflight_reason"] = reason
                outcome["failure_reason"] = f"preflight rejected: {reason}"
                return outcome
            outcome["executed"] = True
            return outcome
        outcome["failure_reason"] = error
        return outcome
    if preflight_path.is_file():
        preflight, error = read_object(preflight_path)
        reason = preflight_reason(preflight) if preflight is not None else error
        outcome["preflight_reason"] = reason
        outcome["failure_reason"] = (
            f"preflight rejected: {reason}"
            if reason
            else "preflight rejected without a recorded reason"
        )
        return outcome
    code = "" if exit_code is None else f" with code {exit_code}"
    outcome["failure_reason"] = (
        f"launcher exited{code} without writing receipt.json or preflight.json"
    )
    return outcome


__all__ = [
    "PACKAGE_MANIFEST",
    "PREFLIGHT_FILENAME",
    "RECEIPT_FILENAME",
    "classify",
    "preflight_reason",
    "read_object",
    "read_receipt",
    "receipt_digest",
    "receipt_fields",
]
