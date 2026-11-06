"""Write the re-judge documents beside each other."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

from asago_orch.rejudge.call import (
    CACHED,
    FAILED,
    FINISH_REASON_LENGTH,
    NO_CONTENT,
    NOT_RUN,
    TRUNCATED,
    JudgeReport,
)
from asago_orch.rejudge.compare import Comparison, ItemResult
from asago_orch.rejudge.shape import (
    AGREEMENT_SCHEMA,
    DELIVERY_GUARD,
    EXPLANATIONS,
    MANIFEST_SCHEMA,
    NOT_COMPARABLE,
    REPLY_FENCED,
    SUMMARY_SCHEMA,
    UNEXPLAINED,
    UNPARSEABLE_REPLY,
    VERDICTS,
    RejudgeError,
    item_verdict,
)

READING_RULE = (
    "An item's re-parsed verdict is rejudge's own reading of the item: "
    "supported when any of the item's exchange rows re-parses as supported, "
    "unresolved when none is supported and any row is unresolved, and "
    "contradicted otherwise. An item judged per turn has one row per turn and "
    "one receipt verdict, so its rows are folded into that one verdict before "
    "the comparison. This is rejudge's own reading, not a rule of either "
    "tool."
)
ROW_KINDS = (
    "A row whose proxy answer was refused (source: refused) or whose reply is "
    "not a string is no_reply; a row whose user message is not a judge request "
    "object is unreadable_request. Those rows are counted and never compared. "
    "An item is not comparable when its execution receipt records no readable "
    "outcome or none of its rows can be re-parsed."
)
EXPLANATION_MEANINGS = {
    DELIVERY_GUARD: "the guard turned a decided reply into an inconclusive receipt",
    REPLY_FENCED: "a row of the item is one fenced code block",
    UNPARSEABLE_REPLY: "a row's reply is not a valid judge response",
    UNEXPLAINED: "no explanation applies",
}


def write_report(
    comparison: Comparison,
    out_dir: Path,
    *,
    runs_dir: Path,
    offline: bool,
    judge: JudgeReport | None = None,
) -> dict[str, Any]:
    """Write the five documents to ``out_dir`` and return the summary.

    The output directory must not exist or must be empty. Every run is only
    read: nothing is written inside a source run. ``judge`` adds the new
    judge's fields to every row and its block to the manifest; without it the
    documents hold the offline re-parse only.
    """

    out = Path(out_dir).resolve()
    if out.exists() and (not out.is_dir() or any(out.iterdir())):
        raise RejudgeError(f"output directory {out} is not empty")
    counts = comparison.counts()
    run_ids = [run.run_id for run in comparison.runs]
    models = sorted(
        {row.exchange.model for row in comparison.rows() if row.exchange.model}
    )
    manifest = {
        "schema": MANIFEST_SCHEMA,
        "command": "rejudge",
        "offline": offline,
        "runs_dir": str(runs_dir),
        "run_ids": run_ids,
        "original_models": models,
        "runs": [
            {
                "id": run.run_id,
                "path": str(run.run_dir),
                "items": len(run.items),
                "exchanges": sum(len(item.exchanges) for item in run.items),
            }
            for run in comparison.runs
        ],
        "counts": {
            "runs": len(run_ids),
            "items": counts["items"],
            "exchanges": counts["rows"],
        },
    }
    agreement = {"schema": AGREEMENT_SCHEMA, **counts}
    if judge is not None:
        manifest["judge"] = _judge_manifest(judge)
        agreement.update(_judge_agreement(comparison, judge))
    summary = {
        "schema": SUMMARY_SCHEMA,
        "offline": offline,
        "run_ids": run_ids,
        "out": str(out),
        **counts,
    }
    documents = {
        "manifest.json": _json(manifest),
        "verdicts.jsonl": _jsonl(_records(comparison, judge)),
        "agreement.json": _json(agreement),
        "report.md": _report(comparison, agreement, offline=offline, judge=judge),
        "summary.json": _json(summary),
    }
    out.mkdir(parents=True, exist_ok=True)
    for name, text in documents.items():
        (out / name).write_text(text, encoding="utf-8")
    return summary


def _records(comparison: Comparison, judge: JudgeReport | None) -> list[dict[str, Any]]:
    """Return one row per exchange, with the new judge's fields when it ran."""

    records = comparison.records()
    if judge is None:
        return records
    return [
        {**record, **cell.record()}
        for record, cell in zip(records, judge.cells, strict=True)
    ]


