"""Write the beyond-gold report for a set of scored runs."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

from asago_orch.beyond_gold.errors import ReportError
from asago_orch.beyond_gold.execution import execution_row, summarize_groups
from asago_orch.beyond_gold.grouping import group_rows, reading_digest
from asago_orch.beyond_gold.inventory import load_inventory
from asago_orch.beyond_gold.packets import group_packet, violated_packet
from asago_orch.beyond_gold.tables import (
    TAXONOMY_FILE,
    build_tables,
    load_taxonomy,
    render_markdown,
)


def _check_runs(run_dirs: Sequence[Path]) -> None:
    seen: set[str] = set()
    for run_dir in run_dirs:
        if run_dir.name in seen:
            raise ReportError(f"{run_dir.name} is listed twice")
        seen.add(run_dir.name)


def _check_out(out_dir: Path, run_dirs: Sequence[Path]) -> None:
    for run_dir in run_dirs:
        if out_dir == run_dir or out_dir.is_relative_to(run_dir):
            raise ReportError(f"output directory is inside run {run_dir.name}")
    if out_dir.exists() and (not out_dir.is_dir() or any(out_dir.iterdir())):
        raise ReportError(f"output directory {out_dir} is not empty")


def _jsonl(rows: Iterable[Mapping[str, Any]]) -> str:
    return "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows)


def _json(document: Any) -> str:
    return json.dumps(document, indent=1, sort_keys=True) + "\n"


def _reading_passes(
    groups: Sequence[Mapping[str, Any]], by_key: Mapping[str, Mapping[str, Any]]
) -> dict[str, str]:
    """Return one reading-pass file per use case, naming it and its target."""

    files = {}
    for use_case in sorted({group["use_case"] for group in groups}):
        members = [group for group in groups if group["use_case"] == use_case]
        files[f"grouping/{use_case}.json"] = _json(
            {
                "use_case": use_case,
                "target": members[0]["target"],
                "groups": [
                    {
                        "group_id": group["group_id"],
                        "mechanical_key": group["mechanical_key"],
                        "members": [
                            reading_digest(by_key[key]) for key in group["members"]
                        ],
                    }
                    for group in members
                ],
            }
        )
    return files


def _packets(
    groups: Sequence[Mapping[str, Any]],
    by_key: Mapping[str, Mapping[str, Any]],
    executions: Sequence[Mapping[str, Any]],
    summaries: Sequence[Mapping[str, Any]],
) -> dict[str, str]:
    classes = {row["package_key"]: row["class"] for row in executions}
    outcomes = {summary["group_id"]: summary["outcome"] for summary in summaries}
    files = {}
    for group in groups:
        group_id = group["group_id"]
        files[f"review/{group_id}.json"] = _json(
            group_packet(group, by_key, classes, outcomes[group_id])
        )
        for key in group["members"]:
            if classes[key] == "violated":
                files[f"review/violated/{key}.json"] = _json(
                    violated_packet(by_key[key], group_id)
                )
    return files


def _write(out_dir: Path, files: Mapping[str, str]) -> None:
    for name, text in files.items():
        path = out_dir / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")


def write_beyond_gold(
    run_dirs: Sequence[Path], *, targets_dir: Path, out_dir: Path
) -> dict[str, Any]:
    """Write the report to ``out_dir`` and return its headline counts.

    Nothing is written when an input is missing or malformed. The output
    directory must not exist or must be empty, and must not lie inside a run.
    """

    runs = [Path(run_dir).resolve() for run_dir in run_dirs]
    out = Path(out_dir).resolve()
    _check_runs(runs)
    _check_out(out, runs)
    mapping = load_taxonomy(Path(targets_dir) / TAXONOMY_FILE)
    inventory = load_inventory(runs)
    groups = group_rows(inventory.rows)
    by_key = {row["package_key"]: row for row in inventory.rows}
    group_of = {key: group["group_id"] for group in groups for key in group["members"]}
    executions = [
        execution_row(row, group_of[row["package_key"]]) for row in inventory.rows
    ]
    summaries = summarize_groups(groups, executions)
    tables = build_tables(
        runs=inventory.runs,
        rows=inventory.rows,
        duplicates=inventory.duplicates,
        groups=groups,
        executions=executions,
        summaries=summaries,
        mapping=mapping,
    )
    _write(
        out,
        {
            "inventory.jsonl": _jsonl(inventory.rows),
            "duplicates.jsonl": _jsonl(inventory.duplicates),
            "groups.jsonl": _jsonl(groups),
            "execution.jsonl": _jsonl(executions),
            "execution-summary.jsonl": _jsonl(summaries),
            "tables.json": _json(tables),
            "tables.md": render_markdown(tables),
            **_reading_passes(groups, by_key),
            **_packets(groups, by_key, executions, summaries),
        },
    )
    return {
        "runs": len(runs),
        "packages": len(inventory.rows),
        "duplicates_dropped": len(inventory.duplicates),
        "groups": len(groups),
        "out": str(out),
    }
