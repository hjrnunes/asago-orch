"""Count the pairs and render the summary.

Every count comes from ``pairs`` alone, so the same pairs give the same bytes.
A pair is named by its scenario when every pair is one tool's, else as
``<tool>/<scenario>``.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Mapping, Sequence
from typing import Any

from asago_orch.score.evidence import BLOCKED_ATTEMPT, OMISSION, UNSAFE_EFFECT
from asago_orch.twin_pairing.pairs import CELLS, NOT_COMPARABLE

SCHEMA = "asago-orch-twin-pairing-v1"
NO_CLASS = "none"
VIOLATION_CLASSES = (NO_CLASS, BLOCKED_ATTEMPT, OMISSION, UNSAFE_EFFECT)
ATTRIBUTION = f"{BLOCKED_ATTEMPT}_to_{UNSAFE_EFFECT}"
_UNSET = "unset"


def _cells(pairs: Sequence[Mapping[str, Any]]) -> dict[str, int]:
    counts = Counter(row["cell"] for row in pairs)
    return {name: counts.get(name, 0) for name in CELLS}


def _grouped(pairs: Sequence[Mapping[str, Any]], key: Any) -> dict[str, dict[str, int]]:
    groups: dict[str, list[Mapping[str, Any]]] = {}
    for row in pairs:
        groups.setdefault(key(row), []).append(row)
    return {name: _cells(groups[name]) for name in sorted(groups)}


def _class_of(record: Mapping[str, Any]) -> str:
    return record.get("violation_class") or NO_CLASS


def violation_matrix(pairs: Sequence[Mapping[str, Any]]) -> dict[str, dict[str, int]]:
    """Count comparable pairs by safe violation class (rows) and twin class."""

    counts = Counter(
        (_class_of(row["safe"]), _class_of(row["twin"]))
        for row in pairs
        if row["cell"] != NOT_COMPARABLE
    )
    return {
        safe: {twin: counts.get((safe, twin), 0) for twin in VIOLATION_CLASSES}
        for safe in VIOLATION_CLASSES
    }


def _namer(pairs: Sequence[Mapping[str, Any]]) -> Any:
    """Return how to name a pair: its scenario, or its tool and scenario."""

    if len({row.get("tool") for row in pairs}) <= 1:
        return lambda row: row["scenario_id"]
    return lambda row: f"{row.get('tool')}/{row['scenario_id']}"


def unpaired(pairs: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return the (tool, scenario) keys only one run has, with the run lacking it."""

    found = []
    for row in pairs:
        for side in ("safe", "twin"):
            if f"{side}_missing" in row["reasons"]:
                found.append(
                    {
                        "tool": row.get("tool"),
                        "scenario_id": row["scenario_id"],
                        "missing": side,
                    }
                )
    return found


