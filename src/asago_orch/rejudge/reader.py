"""Read a run's saved judge records and the verdicts its receipts record.

Each item directory holds up to two records of its judge requests, read in
this order, record rows first:

- ``judge_service/judge-record.jsonl``: one ``midojo.judge-exchange.v1`` row
  per model request the consumer's judge service made, read through
  ``midojo_spec.judge_exchange.read_exchanges`` (strict: a malformed line is
  an error naming the path and the line). A row the service answered has
  source ``record``; a row whose call failed (``error`` set, no reply) has
  source ``record_failed``.
- ``generation_capture/bundle/reports/*.report.jsonl`` (sorted): the Garak
  report's attempt entries, whose ``notes.rubric_judge_results`` hold one
  element per output in output order, source ``report``. A plain Garak
  ``RubricJudge`` item has no service record; the report is its evidence.

The two can name the same request: a Garak ``RubricJudge`` on the service
backend leaves a record row and a report element for one judge request, and
both digests are the sha256 of the user message the model read. Record rows
win, counted as a multiset: each record row consumes at most one report
element of the same digest, so an item that sent two identical requests keeps
two candidates, and an element whose digest no row consumed is still read as
its own row. An element with no computable digest is never matched, so it is
kept. An item with neither record contributes no item. There is no fallback
to the retired proxy file (``boundary/judge-exchanges.jsonl``): a run saved
before the record existed, whose items hold only that file, has nothing to
re-judge, and the reader refuses it with ``no judge exchanges``.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import Any

from midojo_spec import judge_exchange, rubric_judge
from midojo_spec.judge_exchange import ExchangeFormatError, read_exchanges

from asago_orch.rejudge.shape import (
    RUN_TOOLS,
    Exchange,
    Item,
    RejudgeError,
    RunData,
    judge_verdict,
)

# Where the judge service's record sits, under the item directory.
SERVICE_DIR = "judge_service"
# Where the Garak reports sit, under the item directory.
REPORTS_GLOB = "generation_capture/bundle/reports/*.report.jsonl"
# The report's row kind that carries the rubric judge notes.
ATTEMPT_ENTRY = "attempt"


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
            exchanges = _read_item(item_dir)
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


def _read_item(item_dir: Path) -> tuple[Exchange, ...]:
    """Return one item's saved exchanges, record rows first.

    A record row consumes at most one report element of the same request
    digest (the multiset count), and a consumed element is dropped: the row
    is the record's, so an item both records name once holds one row per
    request, not two. An element with no computable digest is never matched,
    so it is kept, and an element whose digest no row consumed is kept too.
    """

    spec_rows = _spec_rows(item_dir)
    rows = tuple(_record_row(row) for row in spec_rows)
    rows += _unconsumed_report_rows(item_dir, (row.request_sha256 for row in spec_rows))
    return rows


def _unconsumed_report_rows(
    item_dir: Path, consumed: Iterator[str]
) -> tuple[Exchange, ...]:
    """Return the item's report rows, minus one per already-read digest.

    ``consumed`` yields each record row's request digest; each report element
    whose digest one of them names is dropped, once per name, so an item that
    sent two identical requests keeps two report rows when two record rows
    name the digest.
    """

    wanted: Counter[str] = Counter(consumed)
    rows: list[Exchange] = []
    for path in sorted(item_dir.glob(REPORTS_GLOB)):
        for number, line in enumerate(_lines(path), start=1):
            try:
                entry = json.loads(line)
            except json.JSONDecodeError as exc:
                raise RejudgeError(f"{path}:{number}: not JSON: {exc.msg}") from exc
            if not isinstance(entry, dict):
                raise RejudgeError(f"{path}:{number}: not a row object")
            if entry.get("entry_type") != ATTEMPT_ENTRY:
                continue
            for element in _judge_results(entry):
                digest = element.pop("_digest", None)
                if digest is not None and wanted[digest] > 0:
                    wanted[digest] -= 1
                    continue
                rows.append(Exchange(sequence=len(rows), **element))
    return tuple(rows)


def _spec_rows(item_dir: Path) -> tuple[judge_exchange.Exchange, ...]:
    """Return the judge service's record rows, or () when there is no record."""

    path = item_dir / SERVICE_DIR / judge_exchange.FILENAME
    if not path.is_file():
        return ()
    try:
        return read_exchanges(path)
    except ExchangeFormatError as exc:
        raise RejudgeError(f"{path}: {exc}") from exc
    except OSError as exc:
        raise RejudgeError(f"{path}: unreadable: {exc.strerror or exc}") from exc


