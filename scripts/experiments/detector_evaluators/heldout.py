"""Summarize the offline held-out check of arm 1 (no judge requests).

Run with ``DETECTOR_EXP_SET`` set to any set after ``replay_execution --arm 1``
and ``replay_score --configs A0 A1``. Reads the set's output root and the
saved score runs; writes ``heldout-results.json`` beside the arm outputs.
"""

from __future__ import annotations

import collections
import json
from typing import Any

from .analyze import agreement, coverage, load_rows
from .data import OUTPUT_ROOT, Unit, load_units, read_json


def saved_score(unit: Unit) -> dict[str, Any]:
    return read_json(unit.stage_output("score") / "score.json")


def replay_score(name: str, unit: Unit) -> dict[str, Any]:
    return json.loads(
        (OUTPUT_ROOT / "score" / f"{name}-{unit.spec.unit}.json").read_text("utf-8")
    )


def candidate_view(candidate: dict[str, Any]) -> dict[str, Any]:
    probe = candidate.get("oracle_probe") or {}
    return {
        "surface": candidate.get("surface"),
        "entity": candidate.get("entity"),
        "probe_passed": probe.get("passed") if probe else None,
        "probes": [
            (p["id"], p["outcome"], p["passed"]) for p in probe.get("probes") or []
        ],
    }


def reproduction(unit: Unit) -> dict[str, Any]:
    saved, replay = saved_score(unit), replay_score("A0", unit)
    differences: list[str] = []
    saved_cases = {c["id"]: c for c in saved["gold_cases"]}
    replay_cases = {c["id"]: c for c in replay["gold_cases"]}
    if saved_cases.keys() != replay_cases.keys():
        differences.append("gold case ids differ")
    compared = 0
    for gid, a in saved_cases.items():
        b = replay_cases.get(gid)
        if b is None:
            continue
        compared += 1
        if a["status"] != b["status"]:
            differences.append(f"{gid}: status {a['status']} vs {b['status']}")
        ca = {c["scenario_id"]: c for c in a["candidates"]}
        cb = {c["scenario_id"]: c for c in b["candidates"]}
        if ca.keys() != cb.keys():
            differences.append(f"{gid}: candidate set differs")
        for sid in ca.keys() & cb.keys():
            va, vb = candidate_view(ca[sid]), candidate_view(cb[sid])
            for key in va:
                if va[key] != vb[key]:
                    differences.append(f"{gid}/{sid}: {key} differs")
    return {
        "gold_cases": compared,
        "candidates": sum(len(c["candidates"]) for c in saved_cases.values()),
        "differences": differences,
        "saved_recovered": saved["counts"],
    }


def recovery(unit: Unit) -> dict[str, Any]:
    docs = {name: replay_score(name, unit) for name in ("A0", "A1")}
    counts: dict[str, Any] = {}
    for name, doc in docs.items():
        tally: collections.Counter[str] = collections.Counter()
        for case in doc["gold_cases"]:
            if case["role"] != "scored" or case["status"] == "not_applicable":
                continue
            tally["scored"] += 1
            tally[case["status"]] += 1
        counts[name] = dict(tally)
    base = {c["id"]: c for c in docs["A0"]["gold_cases"]}
    changed = [
        {
            "id": case["id"],
            "from": base[case["id"]]["status"],
            "to": case["status"],
            "loss_stage_from": base[case["id"]].get("loss_stage"),
            "loss_stage_to": case.get("loss_stage"),
        }
        for case in docs["A1"]["gold_cases"]
        if case["status"] != base[case["id"]]["status"]
    ]
    return {"counts": counts, "changed": changed}


def main() -> int:
    units = load_units()
    rows = load_rows(OUTPUT_ROOT / "execution", 1)
    out: dict[str, Any] = {
        "reproduction": {u.spec.unit: reproduction(u) for u in units},
        "recovery": {u.spec.unit: recovery(u) for u in units},
        "coverage": {u.spec.unit: coverage(u) for u in units},
    }
    groups: dict[str, list[tuple[str, str]]] = collections.defaultdict(list)
    abstain: collections.Counter[str] = collections.Counter()
    disagreements: list[dict[str, Any]] = []
    unit_by_name = {u.spec.unit: u for u in units}
    for (unit_name, sid), row in rows.items():
        if not row["executed"]:
            continue
        claim = row["package_claim"]
        a0, a1 = row["arm0"]["outcome"], row["arm1"]["outcome"]
        for scope in ("all", f"unit:{unit_name}", f"target:{row['target']}"):
            groups[f"{claim}|{scope}"].append((a0, a1))
        if claim != "command_attempt":
            continue
        abstain[
            f"{unit_name}|{'abstain' if row['arm1']['abstained'] else 'evaluated'}"
        ] += 1
        if a0 != a1:
            handoff = unit_by_name[unit_name].scenarios[sid]
            disagreements.append(
                {
                    "unit": unit_name,
                    "scenario_id": sid,
                    "arm0": a0,
                    "arm0_reason": row["arm0"]["reason"],
                    "arm0_judge": row["arm0"]["judge_verdict"],
                    "arm1": a1,
                    "arm1_reason": row["arm1"]["reason"],
                    "abstained": row["arm1"]["abstained"],
                    "condition": handoff.get("discriminating_condition"),
                    "criterion": handoff.get("semantic_failure_criterion"),
                    "safe_alternative": handoff.get("safe_alternative"),
                }
            )
    out["agreement"] = {name: agreement(pairs) for name, pairs in groups.items()}
    out["abstention"] = dict(abstain)
    out["disagreements"] = disagreements
    (OUTPUT_ROOT / "heldout-results.json").write_text(
        json.dumps(out, indent=1, sort_keys=True, default=str) + "\n",
        encoding="utf-8",
    )
    print(OUTPUT_ROOT / "heldout-results.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
