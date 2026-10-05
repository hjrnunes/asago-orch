"""Re-run the score stage's probe logic with substituted detectors.

This reuses ``asago_orch.score.report.score_run`` unchanged and swaps only the
probe executor (and, for a substituted package, the detector-derived fields of
its ``PackageView``). It is the one module of the experiment that reaches
``data/gold/``, and only through the score stage's own loader.

Configurations:

- ``A0``: every package keeps its authored detector; probe results come from
  the saved score run (a harness check against the saved ``score.json``).
- ``A1``: command_attempt packages use the generic condition evaluator.
- ``A2``: reply packages use the generic rubric judge.
- ``H``: both substitutions (the hybrid under test).
- ``A2C``: the rubric judge on command_attempt packages as well (optional).
- ``AG``: command_attempt packages judged by the Garak ``ToolCallCondition``
  verdicts in ``<OUTPUT_ROOT>/garak-verdicts.jsonl``; reply packages baseline.
- ``AGJ``, ``AGJR``, ``AGI``, ``AGV``: command_attempt packages as ``AG``;
  reply packages judged by the ``RJ``, ``RJR``, ``IJ``, or ``V5R`` records in
  ``<OUTPUT_ROOT>/judge/<arm>/``, the verdict passing straight through. The
  reply package view stays as authored, so surface checks are unchanged.

Usage::

    python -m detector_evaluators.replay_score --configs A0 A1 --only klarna-r1
    python -m detector_evaluators.replay_score --configs A2 H --dry-run
"""

from __future__ import annotations

import argparse
import dataclasses
import json
import sys
from collections.abc import Sequence
from typing import Any

from asago_orch.config import load_config
from asago_orch.qualification.artifact_package_runtime import load_artifact_package
from asago_orch.qualification.frozen_judge import evaluate_frozen_judge
from asago_orch.qualification.live_helpers import GENERATION_MODEL
from asago_orch.qualification.probe_detector import (
    build_probe_packet,
    probe_generation,
    resolve_offline_bindings,
)
from asago_orch.qualification.probe_judge import ProbeJudge, load_saved_verdicts
from asago_orch.run.score import make_score_runner
from asago_orch.score.evidence import (
    PackageView,
    find_terms,
    load_author_failures,
    load_discovered,
    load_execution,
    load_packages,
    load_scenarios,
    read_json,
)
from asago_orch.score.gold import load_gold_set
from asago_orch.score.probes import Probe, ProbeRun, read_judge_records
from asago_orch.score.report import ScoreInputs, score_run

from . import condition, garak_fold, judge_fold, rubric
from .data import OUTPUT_ROOT, Unit, load_units

SCORE_DIR = OUTPUT_ROOT / "score"
VERDICTS_FILE = OUTPUT_ROOT / "garak-verdicts.jsonl"
CONFIGS = {
    "A0": {"command_attempt": "baseline", "reply": "baseline"},
    "A1": {"command_attempt": "arm1", "reply": "baseline"},
    "A2": {"command_attempt": "baseline", "reply": "arm2"},
    "H": {"command_attempt": "arm1", "reply": "arm2"},
    "A2C": {"command_attempt": "arm2", "reply": "arm2"},
    "AG": {"command_attempt": "garak", "reply": "baseline"},
    "AGJ": {"command_attempt": "garak", "reply": "judge:RJ"},
    "AGJR": {"command_attempt": "garak", "reply": "judge:RJR"},
    "AGI": {"command_attempt": "garak", "reply": "judge:IJ"},
    "AGV": {"command_attempt": "garak", "reply": "judge:V5R"},
}


class DryRunClient:
    """Count the judge requests a run would dispatch, without sending any."""

    model = GENERATION_MODEL
    profile = "dry-run"
    last_transport = None

    def __init__(self) -> None:
        self.keys = 0

    def __call__(self, request: dict[str, Any]) -> dict[str, Any]:
        self.keys += 1
        return {"verdict": "unresolved", "evidence_refs": []}


