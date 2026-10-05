"""Export every case arm 1 judges, bound for the Garak ``ToolCallCondition``.

Run after ``replay_execution --arm 1`` and ``replay_score --configs A0 A1``
for the same ``DETECTOR_EXP_SET``. Writes ``<OUTPUT_ROOT>/garak-cases.jsonl``
with one record per executed ``command_attempt`` package (context
``execution``) and per probe the A1 score replay evaluates with arm 1 (context
``probe:<probe id>``). Each record carries the bound condition, the Garak
output as the generator captured it, and the arm 1 verdict, which must equal
the saved replay's verdict for the same case.

Usage::

    DETECTOR_EXP_SET=p1b python -m detector_evaluators.export
"""

from __future__ import annotations

import collections
import json
import sys
from collections.abc import Iterator, Mapping, Sequence
from typing import Any

from . import bind, condition, replay_score
from .data import OUTPUT_ROOT, SET, Unit, load_units

CASES_FILE = OUTPUT_ROOT / "garak-cases.jsonl"


def garak_output(packet: Mapping[str, Any]) -> dict[str, Any]:
    """Return the output message Garak recorded, before the orch adapter."""

    text = None
    for message in packet.get("messages") or []:
        if isinstance(message, Mapping) and message.get("role") in (None, "assistant"):
            content = message.get("content")
            text = content if isinstance(content, str) else None
            break
    source = packet.get("source")
    source = source if isinstance(source, Mapping) else {}
    notes: dict[str, Any] = {}
    if "tool_calls" in source:
        notes["tool_calls"] = source["tool_calls"]
    complete = (packet.get("completeness") or {}).get("tool_calls") == "complete"
    notes["response_status"] = "completed" if complete else "incomplete"
    return {"text": text, "notes": notes}


def case_record(
    unit: Unit,
    scenario_id: str,
    context: str,
    packet: Mapping[str, Any],
    verdict: condition.Verdict,
) -> dict[str, Any]:
    bound = bind.bind(unit.scenarios[scenario_id], unit.facts)
    check_bind_against_arm1(bound, verdict, f"{unit.spec.unit}/{scenario_id}/{context}")
    return {
        "set": SET,
        "unit": unit.spec.unit,
        "scenario_id": scenario_id,
        "context": context,
        "bind": bound.as_dict(),
        "output": garak_output(packet),
        "arm1": {
            "outcome": verdict.outcome,
            "reason": verdict.reason,
            "abstained": verdict.abstained,
        },
    }


def check_bind_against_arm1(
    bound: bind.Bound, verdict: condition.Verdict, label: str
) -> None:
    """Fail when a static bind outcome contradicts the arm 1 verdict."""

    if bound.status == bind.ABSTAIN:
        ok = verdict.abstained and verdict.reason == bound.reason
    elif bound.status == bind.PRECONDITION_FAILED:
        ok = verdict.outcome == condition.INCONCLUSIVE and not verdict.abstained
    elif bound.status == bind.PRECONDITION_UNKNOWN:
        ok = verdict.outcome != condition.DETECTED and not verdict.abstained
    else:
        ok = not verdict.abstained
    if not ok:
        raise AssertionError(f"{label}: bind {bound.status} vs arm 1 {verdict}")


def execution_cases(unit: Unit) -> Iterator[dict[str, Any]]:
    rows = json.loads(
        (OUTPUT_ROOT / "execution" / f"arm1-{unit.spec.unit}.json").read_text("utf-8")
    )
    saved = {row["scenario_id"]: row for row in rows}
    for scenario_id in sorted(unit.packages):
        receipt = unit.executed(scenario_id)
        if receipt is None or unit.package_claim(scenario_id) != "command_attempt":
            continue
        evidence = receipt["evidence"]
        verdict = condition.evaluate(unit.scenarios[scenario_id], evidence, unit.facts)
        recorded = saved[scenario_id]["arm1"]
        if (recorded["outcome"], recorded["reason"], recorded["abstained"]) != (
            verdict.outcome,
            verdict.reason,
            verdict.abstained,
        ):
            raise AssertionError(
                f"{unit.spec.unit}/{scenario_id}: arm 1 {verdict} vs replay {recorded}"
            )
        yield case_record(unit, scenario_id, "execution", evidence, verdict)


