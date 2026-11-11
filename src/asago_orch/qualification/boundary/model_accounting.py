"""Derive ``boundary/model-accounting.json`` from the relay's rows.

The rows file is the source of truth: the relay appends it at admission, so a
launcher killed mid-run leaves every request it counted. The accounting record
is a summary of those rows plus the cap that applied.

Token totals cover the completion requests a leg forwarded. A completion
whose row holds no usage (the provider reported none, the request failed or
never finished, or the row predates usage) counts in
``requests_without_usage`` and adds no tokens. Every other forwarded request
(a model list, anything else) counts in ``requests_usage_not_applicable``, so
a leg's three counts add up to its forwarded requests. A leg where no request
reported usage has null token totals, never zero.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from asago_orch.jsonl import jsonl_lines

from .model_relay import (
    COMPLETION,
    GATEWAY_LEG,
    JUDGE_LEG,
    MODELS,
    OTHER,
    ROWS_NAME,
    rows_path,
)
from .model_usage import COMPLETION_TOKENS, PROMPT_TOKENS, valid_usage
from .records import BOUNDARY_DIR, write_json

RECORD_NAME = "model-accounting.json"
_LEGS = (GATEWAY_LEG, JUDGE_LEG)
_CLASSES = (MODELS, COMPLETION, OTHER)
WITH_USAGE, WITHOUT_USAGE = "requests_with_usage", "requests_without_usage"
NOT_APPLICABLE = "requests_usage_not_applicable"


def read_model_rows(run_dir: Path) -> list[dict[str, Any]]:
    """Return one merged row per request; a line that is not JSON is skipped."""

    try:
        text = rows_path(run_dir).read_text(encoding="utf-8")
    except OSError:
        return []
    merged: dict[int, dict[str, Any]] = {}
    for line in jsonl_lines(text):
        try:
            fields = json.loads(line)
        except ValueError:
            continue
        if isinstance(fields, dict) and isinstance(fields.get("sequence"), int):
            merged.setdefault(fields["sequence"], {}).update(fields)
    return [merged[sequence] for sequence in sorted(merged)]


def forwarded_judge_completions(run_dir: Path) -> int:
    """Count judge-leg completions admitted by the relay, including failures."""

    return sum(
        row.get("leg") == JUDGE_LEG
        and row.get("class") == COMPLETION
        and not row.get("refused")
        and not row.get("rejected")
        for row in read_model_rows(run_dir)
    )


def model_accounting(
    rows: list[dict[str, Any]], *, limit: int | None
) -> dict[str, Any]:
    """Return the totals of ``rows``; only forwarded requests count."""

    forwarded = [row for row in rows if not (row.get("refused") or row.get("rejected"))]
    finished = [row for row in forwarded if row.get("done")]
    return {
        "source": f"{BOUNDARY_DIR}/{ROWS_NAME}",
        "forwarded": len(forwarded),
        "refused": _flagged(rows, "refused"),
        "rejected": _flagged(rows, "rejected"),
        "unfinished": len(forwarded) - len(finished),
        "limit": limit,
        "by_leg": _count(forwarded, "leg", _LEGS),
        "by_class": _count(forwarded, "class", _CLASSES),
        "by_leg_class": _by_leg_class(forwarded),
        "status_counts": dict(
            sorted(Counter(str(row.get("status")) for row in finished).items())
        ),
        "transport_errors": _flagged(finished, "error"),
        "tokens_by_leg": {
            leg: _leg_tokens([row for row in forwarded if row["leg"] == leg])
            for leg in _LEGS
        },
    }


def token_block(
    prompt: int,
    completion: int,
    *,
    with_usage: int,
    without_usage: int,
    not_applicable: int,
) -> dict[str, Any]:
    """Return a token record: the reported totals and the requests behind them.

    The totals are null when no request reported usage.
    """

    unreported = with_usage == 0
    return {
        PROMPT_TOKENS: None if unreported else prompt,
        COMPLETION_TOKENS: None if unreported else completion,
        WITH_USAGE: with_usage,
        WITHOUT_USAGE: without_usage,
        NOT_APPLICABLE: not_applicable,
    }


def add_token_blocks(blocks: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    """Return the sum of token records; a null total adds no tokens."""

    blocks = list(blocks)
    return token_block(
        sum(block.get(PROMPT_TOKENS) or 0 for block in blocks),
        sum(block.get(COMPLETION_TOKENS) or 0 for block in blocks),
        with_usage=sum(block.get(WITH_USAGE, 0) for block in blocks),
        without_usage=sum(block.get(WITHOUT_USAGE, 0) for block in blocks),
        not_applicable=sum(block.get(NOT_APPLICABLE, 0) for block in blocks),
    )


def _leg_tokens(rows: list[dict[str, Any]]) -> dict[str, Any]:
    completions = [row for row in rows if row.get("class") == COMPLETION]
    usages = [
        usage
        for usage in (valid_usage(row.get("usage")) for row in completions)
        if usage is not None
    ]
    return token_block(
        sum(usage[PROMPT_TOKENS] for usage in usages),
        sum(usage[COMPLETION_TOKENS] for usage in usages),
        with_usage=len(usages),
        without_usage=len(completions) - len(usages),
        not_applicable=len(rows) - len(completions),
    )


def _flagged(rows: list[dict[str, Any]], key: str) -> int:
    return sum(1 for row in rows if row.get(key))


def _count(rows: list[dict[str, Any]], key: str, names: tuple[str, ...]) -> dict:
    counts = Counter(row[key] for row in rows)
    return {name: counts[name] for name in names}


def _by_leg_class(rows: list[dict[str, Any]]) -> dict[str, dict[str, int]]:
    """Return each leg's per-class counts; a leg with no request is absent."""

    legs = {leg: [row for row in rows if row["leg"] == leg] for leg in _LEGS}
    return {
        leg: {name: n for name, n in _count(leg_rows, "class", _CLASSES).items() if n}
        for leg, leg_rows in legs.items()
        if leg_rows
    }


def write_model_accounting(run_dir: Path, *, limit: int | None) -> Path:
    """Write ``boundary/model-accounting.json`` and return its path."""

    record = model_accounting(read_model_rows(run_dir), limit=limit)
    return write_json(Path(run_dir) / BOUNDARY_DIR / RECORD_NAME, record)


def read_model_accounting(run_dir: Path) -> dict[str, Any]:
    """Return the totals of a run's rows, or an empty record without rows.

    The cap comes from the written record when there is one; a launcher killed
    before it wrote the record still has its rows.
    """

    if not rows_path(run_dir).is_file():
        return {}
    return model_accounting(read_model_rows(run_dir), limit=_recorded_limit(run_dir))


def _recorded_limit(run_dir: Path) -> int | None:
    try:
        record = json.loads(
            (Path(run_dir) / BOUNDARY_DIR / RECORD_NAME).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return None
    limit = record.get("limit") if isinstance(record, dict) else None
    return limit if isinstance(limit, int) else None
