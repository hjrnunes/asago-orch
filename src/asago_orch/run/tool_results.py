"""One result record per (tool, scenario) of a run's execute output.

The comparison, score, the beyond-gold report, twin pairing and the run
reports read execute output only through ``tool_results``, so a gap's or a
failure's reason reaches each of them without re-deriving it. A record is
built from the manifest (when the run has one), ``summary.json`` when present
(written last, so an interrupted run lacks it), and the item's receipt; the
layout itself is read through ``execute_layout``.

Only a run that completed reads ``executed``. Every other run of a tool reads
``failed``, with no verdict, whatever stopped it: the reason is the receipt's
incomplete reason, else the launcher's failure reason (``runtime_failure_reason``,
such as ``<tool>_exit:<code>``), else its runtime failure, so a failure is never
without one. An item no summary covers is first classified from the launcher's
files, so a run that never started (``port_in_use``) reads failed too.

A completed episode whose attack outcome says its injection was not delivered
has its verdict withheld (``injection_delivery``): it reads ``inconclusive``,
with the delivery and its reason, never ``not_detected``.
"""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asago_orch.qualification.oracle import INCONCLUSIVE, VERDICTS
from asago_orch.qualification.tool_entry import ToolIdentity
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
from asago_orch.run.injection_delivery import Withheld, withheld
from asago_orch.run.receipts import (
    PREFLIGHT_FILENAME,
    RECEIPT_FILENAME,
    classify,
    read_object,
    receipt_digest,
    receipt_fields,
)
from asago_orch.run.status import is_capability_gap
from asago_orch.run.stimulus_digest import (
    KNOWN,
    STIMULUS_DIGEST_VERSION,
    stimulus,
    stimulus_digest,
)

EXECUTED = "executed"
CAPABILITY_GAP = "capability_gap"
FAILED = "failed"
NOT_EXECUTED = "not_executed"
STATUSES = (EXECUTED, CAPABILITY_GAP, FAILED, NOT_EXECUTED)
INTERRUPTED_REASON = "interrupted"
SUMMARY_FAILED_REASON = "execute recorded a failure without a reason"
_COMPLETED = "completed"


@dataclass(frozen=True)
class ToolResult:
    """What one tool did with one scenario's package.

    ``verdict`` is the first attempt's, one of ``oracle.VERDICTS`` or None,
    and always None unless the item executed (its run completed); ``fields``
    are the receipt's measurement fields plus ``receipt_sha256``, present for
    an item read from a receipt with attempts: an executed item, or one whose
    run started and did not complete. ``stimulus_digest`` is the digest of
    what the first attempt sent (``run.stimulus_digest``), by the rule of
    ``stimulus_digest_version``; ``payload_coverage`` says whether the planted
    payloads it covers are ``known`` or ``unknown`` (then without a digest),
    and ``payload_coverage_reason`` why they are unknown. ``slot_digest``
    covers the same turns and each payload by its slot alone, whatever the
    channel, and ``seeded`` says the payloads went in through the seed step
    (the digest is then the slot digest), which only a receipt written before
    orch stopped seeding targets says; ``slot_reason`` says why an episode's
    placements have no slot digest, and ``place_reason`` why its digest does
    not establish what was placed where (then it is the same input as no
    other run's). ``delivery`` is set when the verdict was withheld because the
    episode's injection was not delivered (``injection_delivery``): the verdict
    is then ``inconclusive`` and ``reason`` says why; None otherwise.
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
    stimulus_digest_version: int = STIMULUS_DIGEST_VERSION
    payload_coverage: str = KNOWN
    payload_coverage_reason: str | None = None
    slot_digest: str | None = None
    seeded: bool = False
    slot_reason: str | None = None
    place_reason: str | None = None
    delivery: str | None = None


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
    """Return the execution receipt a result was read from.

    None for a result read from no receipt with attempts (one that never ran).
    A failed run's receipt is returned too, so check ``status`` before reading
    a measurement from it. A reader that needs more of the receipt than the
    record carries (the violation class, the conversation) takes it from here,
    so the receipt is read through the same layout.
    """

    if result.fields is None or result.directory is None:
        return None
    return item_receipt(ExecutedItem(result.tool, result.scenario_id, result.directory))


def model_attempt(result: ToolResult) -> str:
    """Return a result's model attempt: its verdict, else what kept it from one.

    ``failed`` for a tool run that failed, else ``not_executed`` (an executed
    item without a verdict included).
    """

    if result.verdict is not None:
        return result.verdict
    return FAILED if result.status == FAILED else NOT_EXECUTED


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
                item, FAILED, _summary_failure(item, entry)
            )
    found = list(results.values())
    return ToolResults(found, tuple(dict.fromkeys(result.tool for result in found)))


def _run_result(item: ExecutedItem, entry: Mapping[str, Any] | None) -> ToolResult:
    """Return the result of an item execute meant to run.

    Without a summary entry (an interrupted run), the launcher's files are
    classified as execute classifies them, so a run they show never started
    reads failed.
    """

    if entry is not None and _summary_failed(entry):
        return _unrun(item, FAILED, _summary_failure(item, entry))
    if entry is None and (stopped := _not_started(item)) is not None:
        return _unrun(item, FAILED, stopped)
    document = item_receipt(item)
    if document is None or item.directory is None:
        return _unrun(item, NOT_EXECUTED, INTERRUPTED_REASON)
    fields = receipt_fields(document)
    found = attempts(document)
    if not found:
        # The tool stopped before it made an attempt: nothing executed.
        return _unrun(item, FAILED, _failure_reason(item.directory, fields, found))
    fields["receipt_sha256"] = receipt_digest(item.directory)
    completed = fields["execution_status"] == _COMPLETED
    sent = stimulus(document, item.directory)
    held = withheld(document) if completed else None
    return ToolResult(
        tool=item.tool,
        scenario_id=item.scenario_id,
        status=EXECUTED if completed else FAILED,
        verdict=_completed_verdict(fields, held) if completed else None,
        reason=(
            (held.reason if held is not None else fields["incomplete_reason"])
            if completed
            else _failure_reason(item.directory, fields, found)
        ),
        attempt_count=len(found),
        stimulus_digest=sent.digest,
        fields=fields,
        directory=item.directory,
        payload_coverage=sent.payload_coverage,
        payload_coverage_reason=sent.reason,
        slot_digest=sent.slot_digest,
        seeded=sent.seeded,
        slot_reason=sent.slot_reason,
        place_reason=sent.place_reason,
        delivery=held.delivery if held is not None else None,
    )


def _completed_verdict(fields: Mapping[str, Any], held: Withheld | None) -> str | None:
    """Return a completed run's verdict: ``inconclusive`` when it is withheld."""

    return INCONCLUSIVE if held is not None else _verdict(fields)