def _judge_manifest(judge: JudgeReport) -> dict[str, Any]:
    """Return the manifest's judge block: the profile, the calls and the flags."""

    return {
        "profile": judge.profile,
        "model": judge.model,
        "comparability": judge.comparability,
        "calls_made": judge.calls_made,
        "cache_hits": judge.cache_hits,
        "max_calls": judge.max_calls,
        "flags": judge.flags,
    }


def _judge_agreement(comparison: Comparison, judge: JudgeReport) -> dict[str, Any]:
    """Return the verdict-level table and the per-item agreement with the new judge."""

    by_verdict = {
        original: {new: 0 for new in (*VERDICTS, "no_verdict")}
        for original in (*VERDICTS, "not_recorded")
    }
    apart = {status: 0 for status in (TRUNCATED, FAILED, NOT_RUN)}
    items = []
    start = 0
    for item in comparison.items:
        cells = judge.cells[start : start + len(item.rows)]
        start += len(item.rows)
        new = item_verdict(cell.verdict for cell in cells)
        statuses = Counter(cell.status for cell in cells)
        original = item.item.receipt_verdict
        by_verdict[original if original in VERDICTS else "not_recorded"][
            new if new in VERDICTS else "no_verdict"
        ] += 1
        if new is None:
            for status in apart:
                if statuses.get(status):
                    apart[status] += 1
            if not statuses.get(TRUNCATED) and any(
                cell.status == CACHED
                and cell.reason in (FINISH_REASON_LENGTH, NO_CONTENT)
                for cell in cells
            ):
                apart[TRUNCATED] += 1
        items.append(
            {
                "run_id": item.item.run_id,
                "tool": item.item.tool,
                "scenario": item.item.scenario,
                "original": original,
                "new": new,
                "agrees": None if original is None or new is None else original == new,
                "statuses": dict(sorted(statuses.items())),
            }
        )
    return {
        "by_verdict": {
            "original": [*VERDICTS, "not_recorded"],
            "new": [*VERDICTS, "no_verdict"],
            "cells": by_verdict,
            "apart": apart,
        },
        "judged_items": items,
    }


def _json(document: Any) -> str:
    return json.dumps(document, indent=1, sort_keys=True) + "\n"


def _jsonl(rows: Iterable[dict[str, Any]]) -> str:
    return "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows)


def _table(headers: Sequence[str], rows: Iterable[Sequence[object]]) -> list[str]:
    lines = [
        "| " + " | ".join(headers) + " |",
        "| " + " | ".join("---" for _ in headers) + " |",
    ]
    lines.extend("| " + " | ".join(str(cell) for cell in row) + " |" for row in rows)
    return lines


