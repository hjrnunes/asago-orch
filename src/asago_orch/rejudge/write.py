"""Write the re-judge documents beside each other."""

from __future__ import annotations

import json
from collections.abc import Iterable, Sequence
from pathlib import Path
from typing import Any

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
    RejudgeError,
)

READING_RULE = (
    "An item's re-parsed verdict is the mission's reading of the item: "
    "supported when any of the item's exchange rows re-parses as supported, "
    "unresolved when none is supported and any row is unresolved, and "
    "contradicted otherwise. An item judged per turn has one row per turn and "
    "one receipt verdict, so its rows are folded into that one verdict before "
    "the comparison. This is the mission's reading, not a rule of either tool."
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
) -> dict[str, Any]:
    """Write the five documents to ``out_dir`` and return the summary.

    The output directory must not exist or must be empty. Every run is only
    read: nothing is written inside a source run.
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
    summary = {
        "schema": SUMMARY_SCHEMA,
        "offline": offline,
        "run_ids": run_ids,
        "out": str(out),
        **counts,
    }
    documents = {
        "manifest.json": _json(manifest),
        "verdicts.jsonl": _jsonl(comparison.records()),
        "agreement.json": _json(agreement),
        "report.md": _report(comparison, agreement, offline=offline),
        "summary.json": _json(summary),
    }
    out.mkdir(parents=True, exist_ok=True)
    for name, text in documents.items():
        (out / name).write_text(text, encoding="utf-8")
    return summary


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


def _report(comparison: Comparison, agreement: dict[str, Any], *, offline: bool) -> str:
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
                (name, counts["rows_by_explanation"][name], EXPLANATION_MEANINGS[name])
                for name in EXPLANATIONS
            ]
            + [(UNEXPLAINED, counts["unexplained"], EXPLANATION_MEANINGS[UNEXPLAINED])],
        ),
        "",
        "## Differences",
        "",
    ]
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
