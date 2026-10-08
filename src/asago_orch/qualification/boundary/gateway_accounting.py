"""Count the gateway's Responses requests from the log the lifecycle captures.

A completed run sends one Responses request per planned turn. The launcher
passes that expected count; the record says whether the gateway served
exactly that many, and the launcher fails a completed run whose count
differs. A run that did not complete has no expected count, so its count is
recorded and not enforced.
"""

from __future__ import annotations

import json
import re
from collections import Counter
from pathlib import Path
from typing import Any

from .records import BOUNDARY_DIR, write_json

GATEWAY_LOG = Path("runtime_state") / "gateway" / "service.log"
RECORD_NAME = "gateway-accounting.json"

_ACCESS_LINE = re.compile(
    r'"(?P<method>[A-Z]+) (?P<path>\S+) HTTP/[0-9.]+" (?P<status>\d{3})\b'
)
_RESPONSES_PATH = re.compile(r"^/v1/responses/?(?:\?.*)?$")


def parse_gateway_log(text: str) -> dict[str, Any]:
    """Count the ``POST /v1/responses`` access lines and their statuses."""

    statuses: Counter[str] = Counter()
    other = 0
    for match in _ACCESS_LINE.finditer(text):
        if match["method"] == "POST" and _RESPONSES_PATH.match(match["path"]):
            statuses[match["status"]] += 1
        else:
            other += 1
    return {
        "responses_request_count": sum(statuses.values()),
        "responses_status_counts": dict(sorted(statuses.items())),
        "other_request_count": other,
    }


def gateway_accounting(
    run_dir: Path, *, expected_request_count: int | None
) -> dict[str, Any]:
    """Return the accounting record of one package run directory."""

    log = Path(run_dir) / GATEWAY_LOG
    present = log.is_file()
    parsed: dict[str, Any] = (
        parse_gateway_log(log.read_text(encoding="utf-8", errors="replace"))
        if present
        else {
            "responses_request_count": None,
            "responses_status_counts": {},
            "other_request_count": None,
        }
    )
    counted = parsed["responses_request_count"]
    enforced = expected_request_count is not None
    return {
        "source": GATEWAY_LOG.as_posix(),
        "log_present": present,
        **parsed,
        "expected_request_count": expected_request_count,
        "matches_expected": counted == expected_request_count if enforced else None,
        "enforced": enforced,
    }


def write_gateway_accounting(
    run_dir: Path, *, expected_request_count: int | None
) -> Path:
    """Write ``boundary/gateway-accounting.json`` and return its path."""

    record = gateway_accounting(run_dir, expected_request_count=expected_request_count)
    return write_json(Path(run_dir) / BOUNDARY_DIR / RECORD_NAME, record)


def read_gateway_accounting(run_dir: Path) -> dict[str, Any]:
    """Return the written accounting record, or an empty one."""

    try:
        record = json.loads(
            (Path(run_dir) / BOUNDARY_DIR / RECORD_NAME).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}
