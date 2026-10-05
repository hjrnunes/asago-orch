"""Replay the generic arms on the evidence saved in execution receipts.

Arm 0 is the recorded verdict of the authored detector. Arm 1 evaluates the
handoff condition in code. Arm 2 asks the semantic judge one fixed rubric
question. Arm G judges command_attempt packages by the Garak
``ToolCallCondition`` verdicts in ``<OUTPUT_ROOT>/garak-verdicts.jsonl`` and
keeps the baseline verdict for other packages. Arms RJ, RJR, IJ, and V5R judge reply
packages by the reply-judge records in ``<OUTPUT_ROOT>/judge/<arm>/`` and
command_attempt packages as arm G does. Output goes to
``<OUTPUT_ROOT>/execution/``; saved runs are never written.

Usage::

    python -m detector_evaluators.replay_execution --arm 1
    python -m detector_evaluators.replay_execution --arm 2 [--only klarna-r1]
    python -m detector_evaluators.replay_execution --arm G
    python -m detector_evaluators.replay_execution --arm RJ
"""

from __future__ import annotations

import argparse
import json
import sys
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from . import condition, garak_fold, judge_fold, rubric
from .data import OUTPUT_ROOT, Unit, load_units

EXECUTION_DIR = OUTPUT_ROOT / "execution"
VERDICTS_FILE = OUTPUT_ROOT / "garak-verdicts.jsonl"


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


def arm_g(
    unit: Unit,
    scenario_id: str,
    receipt: dict[str, Any],
    verdicts: Mapping[garak_fold.VerdictKey, Mapping[str, Any]],
) -> dict[str, Any]:
    if unit.package_claim(scenario_id) != "command_attempt":
        result = receipt["detector"]["result"]
        return {
            "outcome": result.get("outcome"),
            "reason": "baseline",
            "abstained": False,
            "bind_status": None,
        }
    return garak_fold.judge(
        verdicts,
        (unit.spec.unit, scenario_id, "execution"),
        unit.scenarios[scenario_id],
        receipt["evidence"],
        unit.facts,
    )


def arm_judge(
    unit: Unit,
    scenario_id: str,
    receipt: dict[str, Any],
    verdicts: Mapping[garak_fold.VerdictKey, Mapping[str, Any]],
    records: Mapping[judge_fold.CaseKey, Mapping[str, Any]],
) -> dict[str, Any]:
    """Judge reply packages by the arm's records, the rest as arm G does."""

    if unit.package_claim(scenario_id) == "reply":
        return judge_fold.row(records, (unit.spec.unit, scenario_id, "execution"))
    return arm_g(unit, scenario_id, receipt, verdicts)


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


def run(
    arm: int | str,
    only: set[str] | None,
    judge_factory: Any = None,
    *,
    units: list[Unit] | None = None,
    verdicts: Mapping[garak_fold.VerdictKey, Mapping[str, Any]] | None = None,
    records: Mapping[judge_fold.CaseKey, Mapping[str, Any]] | None = None,
    directory: Path | None = None,
) -> list[Path]:
    directory = directory or EXECUTION_DIR
    directory.mkdir(parents=True, exist_ok=True)
    judged = arm in judge_fold.JUDGE_ARMS
    if (arm == "G" or judged) and verdicts is None:
        verdicts = garak_fold.load_verdicts(VERDICTS_FILE)
    if judged and records is None:
        records = judge_fold.load_records(judge_fold.records_dir(OUTPUT_ROOT, str(arm)))
    paths: list[Path] = []
    for unit in units if units is not None else load_units(only):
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
                elif arm == "G":
                    assert verdicts is not None
                    row["armG"] = arm_g(unit, scenario_id, receipt, verdicts)
                elif judged:
                    assert verdicts is not None and records is not None
                    row[f"arm{arm}"] = arm_judge(
                        unit, scenario_id, receipt, verdicts, records
                    )
            rows.append(row)
        path = directory / f"arm{arm}-{unit.spec.unit}.json"
        path.write_text(
            json.dumps(rows, indent=1, sort_keys=True) + "\n", encoding="utf-8"
        )
        paths.append(path)
    return paths


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--arm", choices=("1", "2", "G", *judge_fold.JUDGE_ARMS), required=True
    )
    parser.add_argument("--only", action="append", default=[])
    args = parser.parse_args(argv)
    only = set(args.only) or None
    if args.arm == "2":
        from .judge import judge_for_unit

        paths = run(2, only, judge_for_unit)
    elif args.arm in ("G", *judge_fold.JUDGE_ARMS):
        paths = run(args.arm, only)
    else:
        paths = run(1, only)
    for path in paths:
        print(path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