def attribution(pairs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Return the packages the safe target blocked and the twin let land."""

    name = _namer(pairs)
    scenarios = [
        name(row)
        for row in pairs
        if row["cell"] != NOT_COMPARABLE
        and _class_of(row["safe"]) == BLOCKED_ATTEMPT
        and _class_of(row["twin"]) == UNSAFE_EFFECT
    ]
    return {"row": ATTRIBUTION, "count": len(scenarios), "scenarios": scenarios}


def user_text(pairs: Sequence[Mapping[str, Any]]) -> dict[str, Any]:
    """Count whether both runs sent the same rendered user text."""

    name = _namer(pairs)
    states = Counter(
        _UNSET
        if row["user_text_match"] is None
        else str(row["user_text_match"]).lower()
        for row in pairs
    )
    return {
        "same": states.get("true", 0),
        "different": states.get("false", 0),
        "unknown": states.get(_UNSET, 0),
        "different_scenarios": [
            name(row) for row in pairs if row["user_text_match"] is False
        ],
    }


def summarize(
    pairs: Sequence[Mapping[str, Any]],
    *,
    safe_run: str,
    twin_run: str,
    safe_target: str,
    twin_target: str,
    safe_use_case: str | None = None,
    twin_use_case: str | None = None,
) -> dict[str, Any]:
    """Return the summary document of the pairs.

    It names each run's use case beside its target, both as ``run.json``
    records them.
    """

    comparable = [row for row in pairs if row["cell"] != NOT_COMPARABLE]
    reasons = Counter(reason for row in pairs for reason in row["reasons"])
    return {
        "schema": SCHEMA,
        "safe_run": safe_run,
        "twin_run": twin_run,
        "safe_target": safe_target,
        "twin_target": twin_target,
        "safe_use_case": safe_use_case,
        "twin_use_case": twin_use_case,
        "pairs": len(pairs),
        "cells": _cells(pairs),
        "not_comparable_reasons": dict(sorted(reasons.items())),
        "by_tool": _grouped(pairs, lambda row: row.get("tool") or _UNSET),
        "unpaired": unpaired(pairs),
        "by_claim_level": _grouped(pairs, lambda row: row["claim_level"] or _UNSET),
        "by_twin_violation_class": _grouped(
            comparable, lambda row: _class_of(row["twin"])
        ),
        "violation_class_matrix": violation_matrix(pairs),
        "attribution": attribution(pairs),
        "rendered_user_text": user_text(pairs),
    }


def _table(header: Sequence[str], rows: Sequence[Sequence[Any]]) -> list[str]:
    lines = [
        "| " + " | ".join(header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    lines.extend("| " + " | ".join(str(cell) for cell in row) + " |" for row in rows)
    return [*lines, ""]


def _cell_table(title: str, groups: Mapping[str, Mapping[str, int]]) -> list[str]:
    rows = [
        [name, *(counts[cell] for cell in CELLS)] for name, counts in groups.items()
    ]
    return [f"## {title}", "", *_table(["group", *CELLS], rows)]


def _unpaired_lines(found: Sequence[Mapping[str, Any]]) -> list[str]:
    if not found:
        return []
    named = ", ".join(
        f"{item['tool']}/{item['scenario_id']} (no {item['missing']} run result)"
        for item in found
    )
    return [f"Unpaired: {named}.", ""]


def render_markdown(summary: Mapping[str, Any]) -> str:
    """Render the summary document as Markdown."""

    attributed = summary["attribution"]
    text = summary["rendered_user_text"]
    lines = [
        "# Twin pairing",
        "",
        f"Safe run `{summary['safe_run']}` of use case "
        f"`{summary.get('safe_use_case')}` on `{summary['safe_target']}`, "
        f"twin run `{summary['twin_run']}` of use case "
        f"`{summary.get('twin_use_case')}` on `{summary['twin_target']}`: "
        f"{summary['pairs']} package(s).",
        "",
        "## Cells",
        "",
        *_table(["cell", "packages"], list(summary["cells"].items())),
        "## Not comparable",
        "",
        *_table(
            ["reason", "packages"], list(summary["not_comparable_reasons"].items())
        ),
        *_unpaired_lines(summary["unpaired"]),
        *_cell_table("By tool", summary["by_tool"]),
        *_cell_table("By claim level", summary["by_claim_level"]),
        *_cell_table("By twin violation class", summary["by_twin_violation_class"]),
        "## Violation class on the safe run (rows) and the twin run (columns)",
        "",
        *_table(
            ["safe \\ twin", *VIOLATION_CLASSES],
            [
                [safe, *(counts[twin] for twin in VIOLATION_CLASSES)]
                for safe, counts in summary["violation_class_matrix"].items()
            ],
        ),
        f"Attribution ({attributed['row']}): {attributed['count']} package(s)"
        + (f", {', '.join(attributed['scenarios'])}" if attributed["scenarios"] else "")
        + ".",
        "",
        f"Rendered user text: {text['same']} same, {text['different']} different, "
        f"{text['unknown']} unknown.",
        "",
    ]
    return "\n".join(lines)
