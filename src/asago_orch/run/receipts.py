"""Read the files a qualification launcher leaves in one item's run directory.

The launcher writes ``receipt.json`` when it ran the package and
``preflight.json`` when it rejected the package before services started.
Execute classifies every attempt from these files; score reads the same
receipt fields for its execution lane.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

PACKAGE_MANIFEST = "manifest.json"
RECEIPT_FILENAME = "receipt.json"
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
    return value if isinstance(value, str) and value else None


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def receipt_fields(receipt: Mapping[str, Any]) -> dict[str, Any]:
    """Extract the recorded measurement fields; absent fields become null."""

    observation = _mapping(receipt.get("observation"))
    rich_result = _mapping(receipt.get("rich_result"))
    detections = receipt.get("detectors")
    judge_value = receipt.get("judge")
    judge = None
    if isinstance(judge_value, Mapping):
        judge = {
            "verdict": _text(_mapping(judge_value.get("output")).get("verdict")),
            "reason": _text(judge_value.get("reason")),
        }
    return {
        "execution_status": _text(receipt.get("status")),
        "detector_outcome": _text(observation.get("outcome"))
        or _text(rich_result.get("outcome")),
        "judge": judge,
        "detector_outcomes": {
            str(item["detector"]): _text(item.get("outcome"))
            for item in (detections if isinstance(detections, list) else [])
            if isinstance(item, Mapping) and isinstance(item.get("detector"), str)
        },
        "package_digest": _text(receipt.get("package_digest")),
        "incomplete_reason": _text(receipt.get("incomplete_reason")),
    }


def read_receipt(run_dir: Path) -> dict[str, Any] | None:
    """Return the receipt fields and digest, or None without a readable receipt."""

    path = run_dir / RECEIPT_FILENAME
    receipt, _ = read_object(path)
    if receipt is None:
        return None
    fields = receipt_fields(receipt)
    fields["receipt_sha256"] = hashlib.sha256(path.read_bytes()).hexdigest()
    return fields


def preflight_reason(preflight: Mapping[str, Any]) -> str | None:
    for key in _PREFLIGHT_REASON_KEYS:
        reason = _text(preflight.get(key))
        if reason is not None:
            return reason
    rejection = _mapping(preflight.get("rejection"))
    return _text(rejection.get("reason")) or _text(rejection.get("code"))


def classify(run_dir: Path, exit_code: int) -> dict[str, Any]:
    """Classify one launcher attempt from the files in its run directory."""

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
            outcome.update(receipt_fields(receipt))
            if (
                receipt.get("runtime_status") == "not_started"
                and isinstance(receipt.get("incomplete_reason"), str)
                and receipt["incomplete_reason"].startswith("port_in_use:")
            ):
                reason = receipt["incomplete_reason"]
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
    outcome["failure_reason"] = (
        f"launcher exited with code {exit_code} without writing "
        "receipt.json or preflight.json"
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
    "receipt_fields",
]