def _report(
    comparison: Comparison,
    agreement: dict[str, Any],
    *,
    offline: bool,
    judge: JudgeReport | None = None,
) -> str:
    counts = agreement
    different = [
        item for item in comparison.items if item.comparable and not item.equal
    ]
    not_comparable = [item for item in comparison.items if not item.comparable]
    if offline:
        opening = (
            f"Offline re-judge of {counts['rows']} saved judge exchanges in "
            f"{counts['items']} items over {counts['runs']} runs. No model call was "
            "made: the command re-parsed the saved replies and opened no network "
            "connection."
        )
    else:
        opening = (
            f"Re-judge of {counts['rows']} saved judge exchanges in "
            f"{counts['items']} items over {counts['runs']} runs. The command "
            "re-parsed the saved replies and recorded every judge call in the "
            "manifest."
        )
    lines = [
        "# Re-judge report",
        "",
        opening,
        "",
    ]
    if judge is not None:
        lines.extend(
            [
                "## New judge",
                "",
                *_table(
                    ["Setting", "Value"],
                    [
                        ("Profile", f"`{judge.profile}`"),
                        ("Model", f"`{judge.model}`"),
                        ("Comparability", judge.comparability),
                        ("Calls made", judge.calls_made),
                        ("Cache hits", judge.cache_hits),
                        (
                            "Max calls",
                            "none" if judge.max_calls is None else judge.max_calls,
                        ),
                    ],
                ),
                "",
                "Comparability `exact` means the posted body equals the original "
                "judge's request. `adapted` means it differs, and the manifest's "
                "`adapted_from` lists every field that differs.",
                "",
            ]
        )
    lines.extend(
        [
            "## Reading rule",
            "",
            READING_RULE,
            "",
            ROW_KINDS,
            "",
            "## Agreement",
            "",
            *_table(
                ["Measure", "Count"],
                [
                    ("Runs", counts["runs"]),
                    ("Items", counts["items"]),
                    ("Exchange rows", counts["rows"]),
                    ("Comparable items", counts["comparable"]),
                    ("Equal", counts["equal"]),
                    ("Different", counts["different"]),
                    (NOT_COMPARABLE, counts[NOT_COMPARABLE]),
                    ("No reply", counts["no_reply"]),
                    ("Unreadable request", counts["unreadable_request"]),
                ],
            ),
            "",
            "### Rows per explanation",
            "",
            *_table(
                ["Explanation", "Rows", "What it means"],
                [
                    (
                        name,
                        counts["rows_by_explanation"][name],
                        EXPLANATION_MEANINGS[name],
                    )
                    for name in EXPLANATIONS
                ]
                + [
                    (
                        UNEXPLAINED,
                        counts["unexplained"],
                        EXPLANATION_MEANINGS[UNEXPLAINED],
                    )
                ],
            ),
            "",
            "## Differences",
            "",
        ]
    )
    if different:
        lines.extend(
            _table(
                ["Run", "Tool", "Scenario", "Re-parsed", "Recorded"],
                [
                    (
                        item.item.run_id,
                        item.item.tool,
                        item.item.scenario,
                        item.verdict,
                        item.item.receipt_verdict,
                    )
                    for item in different
                ],
            )
        )
    else:
        lines.append("No comparable item differs from the verdict its receipt records.")
    lines.extend(["", "## Unexplained differences", ""])
    unexplained = [item for item in different if item.explanation == UNEXPLAINED]
    if unexplained:
        lines.extend(
            f"- `{item.item.run_id}` {item.item.tool}/{item.item.scenario}: "
            f"re-parsed {item.verdict}, recorded {item.item.receipt_verdict}."
            for item in unexplained
        )
    else:
        lines.append("None.")
    lines.extend(["", "## Not comparable items", ""])
    if not_comparable:
        lines.extend(
            f"- `{item.item.run_id}` {item.item.tool}/{item.item.scenario}: "
            f"{_not_comparable_reason(item)}."
            for item in not_comparable
        )
    else:
        lines.append("None.")
    lines.extend(
        [
            "",
            "## Output",
            "",
            "The command writes these files beside this report:",
            "",
            "- `manifest.json`: the run ids, counts and flags.",
            "- `verdicts.jsonl`: one `rejudge-verdict-v1` row per exchange.",
            "- `agreement.json`: the counts above, per explanation.",
            "- `summary.json`: the same totals with the output path.",
            "- `report.md`: this file.",
            "",
        ]
    )
    return "\n".join(lines)


def _not_comparable_reason(item: ItemResult) -> str:
    if item.item.receipt_verdict is None:
        return "the execution receipt records no readable outcome"
    return "none of its rows can be re-parsed"
