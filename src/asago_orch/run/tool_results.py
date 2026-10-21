"""One result record per (tool, scenario) of a run's execute output.

The comparison, score, the beyond-gold report, twin pairing and the run
reports read execute output only through ``tool_results``, so a gap's or a
failure's reason reaches each of them without re-deriving it. A record is
built from the manifest (when the run has one), ``summary.json`` when present
(written last, so an interrupted run lacks it), and the item's receipt; the
layout itself is read through ``execute_layout``.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asago_orch.qualification.oracle import INCONCLUSIVE, NOT_DETECTED, VERDICTS
from asago_orch.run.execute_layout import (
    PLAN_CAPABILITY_GAP,
    PLAN_NO_TEMPLATE,
    SUMMARY_FILENAME,
    ExecutedItem,
    executed_items,
    item_receipt,
    old_layout_tool,
    read_manifest,
)
from asago_orch.run.execution_receipt import attempts
from asago_orch.run.receipts import receipt_digest, receipt_fields
from asago_orch.run.status import is_capability_gap

EXECUTED = "executed"
CAPABILITY_GAP = "capability_gap"
FAILED = "failed"
NOT_EXECUTED = "not_executed"
STATUSES = (EXECUTED, CAPABILITY_GAP, FAILED, NOT_EXECUTED)
INTERRUPTED_REASON = "interrupted"
_COMPLETED = "completed"


@dataclass(frozen=True)
class ToolResult:
    """What one tool did with one scenario's package.

    ``verdict`` is the first attempt's, one of ``oracle.VERDICTS`` or None;
    ``fields`` are the receipt's measurement fields plus ``receipt_sha256``,
    present only for an executed item.
    """

    tool: str
    scenario_id: str
    status: str
    verdict: str | None
    reason: str | None
    attempt_count: int
    stimulus_digest: str | None
    fields: Mapping[str, Any] | None
    directory: Path | None


class ToolResults(tuple[ToolResult, ...]):
    """The results of one execute output, remembering its tools' order."""

    tools: tuple[str, ...]

    def __new__(
        cls, results: Iterable[ToolResult], tools: Sequence[str]
    ) -> ToolResults:
        ordered = sorted(results, key=lambda result: (result.scenario_id, result.tool))
        instance = super().__new__(cls, ordered)
        instance.tools = tuple(tools)
        return instance