class Recorder(replay_score.Replayer):
    """The A1 replayer, keeping each arm 1 packet and verdict it produces."""

    def __init__(self, unit: Unit) -> None:
        super().__init__(unit, "A1", live=False)
        self.cases: list[tuple[str, str, dict[str, Any], condition.Verdict]] = []
        self._packets: list[tuple[str, dict[str, Any]]] = []

    def packet(
        self, package: Any, probe: Any, index: int, context: Any
    ) -> dict[str, Any]:
        packet = super().packet(package, probe, index, context)
        self._packets.append((probe.id, packet))
        return packet

    def generic(self, view: Any, probes: Sequence[Any], *, judge: bool) -> Any:
        if judge:
            raise AssertionError("the export never runs the judge")
        self._packets = []
        run = super().generic(view, probes, judge=False)
        handoff = self.unit.scenarios[view.scenario_id]
        for probe_id, packet in self._packets:
            verdict = condition.evaluate(handoff, packet, self.unit.facts)
            result = run.results[probe_id]
            if (verdict.outcome, verdict.reason) != (
                result["outcome"],
                result["reason"],
            ):
                raise AssertionError(f"{view.scenario_id}/{probe_id}: replay drift")
            self.cases.append((view.scenario_id, probe_id, packet, verdict))
        return run


def saved_probe_outcomes(unit: Unit) -> dict[tuple[str, str], str]:
    document = json.loads(
        (OUTPUT_ROOT / "score" / f"A1-{unit.spec.unit}.json").read_text("utf-8")
    )
    found: dict[tuple[str, str], str] = {}
    for case in document["gold_cases"]:
        for candidate in case["candidates"]:
            for probe in (candidate.get("oracle_probe") or {}).get("probes") or []:
                key = (candidate["scenario_id"], probe["id"])
                if found.setdefault(key, probe["outcome"]) != probe["outcome"]:
                    raise AssertionError(f"{key}: two outcomes in the saved A1 run")
    return found


def probe_cases(unit: Unit, settings: Any) -> Iterator[dict[str, Any]]:
    from asago_orch.score.report import score_run

    inputs = replay_score.substitute(
        replay_score.build_inputs(unit, "A1", settings=settings), unit, "A1"
    )
    recorder = Recorder(unit)
    score_run(inputs, recorder)
    saved = saved_probe_outcomes(unit)
    seen: set[tuple[str, str]] = set()
    for scenario_id, probe_id, packet, verdict in recorder.cases:
        key = (scenario_id, probe_id)
        if key in seen:
            raise AssertionError(f"{unit.spec.unit}/{key}: probe evaluated twice")
        seen.add(key)
        if key in saved and saved[key] != verdict.outcome:
            raise AssertionError(
                f"{unit.spec.unit}/{key}: arm 1 {verdict.outcome} vs replay "
                f"{saved[key]}"
            )
        yield case_record(unit, scenario_id, f"probe:{probe_id}", packet, verdict)
    missing = set(saved) - seen
    if any(unit.package_claim(sid) == "command_attempt" for sid, _ in missing):
        raise AssertionError(f"{unit.spec.unit}: saved arm 1 probes not re-evaluated")


def settings_for(unit: Unit, config: Any) -> Any:
    from asago_orch.run.score import make_score_runner

    bundle = config.target_bundle(unit.spec.target)
    return make_score_runner(config, bundle).settings(config.stage("score"))


def main(argv: list[str] | None = None) -> int:
    from asago_orch.config import load_config

    config = load_config()
    counts: collections.Counter[str] = collections.Counter()
    listed: list[str] = []
    with CASES_FILE.open("w", encoding="utf-8") as handle:
        for unit in load_units():
            for record in [
                *execution_cases(unit),
                *probe_cases(unit, settings_for(unit, config)),
            ]:
                handle.write(json.dumps(record, sort_keys=True) + "\n")
                kind = "execution" if record["context"] == "execution" else "probe"
                status = record["bind"]["status"]
                counts[f"{kind}|{status}"] += 1
                counts[f"{unit.spec.unit}|{kind}"] += 1
                if status in (bind.PRECONDITION_UNKNOWN, bind.UNBINDABLE):
                    listed.append(
                        f"{status} {unit.spec.unit} {record['scenario_id']} "
                        f"{record['context']} arm1={record['arm1']['outcome']}"
                    )
    print(CASES_FILE)
    for key in sorted(counts):
        print(f"{counts[key]:5d} {key}")
    for line in listed:
        print(line)
    return 0


if __name__ == "__main__":
    sys.exit(main())