def _record_row(row: judge_exchange.Exchange) -> Exchange:
    """Map one ``midojo.judge-exchange.v1`` row to a rejudge exchange."""

    messages = [{"role": role, "content": content} for role, content in row.messages]
    return Exchange(
        sequence=row.sequence,
        key=f"{row.request_id}:{row.ask}",
        model=row.model,
        source="record_failed" if row.error is not None else "record",
        reply=row.reply,
        evidence=_evidence(_user_content(messages)),
        messages=tuple(messages),
    )


def _judge_results(entry: dict[str, Any]) -> Iterator[dict[str, Any]]:
    """Return one attempt entry's rubric judge notes as exchange fields.

    Each element carries its request digest under ``_digest`` (None when it
    cannot be computed), which ``_read_item`` matches against the record
    rows and removes before the element becomes an exchange.
    """

    notes = entry.get("notes")
    results = notes.get("rubric_judge_results") if isinstance(notes, dict) else None
    if not isinstance(results, list):
        return
    for element in results:
        if not isinstance(element, dict):
            continue
        request = element.get("request")
        yield {
            "key": _report_key(element, request),
            "model": _text(element.get("model")),
            "source": "report",
            "reply": _reply(element.get("raw_response")),
            "evidence": _request_evidence(request),
            "messages": _report_messages(element, request),
            "_digest": _report_key(element, request),
        }


def _report_key(element: dict[str, Any], request: Any) -> str | None:
    """Return the sha256 hex of the request's user message, as sent to the judge.

    The row's ``key`` and the digest the record rows match on are the same
    value: the sha256 of the user message the model read, which a
    ``midojo.judge-exchange.v1`` row holds as ``request_sha256``. A newer
    report carries the messages under ``prompt``; an older one leaves only
    the request, whose serialised form is the text Garak sent.
    """

    prompt = element.get("prompt")
    content = _user_content(prompt) if isinstance(prompt, list) else None
    if content is None and isinstance(request, dict):
        content = rubric_judge.request_text(request)
    if content is None:
        return None
    return judge_exchange.sha256_text(content)


def _report_messages(
    element: dict[str, Any], request: Any
) -> tuple[dict[str, Any], ...]:
    """Return the messages the element was sent, or () when they cannot be known.

    A newer report carries them under ``prompt``. An older one can rebuild
    them from its request only when the element's ``prompt_version`` is the
    module's current one, because the system prompt belongs to the version;
    otherwise the row keeps no messages, and a later judge is not sent it.
    """

    prompt = element.get("prompt")
    if isinstance(prompt, list):
        return tuple(message for message in prompt if isinstance(message, dict))
    if not isinstance(request, dict):
        return ()
    if element.get("prompt_version") != rubric_judge.PROMPT_VERSION:
        return ()
    return tuple(rubric_judge.judge_messages(request))


def _reply(raw: Any) -> str | None:
    """Return the saved raw reply, or None when the element holds no string."""

    return raw if isinstance(raw, str) else None


def _request_evidence(request: Any) -> dict[str, Any] | None:
    """Return the judge request's evidence, or None without a request object."""

    if not isinstance(request, dict):
        return None
    evidence = request.get("evidence")
    return evidence if isinstance(evidence, dict) else None


def _lines(path: Path) -> Iterator[str]:
    """Yield the file's lines; a line that is only whitespace is skipped."""

    with path.open(encoding="utf-8") as handle:
        for line in handle:
            if line.strip():
                yield line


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
