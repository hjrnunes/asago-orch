"""Fold each item's rows into one verdict and compare it with the recorded one."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from typing import Any

from asago_orch.rejudge.parse import invalid_response, is_fenced, parse_verdict
from asago_orch.rejudge.shape import (
    CONTRADICTED,
    DELIVERY_GUARD,
    EXPLANATIONS,
    NO_REPLY,
    NOT_COMPARABLE,
    REPLY_FENCED,
    SUPPORTED,
    UNEXPLAINED,
    UNPARSEABLE_REPLY,
    UNREADABLE_REQUEST,
    UNRESOLVED,
    Exchange,
    Item,
    RunData,
    VerdictRow,
    item_verdict,
)


@dataclass(frozen=True)
class RowResult:
    """One exchange re-parsed, or counted as one of the row kinds."""

    exchange: Exchange
    original: str | None
    original_reason: str | None
    fenced: bool
    counted: str | None


@dataclass(frozen=True)
class ItemResult:
    """One item's rows folded into a verdict and compared with its receipt."""

    item: Item
    rows: tuple[RowResult, ...]
    verdict: str | None
    comparable: bool
    equal: bool
    explanation: str | None


@dataclass(frozen=True)
class Comparison:
    """Every item of every run, with the counts the agreement report states."""

    runs: tuple[RunData, ...]
    items: tuple[ItemResult, ...]

    def entries(self) -> list[tuple[ItemResult, RowResult]]:
        """Return every row with its item, in the order the report writes them."""

        return [(item, row) for item in self.items for row in item.rows]

    def rows(self) -> list[RowResult]:
        return [row for _item, row in self.entries()]

    def counts(self) -> dict[str, Any]:
        rows = self.rows()
        explanations = {name: 0 for name in EXPLANATIONS}
        for item in self.items:
            if item.explanation in explanations:
                explanations[item.explanation] += len(item.rows)
        return {
            "runs": len(self.runs),
            "rows": len(rows),
            "items": len(self.items),
            "comparable": sum(1 for item in self.items if item.comparable),
            "equal": sum(1 for item in self.items if item.equal),
            "different": sum(
                1 for item in self.items if item.comparable and not item.equal
            ),
            "rows_by_explanation": explanations,
            "unexplained": sum(
                len(item.rows) for item in self.items if item.explanation == UNEXPLAINED
            ),
            "no_reply": sum(1 for row in rows if row.counted == NO_REPLY),
            "unreadable_request": sum(
                1 for row in rows if row.counted == UNREADABLE_REQUEST
            ),
            NOT_COMPARABLE: sum(1 for item in self.items if not item.comparable),
        }

    def records(self) -> list[dict[str, Any]]:
        """Return one ``verdicts.jsonl`` document per exchange."""

        return [
            VerdictRow(
                run_id=item.item.run_id,
                tool=item.item.tool,
                scenario=item.item.scenario,
                sequence=row.exchange.sequence,
                key=row.exchange.key,
                original_model=row.exchange.model,
                original=row.original,
                original_reason=row.original_reason,
                reply_fenced=row.fenced,
                receipt_outcome=item.item.receipt_outcome,
                receipt_verdict=item.item.receipt_verdict,
                receipt_judge_verdict=item.item.receipt_judge_verdict,
                item_verdict_reparsed=item.verdict,
                explanation=item.explanation,
            ).record()
            for item in self.items
            for row in item.rows
        ]


def compare_runs(runs: Iterable[RunData]) -> Comparison:
    """Return every item's re-parsed verdict and how it compares with its receipt."""

    ordered = tuple(runs)
    items = tuple(_compare_item(item) for run in ordered for item in run.items)
    return Comparison(runs=ordered, items=items)


def _compare_item(item: Item) -> ItemResult:
    rows = tuple(_row_result(item, exchange) for exchange in item.exchanges)
    verdict = item_verdict(row.original for row in rows)
    comparable = item.receipt_verdict is not None and verdict is not None
    equal = comparable and item.receipt_verdict == verdict
    explanation = None
    if comparable and not equal:
        explanation = _explain(item.tool, item.receipt_verdict, verdict, rows)
    return ItemResult(
        item=item,
        rows=rows,
        verdict=verdict,
        comparable=comparable,
        equal=equal,
        explanation=explanation,
    )


def _row_result(item: Item, exchange: Exchange) -> RowResult:
    reply = exchange.reply
    fenced = is_fenced(reply) if reply is not None else False
    if exchange.no_reply:
        return RowResult(exchange, None, None, fenced, NO_REPLY)
    if exchange.evidence is None:
        return RowResult(exchange, None, None, fenced, UNREADABLE_REQUEST)
    verdict, reason = parse_verdict(item.tool, reply, exchange.evidence)
    return RowResult(exchange, verdict, reason, fenced, None)


def _explain(
    tool: str,
    recorded: str | None,
    verdict: str | None,
    rows: tuple[RowResult, ...],
) -> str:
    """Return the first explanation that applies to a differing item.

    A fenced row explains a difference on a MiDojo item first, because that
    route did not read fences when such a run was saved. Otherwise the guard
    comes next, and then a fenced row on any route, so a Garak item whose
    guard turned a decided reply into an inconclusive receipt keeps that
    explanation even when its reply is fenced.
    """

    if tool == "midojo" and any(row.fenced for row in rows):
        return REPLY_FENCED
    if recorded == UNRESOLVED and verdict in (SUPPORTED, CONTRADICTED):
        return DELIVERY_GUARD
    if any(row.fenced for row in rows):
        return REPLY_FENCED
    if any(invalid_response(row.original_reason) for row in rows):
        return UNPARSEABLE_REPLY
    return UNEXPLAINED