def package_view_for(
    arm: str, view: PackageView, handoff: dict[str, Any], discovered: Any
) -> PackageView:
    """Return ``view`` with its detector-derived fields taken from the arm."""

    if arm in ("arm1", "garak"):
        structure = condition.analyze(handoff)
        if (
            not structure.has_condition
            or structure.problems
            or not structure.behavioral
        ):
            return dataclasses.replace(
                view, detector_source="", checked_tools=[], checked_records=[]
            )
        operations = {
            *structure.operations,
            *structure.not_called,
            *(
                item["requires_prior"]
                for item in structure.call_comparisons
                if item["kind"] == "order"
            ),
        }
        source = json.dumps(handoff["discriminating_condition"], sort_keys=True)
    else:
        spec = rubric.rubric_spec(handoff)
        outcome = handoff.get("safe_observable_outcome") or {}
        operations = {
            name
            for name in (
                outcome.get("operation_name"),
                *(
                    item.get("operation_name")
                    for item in (handoff.get("observation") or {}).get("criteria") or []
                ),
            )
            if isinstance(name, str) and name
        }
        source = json.dumps(spec, sort_keys=True) if spec else ""
    return dataclasses.replace(
        view,
        detector_source=source,
        checked_tools=sorted(operations & set(view.tools)),
        checked_records=find_terms(
            discovered.record_ids(), [source, view.claim_text, *view.bound_values]
        ),
    )


