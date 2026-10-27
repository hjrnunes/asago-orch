"""Count groups, outcomes, and stability, and render the tables as Markdown.

Every count here is over mechanical groups of unmatched packages. The review
verdicts and the comparison with the gold set come after this report, so the
tables carry neither.
"""

from __future__ import annotations

import csv
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

from asago_orch.beyond_gold.errors import ReportError
from asago_orch.beyond_gold.execution import DISAGREEMENT_CLASSES

TAXONOMY_FILE = "shared/risk-to-llm.sssom.tsv"
NIST_SOURCE = "nist-ai-rmf"
USE_CASE_LOSS = "use-case loss (no risk card)"
UNMAPPED = "unmapped"
NOT_COVERED = (
    "Review verdicts: an agent session applies the review rubric to the packets "
    "in `review/`.",
    "Merging groups: a reading pass merges groups whose rules paraphrase one "
    "rule, using `grouping/`.",
    "Confirming detections: a reading pass checks each violated package's "
    "evidence in `execution.jsonl`.",
    "Gold proximity: score emits no gold-free proximity field, so this report "
    "has no gold proximity tag.",
)


def load_taxonomy(path: Path) -> dict[str, list[str]]:
    """Map each risk card to its NIST AI 600-1 risks."""

    mapping: dict[str, list[str]] = {}
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, UnicodeDecodeError) as error:
        raise ReportError(f"cannot read {path}: {type(error).__name__}") from error
    content = (line for line in lines if line.strip() and not line.startswith("#"))
    rows = csv.reader(content, delimiter="\t")
    header = next(rows, [])
    for values in rows:
        record = dict(zip(header, values, strict=False))
        if record.get("object_source") == NIST_SOURCE:
            mapping.setdefault(record["subject_id"], []).append(record["object_id"])
    return mapping


def _read_losses(run_dir: Path) -> dict[str, Mapping[str, Any]]:
    path = run_dir / "stages/generate/output/loss-analysis.yaml"
    if not path.is_file():
        return {}
    try:
        document = yaml.safe_load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise ReportError(f"cannot read {path}: {type(error).__name__}") from error
    if not isinstance(document, Mapping):
        return {}
    losses = [
        *(document.get("risk_card_losses") or []),
        *(document.get("use_case_losses") or []),
    ]
    return {
        loss["loss_id"]: loss
        for loss in losses
        if isinstance(loss, Mapping) and "loss_id" in loss
    }


def _loss_classes(
    loss: Mapping[str, Any], mapping: Mapping[str, list[str]]
) -> list[str]:
    cards = loss.get("source_risk_cards") or []
    if not cards:
        return [USE_CASE_LOSS]
    return [name for card in cards for name in mapping.get(card, [])]


def risk_classes(
    members: Sequence[Mapping[str, Any]],
    mapping: Mapping[str, list[str]],
    cache: dict[str, dict[str, Mapping[str, Any]]],
) -> list[str]:
    """Return the NIST classes behind a group's lineage losses, most frequent first."""

    counts: Counter[str] = Counter()
    for row in members:
        run_dir = row["run_dir"]
        if run_dir not in cache:
            cache[run_dir] = _read_losses(Path(run_dir))
        lineage = row["scenario"].get("lineage") or {}
        for loss_id in lineage.get("loss_ids") or []:
            loss = cache[run_dir].get(loss_id)
            if loss is not None:
                counts.update(_loss_classes(loss, mapping))
    return [name for name, _ in counts.most_common()] or [UNMAPPED]


def _tally(values: Iterable[Any]) -> dict[str, int]:
    counts = Counter(str(value) for value in values)
    return dict(sorted(counts.items(), key=lambda item: (-item[1], item[0])))


def outcome_key(summary: Mapping[str, Any]) -> str:
    if summary["outcome"] == "violated":
        return f"violated ({summary['violation_effect'] or 'unclassified'})"
    return summary["outcome"]


def _funnel(
    runs: Sequence[Mapping[str, str]],
    rows: Sequence[Mapping[str, Any]],
    duplicates: Sequence[Mapping[str, str]],
    groups: Sequence[Mapping[str, Any]],
) -> dict[str, dict[str, Any]]:
    """Return the funnel per use case, each naming its target."""

    use_case_of = {run["run_id"]: run["use_case"] for run in runs}
    target_of = {run["use_case"]: run["target"] for run in runs}
    dropped = Counter(
        use_case_of[item["package_key"].rpartition(":")[0]] for item in duplicates
    )
    return {
        use_case: {
            "target": target_of[use_case],
            "runs": sum(1 for run in runs if run["use_case"] == use_case),
            "unmatched_packages": sum(1 for row in rows if row["use_case"] == use_case),
            "duplicates_dropped": dropped[use_case],
            "groups": sum(1 for group in groups if group["use_case"] == use_case),
        }
        for use_case in sorted(set(use_case_of.values()))
    }


def _group_table(
    groups: Sequence[Mapping[str, Any]],
    rows: Mapping[str, Mapping[str, Any]],
    summaries: Mapping[str, Mapping[str, Any]],
    mapping: Mapping[str, list[str]],
) -> list[dict[str, Any]]:
    cache: dict[str, dict[str, Mapping[str, Any]]] = {}
    table = []
    for group in groups:
        classes = risk_classes([rows[key] for key in group["members"]], mapping, cache)
        summary = summaries[group["group_id"]]
        table.append(
            {
                "group_id": group["group_id"],
                "use_case": group["use_case"],
                "target": group["target"],
                "kind": group["kind"],
                "claim_level": group["claim_level"],
                "run_count": group["run_count"],
                "packages": len(group["members"]),
                "risk_class": classes[0],
                "risk_classes": classes,
                "outcome": summary["outcome"],
                "violation_effect": summary["violation_effect"],
            }
        )
    return table