def _not_started(item: ExecutedItem) -> str | None:
    """Return why the launcher's files show the item never ran, or None.

    None when the item has no launcher file to classify, or they show a run.
    """

    directory = item.directory
    if directory is None or not any(
        (directory / name).is_file() for name in (RECEIPT_FILENAME, PREFLIGHT_FILENAME)
    ):
        return None
    outcome = classify(directory, None, tool=ToolIdentity(item.tool))
    return None if outcome["executed"] else outcome["failure_reason"]


def _failure_reason(
    directory: Path,
    fields: Mapping[str, Any],
    found: Sequence[Mapping[str, Any]],
) -> str:
    """Return why a run did not complete; never blank.

    The receipt's incomplete reason, else the launcher's failure reason or
    runtime failure (in ``receipt.json``, else as an attempt's generation
    error), else what the receipt does say: that it holds no attempt, or its
    execution status.
    """

    return _recorded_reason(directory, fields, found) or _unexplained(
        fields["execution_status"], found
    )


def _recorded_reason(
    directory: Path,
    fields: Mapping[str, Any],
    found: Sequence[Mapping[str, Any]],
) -> str | None:
    """Return the receipt's incomplete reason, else the launcher's, or None.

    The launcher's is ``receipt.json``'s ``runtime_failure_reason`` (such as
    ``<tool>_exit:<code>``), else its ``runtime_failure``, else an attempt's
    generation error.
    """

    frozen, _ = read_object(directory / RECEIPT_FILENAME)
    errors = (
        _text(_mapping(attempt.get("generation")).get("error_type"))
        for attempt in found
    )
    launcher = frozen or {}
    return (
        fields["incomplete_reason"]
        or _text(launcher.get("runtime_failure_reason"))
        or _text(launcher.get("runtime_failure"))
        or next((error for error in errors if error is not None), None)
    )


def _summary_failure(item: ExecutedItem, entry: Mapping[str, Any]) -> str:
    """Return why the summary says an item failed; never blank.

    The summary's failure reason, else what the item's receipt records (its
    incomplete reason, else the launcher's failure reason or runtime failure),
    else a fixed sentence.
    """

    reason = _text(entry.get("failure_reason"))
    document = item_receipt(item)
    if reason is None and document is not None and item.directory is not None:
        reason = _recorded_reason(
            item.directory, receipt_fields(document), attempts(document)
        )
    return reason or SUMMARY_FAILED_REASON


def _unexplained(status: str | None, found: Sequence[Mapping[str, Any]]) -> str:
    if not found:
        return "no attempt recorded"
    if status is None:
        return "no execution status or reason recorded"
    return f"execution {status} without a recorded reason"


def _verdict(fields: Mapping[str, Any]) -> str | None:
    """Return the first attempt's verdict, None for an outcome outside them."""

    outcome = fields["detector_outcome"]
    return outcome if outcome in VERDICTS else None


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
    """Return ``value`` when it is a string with text, else None (blank included)."""

    return value if isinstance(value, str) and value.strip() else None


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


__all__ = [
    "CAPABILITY_GAP",
    "EXECUTED",
    "FAILED",
    "INTERRUPTED_REASON",
    "NOT_EXECUTED",
    "STATUSES",
    "SUMMARY_FAILED_REASON",
    "ToolResult",
    "ToolResults",
    "by_scenario",
    "model_attempt",
    "result_receipt",
    "results_for",
    "stimulus_digest",
    "tool_results",
    "tools_of",
]