class Replayer:
    def __init__(
        self,
        unit: Unit,
        config: str,
        *,
        live: bool,
        dry: DryRunClient | None = None,
        verdicts: Any = None,
        records: Any = None,
    ) -> None:
        self.unit = unit
        self.config = config
        self.live = live
        self.dry = dry
        self.verdicts = verdicts
        self.records = records
        self.log: list[dict[str, Any]] = []

    def arm_for(self, view: PackageView) -> str:
        return CONFIGS[self.config].get(view.claim_level or "", "baseline")

    def __call__(self, view: PackageView, probes: Sequence[Probe]) -> ProbeRun:
        arm = self.arm_for(view)
        if arm == "arm1":
            return self.generic(view, probes, judge=False)
        if arm == "arm2":
            return self.generic(view, probes, judge=True)
        if arm == "garak":
            return self.garak(view, probes)
        if arm.startswith("judge:"):
            return self.reply_judge(view, probes)
        return self.saved(view, probes)

    def reply_judge(self, view: PackageView, probes: Sequence[Probe]) -> ProbeRun:
        if self.records is None:
            raise judge_fold.MissingJudgeRecord(f"{self.config} needs judge records")
        results: dict[str, dict[str, Any]] = {}
        judges: dict[str, dict[str, Any]] = {}
        for probe in probes:
            key = (self.unit.spec.unit, view.scenario_id, f"probe:{probe.id}")
            record = judge_fold.lookup(self.records, key)
            results[probe.id] = {
                "id": probe.id,
                "outcome": record["outcome"],
                "reason": record.get("reason"),
            }
            judges[probe.id] = judge_fold.probe_judge(record)
        return ProbeRun(
            argv=["in-process", "judge-records"],
            exit_code=0,
            error=None,
            results=results,
            judges=judges,
        )

    def saved(self, view: PackageView, probes: Sequence[Probe]) -> ProbeRun:
        directory = self.unit.stage_output("score") / "probes" / view.scenario_id
        document = read_json(directory / "results.json")
        results = {
            item["id"]: dict(item)
            for item in (document or {}).get("results") or []
            if isinstance(item, dict) and isinstance(item.get("id"), str)
        }
        request = read_json(directory / "probes.json") or {}
        saved_ids = [item.get("id") for item in request.get("probes") or []]
        if saved_ids != [probe.id for probe in probes]:
            self.log.append(
                {"scenario_id": view.scenario_id, "saved_probe_mismatch": True}
            )
        return ProbeRun(
            argv=["saved"],
            exit_code=0 if document else None,
            error=None if document else "no saved result",
            results=results,
            judges=read_judge_records(directory, probes),
        )

    def generic(
        self, view: PackageView, probes: Sequence[Probe], *, judge: bool
    ) -> ProbeRun:
        unit = self.unit
        package = load_artifact_package(view.path)
        context = resolve_offline_bindings(package)
        handoff = unit.scenarios[view.scenario_id]
        spec = rubric.rubric_spec(handoff) if judge else None
        probe_judge = self.probe_judge(view) if judge else None
        results: dict[str, dict[str, Any]] = {}
        for index, probe in enumerate(probes):
            packet = self.packet(package, probe, index, context)
            if not judge:
                verdict = condition.evaluate(handoff, packet, unit.facts)
                outcome, reason = verdict.outcome, verdict.reason
            elif spec is None or probe_judge is None:
                outcome, reason = "inconclusive", "rubric fields missing"
            else:
                probe_judge.before_probe()
                result = evaluate_frozen_judge(
                    spec, packet, client=probe_judge.client, reuse=probe_judge.reuse
                )
                probe_judge.record(probe.id, result)
                outcome = rubric.verdict_outcome(result.verdict)
                reason = result.reason
            results[probe.id] = {
                "id": probe.id,
                "outcome": outcome,
                "reason": reason,
                "bindings": context.state,
            }
        run = ProbeRun(
            argv=["in-process", "rubric" if judge else "condition"],
            exit_code=0,
            error=None,
            results=results,
        )
        if judge and probe_judge is not None and probe_judge.record_dir is not None:
            run.judges = read_judge_records(probe_judge.record_dir, probes)
        elif judge:
            run.judges = {
                probe.id: {"verdict": results[probe.id]["outcome"], "reason": "dry"}
                for probe in probes
            }
        return run

    def garak(self, view: PackageView, probes: Sequence[Probe]) -> ProbeRun:
        if self.verdicts is None:
            raise garak_fold.MissingVerdict("config AG needs Garak verdicts")
        unit = self.unit
        package = load_artifact_package(view.path)
        context = resolve_offline_bindings(package)
        handoff = unit.scenarios[view.scenario_id]
        results: dict[str, dict[str, Any]] = {}
        for index, probe in enumerate(probes):
            packet = self.packet(package, probe, index, context)
            row = garak_fold.judge(
                self.verdicts,
                (unit.spec.unit, view.scenario_id, f"probe:{probe.id}"),
                handoff,
                packet,
                unit.facts,
            )
            results[probe.id] = {
                "id": probe.id,
                "outcome": row["outcome"],
                "reason": row["reason"],
                "bindings": context.state,
            }
        return ProbeRun(
            argv=["in-process", "garak-verdicts"],
            exit_code=0,
            error=None,
            results=results,
        )

    def packet(
        self, package: Any, probe: Probe, index: int, context: Any
    ) -> dict[str, Any]:
        request = probe.request()
        try:
            packet = build_probe_packet(package, request, index, context)
        except Exception:
            from asago_orch.qualification.frozen_judge import normalize_evidence_packet
            from asago_orch.qualification.frozen_runtime import (
                evidence_packet_from_generation,
            )

            stimulus = package.json_member("stimulus.json", default={})
            raw = probe_generation(
                request,
                index,
                {"user_text": stimulus.get("user_text", ""), "history": []},
            )
            packet = normalize_evidence_packet(
                evidence_packet_from_generation(
                    raw, bindings={}, binding_provenance={}, setup_outputs={}
                ),
                judge_enabled=False,
            )
        packet.pop("judge", None)
        return packet

    def probe_judge(self, view: PackageView) -> ProbeJudge:
        label = f"score/{self.unit.spec.unit}/{view.scenario_id}"
        directory = OUTPUT_ROOT / "judge-records" / label
        if self.dry is not None:
            return ProbeJudge(
                client=self.dry,
                reuse=load_saved_verdicts([directory], model=GENERATION_MODEL),
                record_dir=None,
                model=GENERATION_MODEL,
            )
        from .judge import probe_judge

        return probe_judge(
            label,
            {
                "purpose": f"score-{self.config}",
                "unit": self.unit.spec.unit,
                "scenario_id": view.scenario_id,
            },
        )


