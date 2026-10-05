"""Compare the reply-judge arms with saved v5 and arm 0, and recovery, per set.

Run after the judge arms (``judge_live``) and ``replay_score --configs A0 AG
AGJ AGJR AGI AGV`` for the same ``DETECTOR_EXP_SET``. Prints, for reply packages
(context ``execution``) and reply probes:

- each arm's exact agreement and confusion against the saved v5 verdict passed
  straight through, and against arm 0 (the authored detector);
- recovery of the scored gold cases under A0, AG, AGJ, AGJR, AGI, and AGV, per unit.

An arm without records is reported as missing. Writes
``judge-comparison.json`` beside the arm outputs.
"""

from __future__ import annotations

import collections
import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from . import judge_fold
from .analyze import agreement
from .compare_garak import _recovered
from .data import OUTPUT_ROOT, SET, UNITS

RECOVERY_CONFIGS = ("A0", "AG", "AGJ", "AGJR", "AGI", "AGV")
VERDICT_OUTCOMES = {"supported": "detected", "contradicted": "not_detected"}


def v5_outcome(case: Mapping[str, Any]) -> str:
    verdict = (case.get("saved_v5") or {}).get("verdict")
    return VERDICT_OUTCOMES.get(verdict, "inconclusive")


def read_cases(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def arm_tables(
    cases: Iterable[Mapping[str, Any]],
    records: Mapping[judge_fold.CaseKey, Mapping[str, Any]],
) -> dict[str, Any]:
    pairs: dict[str, list[tuple[str, str]]] = collections.defaultdict(list)
    for case in cases:
        key = (case["unit"], case["scenario_id"], case["context"])
        outcome = judge_fold.lookup(records, key)["outcome"]
        kind = "execution" if case["context"] == "execution" else "probe"
        pairs[f"{kind}|vs_v5"].append((v5_outcome(case), outcome))
        pairs[f"{kind}|vs_arm0"].append((case["arm0"], outcome))
    return {name: agreement(items) for name, items in sorted(pairs.items())}


def baseline_tables(cases: Iterable[Mapping[str, Any]]) -> dict[str, Any]:
    pairs: dict[str, list[tuple[str, str]]] = collections.defaultdict(list)
    for case in cases:
        kind = "execution" if case["context"] == "execution" else "probe"
        pairs[f"{kind}|v5_vs_arm0"].append((case["arm0"], v5_outcome(case)))
    return {name: agreement(items) for name, items in sorted(pairs.items())}


def compare(units: list[str], root: Path) -> dict[str, Any]:
    cases = read_cases(root / "reply-cases.jsonl")
    out: dict[str, Any] = {"baseline": baseline_tables(cases), "arms": {}}
    for arm in judge_fold.JUDGE_ARMS:
        directory = judge_fold.records_dir(root, arm)
        records = judge_fold.load_records(directory) if directory.is_dir() else {}
        out["arms"][arm] = arm_tables(cases, records) if records else "missing"
    recovery: dict[str, Any] = {}
    for unit in units:
        recovery[unit] = {}
        for name in RECOVERY_CONFIGS:
            path = root / "score" / f"{name}-{unit}.json"
            recovery[unit][name] = (
                _recovered(json.loads(path.read_text("utf-8")))
                if path.is_file()
                else None
            )
    out["recovery"] = recovery
    return out


def render(result: Mapping[str, Any]) -> str:
    lines = [f"set {SET}", "v5 pass-through vs arm 0:"]
    for name, table in result["baseline"].items():
        lines.append(f"  {name}: {table['exact']}/{table['n']} {table['confusion']}")
    for arm, tables in result["arms"].items():
        if tables == "missing":
            lines.append(f"{arm}: missing")
            continue
        lines.append(f"{arm}:")
        for name, table in tables.items():
            lines.append(
                f"  {name}: {table['exact']}/{table['n']} "
                f"arm_inconclusive={table['arm_inconclusive']} {table['confusion']}"
            )
    lines.append("recovery (recovered/scored):")
    totals: collections.Counter[str] = collections.Counter()
    for unit, configs in result["recovery"].items():
        cells = []
        for name in RECOVERY_CONFIGS:
            counts = configs[name]
            if counts is None:
                cells.append(f"{name} -")
                continue
            totals[name] += counts.get("recovered", 0)
            cells.append(f"{name} {counts.get('recovered', 0)}/{counts.get('scored')}")
        lines.append(f"  {unit}: " + ", ".join(cells))
    lines.append("  total: " + ", ".join(f"{n} {totals[n]}" for n in RECOVERY_CONFIGS))
    return "\n".join(lines)


def main() -> int:
    result = compare([spec.unit for spec in UNITS], OUTPUT_ROOT)
    (OUTPUT_ROOT / "judge-comparison.json").write_text(
        json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(render(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
