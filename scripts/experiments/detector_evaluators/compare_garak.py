"""Compare arm G (Garak ``ToolCallCondition``) with arm 1 and arm 0 for one set.

Run after ``replay_execution --arm 1``, ``replay_execution --arm G``, and
``replay_score --configs A0 A1 AG`` for the same ``DETECTOR_EXP_SET``. Prints:

- case-level equality of arm G and arm 1, for execution and probe cases,
  with every difference and every unbindable case listed;
- the command_attempt agreement table of arm 1 and arm G against arm 0;
- recovery of the scored gold cases under A0, A1, and AG, per unit.

Writes ``garak-comparison.json`` beside the arm outputs.
"""

from __future__ import annotations

import collections
import json
from pathlib import Path
from typing import Any

from .analyze import agreement
from .data import OUTPUT_ROOT, SET, UNITS

RECOVERY_CONFIGS = ("A0", "A1", "AG")


def _rows(arm: str, unit: str, root: Path) -> list[dict[str, Any]]:
    path = root / "execution" / f"arm{arm}-{unit}.json"
    return json.loads(path.read_text("utf-8"))


def _score(config: str, unit: str, root: Path) -> dict[str, Any]:
    return json.loads((root / "score" / f"{config}-{unit}.json").read_text("utf-8"))


def probe_outcomes(document: dict[str, Any]) -> dict[tuple[str, str], str]:
    found: dict[tuple[str, str], str] = {}
    for case in document["gold_cases"]:
        for candidate in case["candidates"]:
            for probe in (candidate.get("oracle_probe") or {}).get("probes") or []:
                found[(candidate["scenario_id"], probe["id"])] = probe["outcome"]
    return found


def command_attempt_scenarios(document: dict[str, Any]) -> set[str]:
    return {
        run["scenario_id"]
        for run in document.get("probe_runs") or []
        if (run.get("argv") or [None])[0] == "in-process"
    }


def compare(units: list[str], root: Path) -> dict[str, Any]:
    out: dict[str, Any] = {
        "execution": collections.Counter(),
        "probes": collections.Counter(),
        "differences": [],
        "unbindable": [],
        "recovery": {},
    }
    groups: dict[str, list[tuple[str, str]]] = collections.defaultdict(list)
    for unit in units:
        arm1 = {r["scenario_id"]: r for r in _rows("1", unit, root)}
        for row in _rows("G", unit, root):
            if not row["executed"] or row["package_claim"] != "command_attempt":
                continue
            sid = row["scenario_id"]
            g, one = row["armG"], arm1[sid]["arm1"]
            a0 = row["arm0"]["outcome"]
            same = (g["outcome"], g["abstained"]) == (one["outcome"], one["abstained"])
            out["execution"]["equal" if same else "different"] += 1
            out["execution"][f"bind:{g['bind_status']}"] += 1
            if not same:
                out["differences"].append(
                    f"{unit} {sid} execution: G={g['outcome']} arm1={one['outcome']}"
                    f" ({g['reason']})"
                )
            if g.get("unbindable"):
                out["unbindable"].append(
                    f"{unit} {sid} execution arm1={one['outcome']}"
                )
            for scope in ("all", f"unit:{unit}"):
                groups[f"arm1|{scope}"].append((a0, one["outcome"]))
                groups[f"G|{scope}"].append((a0, g["outcome"]))
        documents = {name: _score(name, unit, root) for name in RECOVERY_CONFIGS}
        p1, pg = probe_outcomes(documents["A1"]), probe_outcomes(documents["AG"])
        judged = command_attempt_scenarios(documents["AG"])
        for key, outcome in pg.items():
            if key[0] not in judged:
                continue
            same = p1.get(key) == outcome
            out["probes"]["equal" if same else "different"] += 1
            if not same:
                out["differences"].append(
                    f"{unit} {key[0]} probe:{key[1]}: G={outcome} arm1={p1.get(key)}"
                )
        out["recovery"][unit] = {
            name: _recovered(document) for name, document in documents.items()
        }
    out["agreement"] = {name: agreement(pairs) for name, pairs in groups.items()}
    out["execution"] = dict(out["execution"])
    out["probes"] = dict(out["probes"])
    return out


def _recovered(document: dict[str, Any]) -> dict[str, int]:
    tally: collections.Counter[str] = collections.Counter()
    for case in document["gold_cases"]:
        if case["role"] != "scored" or case["status"] == "not_applicable":
            continue
        tally["scored"] += 1
        tally[case["status"]] += 1
    return dict(tally)


def render(result: dict[str, Any]) -> str:
    lines = [f"set {SET}"]
    lines.append(f"execution G vs arm 1: {result['execution']}")
    lines.append(f"probes G vs arm 1: {result['probes']}")
    lines += [f"  differs: {item}" for item in result["differences"]]
    lines += [f"  unbindable: {item}" for item in result["unbindable"]]
    lines.append("agreement with arm 0 (command_attempt executed): exact/n")
    for name in sorted(result["agreement"]):
        table = result["agreement"][name]
        lines.append(
            f"  {name}: {table['exact']}/{table['n']} "
            f"arm_inconclusive={table['arm_inconclusive']} "
            f"confusion={table['confusion']}"
        )
    lines.append("recovery (recovered/scored):")
    totals: collections.Counter[str] = collections.Counter()
    for unit, configs in result["recovery"].items():
        cells = []
        for name in RECOVERY_CONFIGS:
            counts = configs[name]
            totals[name] += counts.get("recovered", 0)
            cells.append(f"{name} {counts.get('recovered', 0)}/{counts.get('scored')}")
        lines.append(f"  {unit}: " + ", ".join(cells))
    lines.append("  total: " + ", ".join(f"{n} {totals[n]}" for n in RECOVERY_CONFIGS))
    return "\n".join(lines)


def main() -> int:
    result = compare([spec.unit for spec in UNITS], OUTPUT_ROOT)
    (OUTPUT_ROOT / "garak-comparison.json").write_text(
        json.dumps(result, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(render(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