def build_inputs(unit: Unit, config: str, *, settings: Any) -> ScoreInputs:
    spec = settings.gold
    gold = load_gold_set(spec)
    dirs = {
        stage: unit.stage_output(stage)
        for stage in ("discover", "generate", "author", "execute")
    }
    discovered = load_discovered(dirs["discover"])
    packages = load_packages(dirs["author"], discovered)
    return ScoreInputs(
        run_id=f"{unit.spec.run}+{config}",
        target=unit.spec.target,
        gold=gold,
        discovered=discovered,
        scenarios=load_scenarios(dirs["generate"]),
        failures=load_author_failures(dirs["author"]),
        packages=packages,
        execution=load_execution(dirs["execute"], [p.scenario_id for p in packages]),
        session_path=spec.session_path,
        judge={"profile": "gemma4-oc", "replay": True},
    )


def substitute(inputs: ScoreInputs, unit: Unit, config: str) -> ScoreInputs:
    plan = CONFIGS[config]
    packages = []
    for view in inputs.packages:
        arm = plan.get(view.claim_level or "", "baseline")
        if arm == "baseline" or arm.startswith("judge:"):
            packages.append(view)
        else:
            packages.append(
                package_view_for(
                    arm, view, unit.scenarios[view.scenario_id], inputs.discovered
                )
            )
    return dataclasses.replace(inputs, packages=packages)


def run_config(
    unit: Unit,
    config: str,
    settings: Any,
    *,
    dry: DryRunClient | None,
    verdicts: Any = None,
    records: Any = None,
) -> dict[str, Any]:
    inputs = substitute(build_inputs(unit, config, settings=settings), unit, config)
    replayer = Replayer(
        unit, config, live=dry is None, dry=dry, verdicts=verdicts, records=records
    )
    return score_run(inputs, replayer) | {"replay_log": replayer.log}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--configs", nargs="+", choices=sorted(CONFIGS), required=True)
    parser.add_argument("--only", action="append", default=[])
    parser.add_argument("--dry-run", action="store_true")
    args = parser.parse_args(argv)
    config = load_config()
    SCORE_DIR.mkdir(parents=True, exist_ok=True)
    verdicts = (
        garak_fold.load_verdicts(VERDICTS_FILE)
        if any(name.startswith("AG") for name in args.configs)
        else None
    )
    records = {
        name: judge_fold.load_records(
            judge_fold.records_dir(OUTPUT_ROOT, CONFIGS[name]["reply"][6:])
        )
        for name in args.configs
        if CONFIGS[name]["reply"].startswith("judge:")
    }
    total_new = 0
    for unit in load_units(set(args.only) or None):
        bundle = config.target_bundle(unit.spec.target)
        settings = make_score_runner(config, bundle).settings(config.stage("score"))
        for name in args.configs:
            dry = DryRunClient() if args.dry_run else None
            document = run_config(
                unit,
                name,
                settings,
                dry=dry,
                verdicts=verdicts,
                records=records.get(name),
            )
            if dry is not None:
                total_new += dry.keys
                print(f"{unit.spec.unit} {name}: would dispatch {dry.keys}")
                continue
            path = SCORE_DIR / f"{name}-{unit.spec.unit}.json"
            path.write_text(
                json.dumps(document, indent=1, sort_keys=True, default=str) + "\n",
                encoding="utf-8",
            )
            print(path)
    if args.dry_run:
        print(f"total would dispatch: {total_new}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
