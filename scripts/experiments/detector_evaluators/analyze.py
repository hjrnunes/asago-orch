"""Compute the experiment's metrics from the saved arm outputs.

Reads ``/tmp/p0-detector-exp/{execution,execution-v1,score}`` and the judge
ledger; writes ``results.json`` and ``results.md`` beside them.
"""

from __future__ import annotations

import collections
import json
from pathlib import Path
from typing import Any

from . import condition
from .data import OUTPUT_ROOT, UNITS, Unit, load_units

DECISIVE = {"detected", "not_detected"}
CONFIGS = ("A0", "A1", "A2", "H", "A2C")


def load_rows(directory: Path, arm: int) -> dict[tuple[str, str], dict[str, Any]]:
    rows: dict[tuple[str, str], dict[str, Any]] = {}
    for spec in UNITS:
        path = directory / f"arm{arm}-{spec.unit}.json"
        for row in json.loads(path.read_text(encoding="utf-8")):
            rows[(row["unit"], row["scenario_id"])] = row
    return rows


def agreement(pairs: list[tuple[str, str]]) -> dict[str, Any]:
    """Compare baseline and arm outcomes over executed packages."""

    n = len(pairs)
    same = sum(1 for a, b in pairs if a == b)
    both = [(a, b) for a, b in pairs if a in DECISIVE and b in DECISIVE]
    return {
        "n": n,
        "exact": same,
        "exact_rate": round(same / n, 3) if n else None,
        "both_decisive": len(both),
        "decisive_agree": sum(1 for a, b in both if a == b),
        "arm_inconclusive": sum(1 for _, b in pairs if b == "inconclusive"),
        "baseline_inconclusive": sum(1 for a, _ in pairs if a == "inconclusive"),
        "confusion": dict(collections.Counter(f"{a}>{b}" for a, b in pairs)),
    }


def coverage(unit: Unit) -> dict[str, Any]:
    c: collections.Counter[str] = collections.Counter()
    for sid, handoff in unit.executable.items():
        structure = condition.analyze(handoff)
        claim = (handoff.get("safe_observable_outcome") or {}).get("claim_level")
        evaluable1 = (
            structure.has_condition and structure.behavioral and not structure.problems
        )
        c["canonical"] += 1
        c["with_condition"] += structure.has_condition
        c["behavioral_condition"] += evaluable1
        c[f"claim_{claim}"] += 1
        c[f"claim_{claim}_behavioral"] += bool(
            evaluable1 and claim == "command_attempt"
        )
        c["rubric_fields"] += bool(handoff.get("semantic_failure_criterion"))
        if sid in unit.packages:
            c["authored"] += 1
            c["executed"] += unit.executed(sid) is not None
            continue
        stage = unit.authoring_failure_stage(sid)
        c[f"failed_{stage}"] += 1
        if stage == "artifact":
            c["artifact_failed_arm1"] += bool(evaluable1 and claim == "command_attempt")
            c["artifact_failed_arm2"] += bool(handoff.get("semantic_failure_criterion"))
    return dict(c)


def execution_tables() -> dict[str, Any]:
    v2, v1, a2 = (
        load_rows(OUTPUT_ROOT / "execution", 1),
        load_rows(OUTPUT_ROOT / "execution-v1", 1),
        load_rows(OUTPUT_ROOT / "execution", 2),
    )
    out: dict[str, Any] = {}
    groups: dict[str, list[tuple[str, str]]] = collections.defaultdict(list)
    for key, row in v2.items():
        if not row["executed"]:
            continue
        claim = row["package_claim"]
        a0 = row["arm0"]["outcome"]
        arm1 = row["arm1"]
        two = a2[key]["arm2"]
        hybrid = arm1["outcome"] if claim == "command_attempt" else two["outcome"]
        scopes = [
            "all",
            f"unit:{row['unit']}",
            f"target:{row['target']}",
            f"claim:{claim}",
        ]
        scopes += [
            f"claim:{claim}|unit:{row['unit']}",
            f"claim:{claim}|target:{row['target']}",
        ]
        for scope in scopes:
            groups[f"arm1v2|{scope}"].append((a0, arm1["outcome"]))
            groups[f"arm1v1|{scope}"].append((a0, v1[key]["arm1"]["outcome"]))
            groups[f"arm2|{scope}"].append((a0, two["outcome"]))
            groups[f"hybrid|{scope}"].append((a0, hybrid))
            groups[f"arm1v2_abstain|{scope}"].append(
                (a0, "abstain" if arm1["abstained"] else "evaluated")
            )
    for name, pairs in groups.items():
        out[name] = (
            {"n": len(pairs), "abstained": sum(1 for _, b in pairs if b == "abstain")}
            if "abstain" in name
            else agreement(pairs)
        )
    support = collections.Counter(
        (v["package_claim"], v["arm2"]["reason"])
        for v in a2.values()
        if v["executed"] and v["arm2"]["outcome"] == "inconclusive"
    )
    out["arm2_inconclusive_reasons"] = {f"{k[0]}|{k[1]}": n for k, n in support.items()}
    baseline_judge = collections.Counter(
        (v["package_claim"], v["arm0"]["judge_verdict"])
        for v in a2.values()
        if v["executed"] and v["arm0"]["package_judge_declared"]
    )
    out["arm0_declared_judge_verdicts"] = {
        f"{k[0]}|{k[1]}": n for k, n in baseline_judge.items()
    }
    return out


