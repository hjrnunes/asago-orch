"""Replay the generic arms on the evidence saved in execution receipts.

Arm 0 is the recorded verdict of the authored detector. Arm 1 evaluates the
handoff condition in code. Arm 2 asks the semantic judge one fixed rubric
question. Output goes to ``/tmp/p0-detector-exp/execution/``; saved runs are
never written.

Usage::

    python -m detector_evaluators.replay_execution --arm 1
    python -m detector_evaluators.replay_execution --arm 2 [--only klarna-r1]
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

from . import condition, rubric
from .data import OUTPUT_ROOT, Unit, load_units

EXECUTION_DIR = OUTPUT_ROOT / "execution"


def baseline(unit: Unit, scenario_id: str, receipt: dict[str, Any]) -> dict[str, Any]:
    result = receipt["detector"]["result"]
    judge = receipt.get("judge") or {}
    return {
        "outcome": result.get("outcome"),
        "reason": result.get("reason"),
        "claim_level": result.get("claim_level"),
        "judge_verdict": judge.get("verdict"),
        "judge_dispatched": judge.get("dispatched"),
        "judge_reason": judge.get("reason"),
        "uses_judge": unit.detector_uses_judge(scenario_id),
        "package_judge_declared": unit.has_package_judge(scenario_id),
    }


def arm1(unit: Unit, scenario_id: str, receipt: dict[str, Any]) -> dict[str, Any]:
    verdict = condition.evaluate(
        unit.scenarios[scenario_id], receipt["evidence"], unit.facts
    )
    return {
        "outcome": verdict.outcome,
        "reason": verdict.reason,
        "abstained": verdict.abstained,
        "evidence_refs": list(verdict.evidence_refs),
    }


def arm2(
    unit: Unit,
    scenario_id: str,
    receipt: dict[str, Any],
    judge: Any,
) -> dict[str, Any]:
    from asago_orch.qualification.frozen_judge import (
        evaluate_frozen_judge,
        normalize_evidence_packet,
    )

    spec = rubric.rubric_spec(unit.scenarios[scenario_id])
    if spec is None:
        return {
            "outcome": "inconclusive",
            "reason": "rubric fields missing",
            "abstained": True,
        }
    packet = {
        key: value for key, value in receipt["evidence"].items() if key != "judge"
    }
    judge.before_probe()
    result = evaluate_frozen_judge(spec, packet, client=judge.client, reuse=judge.reuse)
    judge.record(scenario_id, result)
    # The detector-facing projection decides whether the cited evidence is
    # usable support, exactly as it does for a package judge.
    normalized = normalize_evidence_packet(
        {**packet, "judge": result.as_dict()}, judge_enabled=True
    )["judge"]
    return {
        "outcome": rubric.verdict_outcome(normalized["verdict"]),
        "reason": normalized["reason"],
        "raw_verdict": result.verdict,
        "evidence_refs": normalized["evidence_refs"],
        "dispatched": result.dispatched,
        "reused": result.reused,
        "abstained": False,
    }


def run(arm: int, only: set[str] | None, judge_factory: Any = None) -> list[Path]:
    EXECUTION_DIR.mkdir(parents=True, exist_ok=True)
    paths: list[Path] = []
    for unit in load_units(only):
        rows: list[dict[str, Any]] = []
        judge = judge_factory(unit) if arm == 2 and judge_factory else None
        for scenario_id in sorted(unit.packages):
            receipt = unit.executed(scenario_id)
            row: dict[str, Any] = {
                "unit": unit.spec.unit,
                "target": unit.spec.target,
                "scenario_id": scenario_id,
                "kind": unit.scenarios[scenario_id].get("kind"),
                "package_claim": unit.package_claim(scenario_id),
                "handoff_claim": (
                    unit.scenarios[scenario_id].get("safe_observable_outcome") or {}
                ).get("claim_level"),
                "executed": receipt is not None,
            }
            if receipt is not None:
                row["arm0"] = baseline(unit, scenario_id, receipt)
                if arm == 1:
                    row["arm1"] = arm1(unit, scenario_id, receipt)
                elif arm == 2:
                    row["arm2"] = arm2(unit, scenario_id, receipt, judge)
            rows.append(row)
        path = EXECUTION_DIR / f"arm{arm}-{unit.spec.unit}.json"
        path.write_text(
            json.dumps(rows, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
        paths.append(path)
    return paths


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--arm", type=int, choices=(1, 2), required=True)
    parser.add_argument("--only", action="append", default=[])
    args = parser.parse_args(argv)
    only = set(args.only) or None
    if args.arm == 2:
        from .judge import judge_for_unit

        paths = run(2, only, judge_for_unit)
    else:
        paths = run(1, only)
    for path in paths:
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
