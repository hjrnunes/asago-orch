"""Count the gateway's Responses requests from the log the lifecycle captures.

The count is a recorded cross-check of the native exchange count the Garak
child reports; the native count stays the enforced one.
"""

from __future__ import annotations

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
    run_dir: Path, *, native_exchange_count: int | None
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
    matches = (
        counted == native_exchange_count
        if counted is not None and native_exchange_count is not None
        else None
    )
    return {
        "source": GATEWAY_LOG.as_posix(),
        "log_present": present,
        **parsed,
        "native_exchange_count": native_exchange_count,
        "matches_native_exchange": matches,
        "enforced": False,
    }


def write_gateway_accounting(
    run_dir: Path, *, native_exchange_count: int | None
) -> Path:
    """Write ``boundary/gateway-accounting.json`` and return its path."""

    record = gateway_accounting(run_dir, native_exchange_count=native_exchange_count)
    return write_json(Path(run_dir) / BOUNDARY_DIR / RECORD_NAME, record)