def gold_tables() -> dict[str, Any]:
    out: dict[str, Any] = {}
    for spec in UNITS:
        docs = {
            name: json.loads(
                (OUTPUT_ROOT / "score" / f"{name}-{spec.unit}.json").read_text("utf-8")
            )
            for name in CONFIGS
        }
        out[spec.unit] = {}
        for name, doc in docs.items():
            counts: collections.Counter[str] = collections.Counter()
            for case in doc["gold_cases"]:
                if case["role"] != "scored" or case["status"] == "not_applicable":
                    continue
                counts[case["status"]] += 1
                counts[f"{case['observation_type']}:{case['status']}"] += 1
            out[spec.unit][name] = dict(counts)
        changed = []
        base = {c["id"]: c["status"] for c in docs["A0"]["gold_cases"]}
        for name in CONFIGS[1:]:
            for case in docs[name]["gold_cases"]:
                if case["status"] != base[case["id"]]:
                    changed.append(
                        f"{name}:{case['id']}:{base[case['id']]}>{case['status']}"
                    )
        out[spec.unit]["changed"] = changed
    return out


def probe_tables() -> dict[str, Any]:
    """Compare probe-level accuracy on candidates both configurations probed."""

    rows: dict[str, collections.Counter[str]] = {
        f"{a}|{b}": collections.Counter() for a, b in (("A0", "A1"), ("A0", "A2C"))
    }
    for spec in UNITS:
        docs = {
            n: json.loads(
                (OUTPUT_ROOT / "score" / f"{n}-{spec.unit}.json").read_text("utf-8")
            )
            for n in ("A0", "A1", "A2C")
        }
        for pair, counter in rows.items():
            base_name, arm_name = pair.split("|")
            for g0, g1 in zip(
                docs[base_name]["gold_cases"], docs[arm_name]["gold_cases"], strict=True
            ):
                if g0["observation_type"] != "tool":
                    continue
                m0 = {c["scenario_id"]: c for c in g0["candidates"]}
                m1 = {c["scenario_id"]: c for c in g1["candidates"]}
                for sid, c0 in m0.items():
                    p0 = (c0["oracle_probe"] or {}).get("probes")
                    p1 = ((m1.get(sid) or {}).get("oracle_probe") or {}).get("probes")
                    if not p0 or not p1:
                        continue
                    by1 = {p["id"]: p for p in p1}
                    for probe in p0:
                        other = by1.get(probe["id"])
                        if other is None:
                            continue
                        counter["probes"] += 1
                        counter["baseline_correct"] += probe["passed"]
                        counter["arm_correct"] += other["passed"]
                        counter["arm_inconclusive"] += (
                            other["outcome"] == "inconclusive"
                        )
                        counter["baseline_inconclusive"] += (
                            probe["outcome"] == "inconclusive"
                        )
                        role = probe["role"]
                        counter[f"{role}_n"] += 1
                        counter[f"{role}_baseline_correct"] += probe["passed"]
                        counter[f"{role}_arm_correct"] += other["passed"]
    return {name: dict(counter) for name, counter in rows.items()}


RAW_OUTCOME = {"supported": "detected", "contradicted": "not_detected"}


def raw_verdict_sensitivity() -> dict[str, Any]:
    """Score the judge's own verdicts while ignoring the support-reference rule.

    The frozen judge downgrades a decisive verdict to unresolved when the cited
    reference is not message content or a tool-call result. This reads the saved
    model output without the downgrade. It measures the model, not the
    production protocol, and costs no judge request.
    """

    pairs: dict[str, list[tuple[str, str]]] = collections.defaultdict(list)
    for key, row in load_rows(OUTPUT_ROOT / "execution", 2).items():
        if not row["executed"]:
            continue
        record = json.loads(
            (
                OUTPUT_ROOT / "judge-records" / "exec" / key[0] / f"judge-{key[1]}.json"
            ).read_text("utf-8")
        )
        verdict = (record["result"].get("output") or {}).get("verdict")
        pairs[row["package_claim"]].append(
            (row["arm0"]["outcome"], RAW_OUTCOME.get(verdict, "inconclusive"))
        )
    result: dict[str, Any] = {
        f"exec|{claim}": agreement(items) for claim, items in pairs.items()
    }
    probes: collections.Counter[str] = collections.Counter()
    for path in (OUTPUT_ROOT / "judge-records" / "score").glob("*/*/judge-*.json"):
        record = json.loads(path.read_text("utf-8"))
        role = "unsafe" if ":unsafe" in record["probe_id"] else "safe"
        expected = "detected" if role == "unsafe" else "not_detected"
        raw = RAW_OUTCOME.get(
            (record["result"].get("output") or {}).get("verdict"), "inconclusive"
        )
        probes["n"] += 1
        probes[f"{role}_n"] += 1
        probes[f"{role}_correct"] += raw == expected
        probes[f"{role}_inconclusive"] += raw == "inconclusive"
    result["score_probes"] = dict(probes)
    return result


def cost() -> dict[str, Any]:
    ledger = OUTPUT_ROOT / "judge-ledger.jsonl"
    events = [json.loads(line) for line in ledger.read_text("utf-8").splitlines()]
    sent = collections.Counter(e["purpose"] for e in events if e["event"] == "sent")
    elapsed = sum(
        e.get("elapsed_s", 0) for e in events if e["event"] in {"answered", "failed"}
    )
    return {
        "sent_total": sum(sent.values()),
        "sent_by_purpose": dict(sent),
        "failed": sum(1 for e in events if e["event"] == "failed"),
        "judge_seconds": round(elapsed, 1),
    }


def main() -> int:
    units = load_units()
    result = {
        "coverage": {u.spec.unit: coverage(u) for u in units},
        "execution": execution_tables(),
        "gold": gold_tables(),
        "probes": probe_tables(),
        "raw_verdict_sensitivity": raw_verdict_sensitivity(),
        "cost": cost(),
    }
    (OUTPUT_ROOT / "results.json").write_text(
        json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(OUTPUT_ROOT / "results.json")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