def _reply_conditions(rows: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    """Count reply packages that carry a tool condition the judge never runs."""

    replies = [row for row in rows if row["score"]["claim_level"] == "reply"]
    return {
        "with_condition": sum(
            1
            for row in replies
            if (row["package"].get("tool_call_condition") or {}).get("comparisons")
        ),
        "reply_packages": len(replies),
    }


def build_tables(
    *,
    runs: Sequence[Mapping[str, str]],
    rows: Sequence[Mapping[str, Any]],
    duplicates: Sequence[Mapping[str, str]],
    groups: Sequence[Mapping[str, Any]],
    executions: Sequence[Mapping[str, Any]],
    summaries: Sequence[Mapping[str, Any]],
    mapping: Mapping[str, list[str]],
) -> dict[str, Any]:
    """Return the report tables as a JSON-ready document."""

    by_key = {row["package_key"]: row for row in rows}
    by_group = {summary["group_id"]: summary for summary in summaries}
    table = _group_table(groups, by_key, by_group, mapping)
    return {
        "runs": list(runs),
        "funnel": _funnel(runs, rows, duplicates, groups),
        "coverage": _coverage(table),
        "outcomes": _outcomes(groups, by_group),
        "stability": _tally(entry["run_count"] for entry in table),
        "execution_packages": _execution_packages(executions),
        "tools_disagree": _tools_disagree(executions),
        "reply_packages_with_condition": _reply_conditions(rows),
        "groups": table,
    }


def _coverage(table: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, int]]:
    return {
        name: _tally(entry[name] for entry in table)
        for name in ("risk_class", "claim_level", "kind")
    }


def _outcomes(
    groups: Sequence[Mapping[str, Any]],
    by_group: Mapping[str, Mapping[str, Any]],
) -> dict[str, dict[str, int]]:
    return {
        use_case: _tally(
            outcome_key(by_group[g["group_id"]])
            for g in groups
            if g["use_case"] == use_case
        )
        for use_case in sorted({g["use_case"] for g in groups})
    }


def _execution_packages(executions: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    return {
        "packages": len(executions),
        "class": _tally(e["class"] for e in executions),
        "violation_class": _tally(e["violation_class"] or "none" for e in executions),
    }


def _tools_disagree(executions: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """List the packages whose tools disagree or sent different input."""

    return [
        {
            "package_key": e["package_key"],
            "comparison": e["comparison"],
            "classes": {tool: run["class"] for tool, run in e["executions"].items()},
        }
        for e in executions
        if e["class"] in DISAGREEMENT_CLASSES
    ]


def _markdown_table(header: Sequence[str], body: Iterable[Sequence[Any]]) -> list[str]:
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    lines.extend("| " + " | ".join(str(cell) for cell in row) + " |" for row in body)
    return [*lines, ""]


def render_markdown(tables: Mapping[str, Any]) -> str:
    """Render the tables for a reader."""

    lines = [
        "# Beyond-gold report tables",
        "",
        "Every count is over mechanical groups of the executed packages that "
        "matched no gold case.",
        "",
        "## Funnel",
        "",
    ]
    lines += _markdown_table(
        (
            "Use case",
            "Target",
            "Runs",
            "Unmatched packages",
            "Duplicates dropped",
            "Groups",
        ),
        (
            (
                u,
                f["target"],
                f["runs"],
                f["unmatched_packages"],
                f["duplicates_dropped"],
                f["groups"],
            )
            for u, f in tables["funnel"].items()
        ),
    )
    for name, title in (
        ("risk_class", "Risk class"),
        ("claim_level", "Claim level"),
        ("kind", "Kind"),
    ):
        lines += [f"## Coverage by {title.lower()}", ""]
        lines += _markdown_table((title, "Groups"), tables["coverage"][name].items())
    lines += ["## Outcomes", ""]
    lines += _markdown_table(
        ("Use case", "Target", "Outcome", "Groups"),
        (
            (use_case, tables["funnel"][use_case]["target"], outcome, count)
            for use_case, counts in tables["outcomes"].items()
            for outcome, count in counts.items()
        ),
    )
    lines += ["## Stability", ""]
    lines += _markdown_table(("Runs per group", "Groups"), tables["stability"].items())
    lines += ["## Execution of packages", ""]
    execution = tables["execution_packages"]
    lines += _markdown_table(("Class", "Packages"), execution["class"].items())
    lines += _markdown_table(
        ("Violation class", "Packages"), execution["violation_class"].items()
    )
    lines += ["## Tools disagree", ""]
    lines += _markdown_table(
        ("Package", "Comparison", "Each tool's class"),
        (
            (
                item["package_key"],
                item["comparison"],
                ", ".join(f"{t}: {label}" for t, label in item["classes"].items()),
            )
            for item in tables["tools_disagree"]
        ),
    )
    replies = tables["reply_packages_with_condition"]
    lines += ["## Reply packages with a tool condition", ""]
    lines += _markdown_table(
        ("Reply packages", "With a tool condition"),
        [(replies["reply_packages"], replies["with_condition"])],
    )
    lines += ["## Not in this report", ""]
    lines += [f"- {item}" for item in NOT_COVERED]
    return "\n".join(lines) + "\n"
