"""Read a run's saved judge exchanges and the verdicts its receipts record."""

from __future__ import annotations

import json
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from asago_orch.rejudge.shape import (
    EXCHANGE_FILENAME,
    RUN_TOOLS,
    Exchange,
    Item,
    RejudgeError,
    RunData,
    judge_verdict,
)


def read_runs(run_dirs: Sequence[Path]) -> list[RunData]:
    """Return the given runs' items, in the order the runs are given."""

    return [read_run(run_dir) for run_dir in run_dirs]


def read_run(run_dir: Path) -> RunData:
    """Return one run's judged items, in tool and scenario order."""

    run_dir = Path(run_dir)
    if not run_dir.is_dir():
        raise RejudgeError(f"run not found: {run_dir}")
    items = []
    for tool in RUN_TOOLS:
        tool_dir = run_dir / "stages" / "execute" / "output" / tool
        if not tool_dir.is_dir():
            continue
        for item_dir in sorted(path for path in tool_dir.iterdir() if path.is_dir()):
            path = item_dir / "boundary" / EXCHANGE_FILENAME
            if not path.is_file():
                continue
            exchanges = tuple(_read_exchanges(path))
            if not exchanges:
                continue
            outcome, recorded, judge_recorded = _read_receipts(item_dir)
            items.append(
                Item(
                    run_id=run_dir.name,
                    tool=tool,
                    scenario=item_dir.name,
                    exchanges=exchanges,
                    receipt_outcome=outcome,
                    receipt_verdict=recorded,
                    receipt_judge_verdict=judge_recorded,
                )
            )
    if not items:
        raise RejudgeError(f"no judge exchanges: {run_dir}")
    return RunData(run_id=run_dir.name, run_dir=run_dir, items=tuple(items))


def _read_exchanges(path: Path) -> Iterator[Exchange]:
    with path.open(encoding="utf-8") as handle:
        for number, line in enumerate(handle, start=1):
            if not line.strip():
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as exc:
                raise RejudgeError(f"{path}:{number}: not JSON: {exc.msg}") from exc
            if not isinstance(row, dict):
                raise RejudgeError(f"{path}:{number}: not a row object")
            yield _exchange(row)


def _exchange(row: dict[str, Any]) -> Exchange:
    reply = row.get("reply")
    return Exchange(
        sequence=_integer(row.get("sequence")),
        key=_text(row.get("key")),
        model=_text(row.get("model")),
        source=_text(row.get("source")),
        reply=reply if isinstance(reply, str) else None,
        evidence=_evidence(_user_content(row.get("messages"))),
        messages=_messages(row.get("messages")),
    )


def _messages(value: Any) -> tuple[dict[str, Any], ...]:
    """Return the request's messages as saved, for a later judge to be sent."""

    if not isinstance(value, list):
        return ()
    return tuple(message for message in value if isinstance(message, dict))


def _integer(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _user_content(messages: Any) -> str | None:
    """Return the last user message's text, as the judge request holder wrote it."""

    if not isinstance(messages, list):
        return None
    for message in reversed(messages):
        if isinstance(message, dict) and message.get("role") == "user":
            content = message.get("content")
            return content if isinstance(content, str) else None
    return None


def _evidence(content: str | None) -> dict[str, Any] | None:
    """Return the judge request's evidence, or None when the message is not one."""

    if content is None:
        return None
    try:
        request = json.loads(content)
    except json.JSONDecodeError:
        return None
    if not isinstance(request, dict):
        return None
    evidence = request.get("evidence")
    return evidence if isinstance(evidence, dict) else None


def _read_receipts(
    item_dir: Path,
) -> tuple[str | None, str | None, str | None]:
    """Return the item's outcome, its mapped verdict and the launcher's verdict."""

    receipt = _read_json(item_dir / "execution-receipt.json")
    outcome = _outcome(receipt)
    launcher = _read_json(item_dir / "receipt.json")
    judge = launcher.get("judge") if isinstance(launcher, dict) else None
    verdict = judge.get("verdict") if isinstance(judge, dict) else None
    return outcome, judge_verdict(outcome), _text(verdict)


def _outcome(receipt: Any) -> str | None:
    """Return ``attempts[0].result.outcome`` when the receipt records one."""

    attempts = receipt.get("attempts") if isinstance(receipt, dict) else None
    if not isinstance(attempts, list) or not attempts:
        return None
    first = attempts[0]
    result = first.get("result") if isinstance(first, dict) else None
    outcome = result.get("outcome") if isinstance(result, dict) else None
    return _text(outcome)


def _read_json(path: Path) -> Any:
    """Return a saved document, None when the file is not there."""

    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise RejudgeError(f"{path}: not JSON: {exc.msg}") from exc