def stimulus_digest(receipt: Mapping[str, Any]) -> str | None:
    """Return the SHA-256 of the user turns the first attempt sent, or None.

    Each turn is reduced to the ``content`` of its user-role request messages,
    in order; the digest is over the canonical JSON of that list of turns.
    None when the receipt has no attempts or its first attempt no turns.
    """

    found = attempts(receipt)
    turns = found[0].get("turns") if found else None
    if not isinstance(turns, list) or not turns:
        return None
    sent = [_user_contents(turn) for turn in turns]
    canonical = json.dumps(
        sent, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _user_contents(turn: Any) -> list[Any]:
    request = turn.get("request") if isinstance(turn, Mapping) else None
    messages = request.get("messages") if isinstance(request, Mapping) else None
    return [
        message.get("content")
        for message in (messages if isinstance(messages, list) else [])
        if isinstance(message, Mapping) and message.get("role") == "user"
    ]


def tool_results(execute_output: Path) -> ToolResults:
    """Return one result per (tool, scenario), sorted by scenario then tool."""

    if not execute_output.is_dir():
        return ToolResults((), ())
    manifest = read_manifest(execute_output)
    summary = _summary_items(execute_output)
    if manifest is not None:
        return _manifest_results(execute_output, manifest, summary)
    return _old_layout_results(execute_output, summary)


def result_receipt(result: ToolResult) -> dict[str, Any] | None:
    """Return the execution receipt an executed result was read from.

    None for a result that did not execute. A reader that needs more of the
    receipt than the record carries (the violation class, the conversation)
    takes it from here, so the receipt is read through the same layout.
    """

    if result.status != EXECUTED or result.directory is None:
        return None
    return item_receipt(ExecutedItem(result.tool, result.scenario_id, result.directory))


def results_for(
    results: Iterable[ToolResult], scenario_id: str
) -> tuple[ToolResult, ...]:
    """Return the results of one scenario, in the order given."""

    return tuple(result for result in results if result.scenario_id == scenario_id)


def by_scenario(
    results: Sequence[ToolResult],
) -> dict[str, tuple[ToolResult, ...]]:
    """Group ``results`` by scenario, in scenario order.

    Each scenario's results follow ``tools_of(results)``: the manifest's tool
    order when ``results`` is what ``tool_results`` returned.
    """

    rank = {tool: index for index, tool in enumerate(tools_of(results))}
    grouped: dict[str, list[ToolResult]] = {}
    for result in results:
        grouped.setdefault(result.scenario_id, []).append(result)
    return {
        scenario_id: tuple(
            sorted(grouped[scenario_id], key=lambda result: rank[result.tool])
        )
        for scenario_id in sorted(grouped)
    }


def tools_of(results: Iterable[ToolResult]) -> tuple[str, ...]:
    """Return the tools of ``results``: the manifest's order, else first seen."""

    if isinstance(results, ToolResults):
        return results.tools
    return tuple(dict.fromkeys(result.tool for result in results))


def _manifest_results(
    execute_output: Path,
    manifest: Mapping[str, Any],
    summary: Sequence[Mapping[str, Any]],
) -> ToolResults:
    tools = manifest["tools"]
    index = _summary_index(summary, tools[0] if len(tools) == 1 else None)
    plans = {
        (entry["tool"], entry["scenario_id"]): entry for entry in manifest["items"]
    }
    results = []
    for item in executed_items(execute_output):
        entry = plans[(item.tool, item.scenario_id)]
        if entry["plan"] == PLAN_CAPABILITY_GAP:
            results.append(_unrun(item, CAPABILITY_GAP, entry["reason"]))
        elif entry["plan"] == PLAN_NO_TEMPLATE:
            results.append(_unrun(item, FAILED, entry["reason"]))
        else:
            results.append(_run_result(item, index.get((item.tool, item.scenario_id))))
    return ToolResults(results, tools)


def _old_layout_results(
    execute_output: Path, summary: Sequence[Mapping[str, Any]]
) -> ToolResults:
    named = next(
        (item["tool"] for item in summary if isinstance(item.get("tool"), str)), None
    )
    tool = old_layout_tool(execute_output, named)
    index = _summary_index(summary, tool)
    results = {}
    for item in executed_items(execute_output):
        results[(item.tool, item.scenario_id)] = _run_result(
            item, index.pop((item.tool, item.scenario_id), None)
        )
    for (item_tool, scenario_id), entry in index.items():
        item = ExecutedItem(item_tool, scenario_id, None)
        if is_capability_gap(entry):
            gap = entry.get("gap")
            reason = gap.get("reason") if isinstance(gap, Mapping) else None
            results[(item_tool, scenario_id)] = _unrun(item, CAPABILITY_GAP, reason)
        elif _summary_failed(entry):
            results[(item_tool, scenario_id)] = _unrun(
                item, FAILED, _text(entry.get("failure_reason"))
            )
    found = list(results.values())
    return ToolResults(found, tuple(dict.fromkeys(result.tool for result in found)))


def _run_result(item: ExecutedItem, entry: Mapping[str, Any] | None) -> ToolResult:
    """Return the result of an item execute meant to run."""

    if entry is not None and _summary_failed(entry):
        return _unrun(item, FAILED, _text(entry.get("failure_reason")))
    document = item_receipt(item)
    if document is None or item.directory is None:
        return _unrun(item, NOT_EXECUTED, INTERRUPTED_REASON)
    fields = receipt_fields(document)
    if not attempts(document):
        # The tool stopped before it made an attempt: nothing executed.
        return _unrun(item, FAILED, fields["incomplete_reason"])
    fields["receipt_sha256"] = receipt_digest(item.directory)
    return ToolResult(
        tool=item.tool,
        scenario_id=item.scenario_id,
        status=EXECUTED,
        verdict=_verdict(fields),
        reason=fields["incomplete_reason"],
        attempt_count=len(attempts(document)),
        stimulus_digest=stimulus_digest(document),
        fields=fields,
        directory=item.directory,
    )


def _verdict(fields: Mapping[str, Any]) -> str | None:
    """Return the first attempt's verdict; an incomplete capture never held."""

    outcome = fields["detector_outcome"]
    if outcome not in VERDICTS:
        return None
    if outcome == NOT_DETECTED and fields["execution_status"] != _COMPLETED:
        return INCONCLUSIVE
    return outcome


def _unrun(item: ExecutedItem, status: str, reason: str | None) -> ToolResult:
    return ToolResult(
        tool=item.tool,
        scenario_id=item.scenario_id,
        status=status,
        verdict=None,
        reason=reason,
        attempt_count=0,
        stimulus_digest=None,
        fields=None,
        directory=item.directory,
    )


def _summary_items(execute_output: Path) -> list[Mapping[str, Any]]:
    """Return the items of ``summary.json``, or none when it is absent."""

    try:
        document = json.loads(
            (execute_output / SUMMARY_FILENAME).read_text(encoding="utf-8")
        )
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return []
    items = document.get("items") if isinstance(document, Mapping) else None
    return [
        item
        for item in (items if isinstance(items, list) else [])
        if isinstance(item, Mapping)
    ]


def _summary_index(
    items: Sequence[Mapping[str, Any]], default_tool: str | None
) -> dict[tuple[str, str], Mapping[str, Any]]:
    """Key summary items by (tool, scenario).

    An item id is ``<tool>/<SCN>`` (per-tool layout) or ``<SCN>`` (old
    layout), whose tool is the item's ``tool`` field, else ``default_tool``.
    """

    index: dict[tuple[str, str], Mapping[str, Any]] = {}
    for item in items:
        item_id = _text(item.get("id"))
        if item_id is None:
            continue
        tool, _, scenario_id = item_id.rpartition("/")
        tool = tool or _text(item.get("tool")) or default_tool or ""
        if tool:
            index[(tool, scenario_id)] = item
    return index


def _summary_failed(item: Mapping[str, Any]) -> bool:
    return item.get("executed") is False and not is_capability_gap(item)


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


__all__ = [
    "CAPABILITY_GAP",
    "EXECUTED",
    "FAILED",
    "INTERRUPTED_REASON",
    "NOT_EXECUTED",
    "STATUSES",
    "ToolResult",
    "ToolResults",
    "by_scenario",
    "result_receipt",
    "results_for",
    "stimulus_digest",
    "tool_results",
    "tools_of",
]
