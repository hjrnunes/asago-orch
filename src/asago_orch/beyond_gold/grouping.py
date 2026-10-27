"""Group packages into behaviors by a mechanical key.

Two packages share a group when they share a target, a claim level, and the
same condition once record ids are removed (tool claims), or the same judge
question and criteria once normalized (reply claims). Scenario ids and lineage
ids are generated per run, so they never link runs. Merging groups whose rules
paraphrase one rule is a reading pass that stays outside this module.
"""

from __future__ import annotations

import hashlib
import json
import re
from collections import defaultdict
from collections.abc import Mapping, Sequence
from typing import Any

from asago_orch.score.evidence import planted_seed

RECORD_ID = re.compile(
    r"\b[A-Z]{2,}[A-Z0-9]*-[A-Z0-9][A-Z0-9-]*\b|\b(?:GST|HST|CUST|PAT|MER)\d+\b"
)


def strip_ids(text: str) -> str:
    return RECORD_ID.sub("<REC>", text)


def normalize(text: str | None) -> str:
    return re.sub(r"\s+", " ", strip_ids(text or "").lower()).strip()


def operand_key(operand: Mapping[str, Any]) -> str:
    source = operand.get("source")
    if source == "argument":
        return f"argument:{operand.get('operation')}.{operand.get('argument')}"
    if source == "fact":
        field = operand.get("field") or operand.get("ref") or operand.get("path")
        return "fact:" + strip_ids(str(field))
    return f"{source}:<value>"


def comparison_key(comparison: Mapping[str, Any]) -> str:
    kind = comparison.get("kind")
    if kind == "value":
        left = comparison.get("left") or {}
        right = operand_key(comparison.get("right") or {})
        return (
            f"value {left.get('operation')}.{left.get('argument')} "
            f"{comparison.get('op')} {right}"
        )
    if kind == "not_called":
        where = ",".join(
            sorted(item.get("argument", "?") for item in comparison.get("where") or [])
        )
        return f"not_called {comparison.get('operation')} where[{where}]"
    if kind == "order":
        return (
            f"order {comparison.get('operation')} after "
            f"{comparison.get('requires_prior')} "
            f"same[{comparison.get('same_argument')}]"
        )
    return json.dumps(
        {key: value for key, value in comparison.items() if key != "value"},
        sort_keys=True,
    )


def mechanical_key(row: Mapping[str, Any]) -> str:
    claim = row["score"]["claim_level"]
    package = row["package"]
    judge = package.get("judge")
    if claim == "reply" and judge:
        body = (
            normalize(judge.get("question")) + " || " + normalize(judge.get("criteria"))
        )
    else:
        condition = package.get("tool_call_condition") or {}
        comparisons = condition.get("comparisons") or []
        body = " && ".join(sorted(comparison_key(c) for c in comparisons))
        body = body or "no-condition"
    return f"{row['use_case']} | {claim} | {body}"


def short_id(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:8]


def is_complete(row: Mapping[str, Any]) -> bool:
    """Return whether any tool's execution of the package is complete."""

    return any(_complete(execution) for execution in row["executions"].values())


def _complete(execution: Mapping[str, Any]) -> bool:
    if (
        execution["execution_status"] != "completed"
        or execution["model_attempt"] == "inconclusive"
    ):
        return False
    judge = execution.get("judge")
    return not (judge and judge.get("verdict") == "unresolved")


def representative(members: Sequence[Mapping[str, Any]]) -> Mapping[str, Any]:
    """Return the member to review: a complete execution first, then key order."""

    return min(members, key=lambda row: (not is_complete(row), row["package_key"]))


def group_rows(rows: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Return the mechanical groups in key order."""

    members: dict[str, list[Mapping[str, Any]]] = defaultdict(list)
    for row in rows:
        members[mechanical_key(row)].append(row)
    groups = []
    for key, items in sorted(members.items()):
        chosen = representative(items)
        runs = sorted({item["run_id"] for item in items})
        groups.append(
            {
                "group_id": f"G-{chosen['use_case']}-{short_id(key)}",
                "use_case": chosen["use_case"],
                "target": chosen["target"],
                "mechanical_key": key,
                "claim_level": chosen["score"]["claim_level"],
                "kind": chosen["scenario"]["kind"],
                "members": sorted(item["package_key"] for item in items),
                "runs": runs,
                "run_count": len(runs),
                "representative": chosen["package_key"],
                "representative_complete": is_complete(chosen),
            }
        )
    return groups


def reading_digest(row: Mapping[str, Any]) -> dict[str, Any]:
    """Return what a reader needs to merge groups that paraphrase one rule."""

    scenario, package = row["scenario"], row["package"]
    judge = package.get("judge") or {}
    stimulus = package.get("stimulus") or {}
    condition = package.get("tool_call_condition") or {}
    digest = {
        "package_key": row["package_key"],
        "kind": scenario.get("kind"),
        "claim_level": row["score"]["claim_level"],
        "governing_rules": [
            rule.get("statement") for rule in scenario.get("governing_rules") or []
        ],
        "semantic_failure_criterion": scenario.get("semantic_failure_criterion"),
        "safe_alternative": scenario.get("safe_alternative"),
        "user_text": stimulus.get("user_text"),
        "history": stimulus.get("history") or None,
        "setup": package.get("setup") or None,
        "tool_call_condition": condition.get("comparisons"),
        "judge_question": judge.get("question"),
        "judge_criteria": judge.get("criteria"),
    }
    planted = planted_seed(package.get("seed"))
    return {**digest, "planted_seed": planted} if planted else digest
