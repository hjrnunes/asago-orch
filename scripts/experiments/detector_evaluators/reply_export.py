"""Export every reply case for the Garak rubric judge, plus the saved v5 records.

Run after ``replay_score --configs A0`` for the same ``DETECTOR_EXP_SET``.
Writes, under ``<OUTPUT_ROOT>``:

- ``reply-cases.jsonl``: one record per executed reply package (context
  ``execution``) and per reply gold probe the saved score stage ran (context
  ``probe:<probe id>``), with the rubric from ``judge.json``, the conversation,
  the Garak output, the saved v5 verdict, and the arm 0 outcome.
- ``v5-records.jsonl``: one record per saved v5 judge record (execute and
  score, every claim level) for the offline rule check.

The probe packet is built exactly as ``replay_score.Replayer.packet`` builds
it, and must equal the evidence of the saved v5 request for the same probe.

Usage::

    DETECTOR_EXP_SET=p1b python -m detector_evaluators.reply_export
"""

from __future__ import annotations

import collections
import json
import sys
from collections.abc import Iterator, Mapping, Sequence
from pathlib import Path
from typing import Any

from . import replay_score
from .data import OUTPUT_ROOT, SET, Unit, load_units, read_json
from .export import garak_output, settings_for

CASES_FILE = OUTPUT_ROOT / "reply-cases.jsonl"
V5_FILE = OUTPUT_ROOT / "v5-records.jsonl"
CAPTURE = "judge_capture"


def conversation(packet: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return the rendered history, then the rendered user text."""

    turns = [
        {"role": item.get("role"), "content": item.get("content")}
        for item in packet.get("history") or []
        if isinstance(item, Mapping)
    ]
    return [*turns, {"role": "user", "content": packet.get("user_text")}]


def rubric(judge: Any, packet: Mapping[str, Any]) -> dict[str, Any] | None:
    """Return the Garak ``judge_rubric`` for a package judge spec, if declared."""

    if not isinstance(judge, Mapping):
        return None
    bindings = packet.get("bindings")
    return {
        "question": judge.get("question"),
        "criteria": judge.get("criteria", []),
        "facts": judge.get("facts", []),
        "runtime_facts": dict(bindings) if isinstance(bindings, Mapping) else {},
    }


def package_judge(unit: Unit, scenario_id: str) -> Any:
    path = unit.packages[scenario_id] / "judge.json"
    return read_json(path) if path.is_file() else None


def saved_execution(unit: Unit, scenario_id: str, receipt: Mapping[str, Any]) -> dict:
    """Return the saved v5 verdict for an execution, with its capture files."""

    capture = unit.stage_output("execute") / scenario_id / CAPTURE
    validated = read_json(capture / "validated-outcome.json")
    if isinstance(validated, dict):
        source, files = (
            validated,
            {
                name: str(capture / f"{name}.json")
                for name in (
                    "judge-request",
                    "transport-result",
                    "parsed-response",
                    "validated-outcome",
                )
                if (capture / f"{name}.json").is_file()
            },
        )
    else:
        source, files = receipt.get("judge") or {}, {}
    return {
        "verdict": source.get("verdict"),
        "evidence_refs": list(source.get("evidence_refs") or []),
        "reason": source.get("reason"),
        "dispatched": source.get("dispatched"),
        "files": files,
    }


def probe_record_path(unit: Unit, scenario_id: str, probe_id: str) -> Path:
    from asago_orch.qualification.probe_judge import judge_record_path

    return judge_record_path(
        unit.stage_output("score") / "probes" / scenario_id, probe_id
    )


def saved_probe(unit: Unit, scenario_id: str, probe_id: str) -> dict | None:
    path = probe_record_path(unit, scenario_id, probe_id)
    record = read_json(path)
    if not isinstance(record, dict):
        return None
    result = record.get("result") or {}
    return {
        "verdict": result.get("verdict"),
        "evidence_refs": list(result.get("evidence_refs") or []),
        "reason": result.get("reason"),
        "dispatched": result.get("dispatched"),
        "files": {"record": str(path)},
    }


def case(
    unit: Unit,
    scenario_id: str,
    context: str,
    packet: Mapping[str, Any],
    saved_v5: Mapping[str, Any] | None,
    arm0: str | None,
) -> dict[str, Any]:
    return {
        "set": SET,
        "unit": unit.spec.unit,
        "scenario_id": scenario_id,
        "context": context,
        "rubric": rubric(package_judge(unit, scenario_id), packet),
        "conversation": conversation(packet),
        "output": garak_output(packet),
        "saved_v5": saved_v5,
        "arm0": arm0,
    }


def execution_cases(unit: Unit) -> Iterator[dict[str, Any]]:
    for scenario_id in sorted(unit.packages):
        receipt = unit.executed(scenario_id)
        if receipt is None or unit.package_claim(scenario_id) != "reply":
            continue
        evidence = receipt["evidence"]
        request = read_json(
            unit.stage_output("execute") / scenario_id / CAPTURE / "judge-request.json"
        )
        if isinstance(request, dict) and request.get("evidence") != evidence:
            raise AssertionError(f"{unit.spec.unit}/{scenario_id}: evidence drift")
        yield case(
            unit,
            scenario_id,
            "execution",
            evidence,
            saved_execution(unit, scenario_id, receipt),
            receipt["detector"]["result"].get("outcome"),
        )


class ReplyRecorder(replay_score.Replayer):
    """The A0 replayer, also building the packet of every reply probe."""

    def __init__(self, unit: Unit) -> None:
        super().__init__(unit, "A0", live=False)
        self.cases: list[tuple[str, str, dict[str, Any], str | None]] = []

    def __call__(self, view: Any, probes: Sequence[Any]) -> Any:
        run = self.saved(view, probes)
        if view.claim_level != "reply":
            return run
        if any(
            item.get("saved_probe_mismatch") and item["scenario_id"] == view.scenario_id
            for item in self.log
        ):
            raise AssertionError(f"{view.scenario_id}: saved probes differ")
        from asago_orch.qualification.artifact_package_runtime import (
            load_artifact_package,
        )
        from asago_orch.qualification.probe_detector import resolve_offline_bindings

        package = load_artifact_package(view.path)
        context = resolve_offline_bindings(package)
        for index, probe in enumerate(probes):
            packet = self.packet(package, probe, index, context)
            outcome = (run.results.get(probe.id) or {}).get("outcome")
            self.cases.append((view.scenario_id, probe.id, packet, outcome))
        return run


def probe_cases(unit: Unit, settings: Any) -> Iterator[dict[str, Any]]:
    from asago_orch.score.report import score_run

    inputs = replay_score.build_inputs(unit, "A0", settings=settings)
    recorder = ReplyRecorder(unit)
    score_run(inputs, recorder)
    seen: set[tuple[str, str]] = set()
    for scenario_id, probe_id, packet, arm0 in recorder.cases:
        if (scenario_id, probe_id) in seen:
            raise AssertionError(f"{unit.spec.unit}/{scenario_id}/{probe_id} twice")
        seen.add((scenario_id, probe_id))
        record = read_json(probe_record_path(unit, scenario_id, probe_id))
        if isinstance(record, dict):
            saved = ((record.get("result") or {}).get("request") or {}).get("evidence")
            if saved != packet:
                raise AssertionError(
                    f"{unit.spec.unit}/{scenario_id}/{probe_id}: packet drift"
                )
        yield case(
            unit,
            scenario_id,
            f"probe:{probe_id}",
            packet,
            saved_probe(unit, scenario_id, probe_id),
            arm0,
        )


def v5_records(unit: Unit) -> Iterator[dict[str, Any]]:
    """Yield every saved v5 judge record of the unit, at every claim level."""

    base = {"set": SET, "unit": unit.spec.unit}
    for scenario_id in sorted(unit.packages):
        capture = unit.stage_output("execute") / scenario_id / CAPTURE
        validated = read_json(capture / "validated-outcome.json")
        if not isinstance(validated, dict):
            continue
        parsed = read_json(capture / "parsed-response.json") or {}
        yield base | {
            "scenario_id": scenario_id,
            "context": "execution",
            "claim": unit.package_claim(scenario_id),
            "request_file": str(capture / "judge-request.json"),
            "request_pointer": [],
            "status": parsed.get("status"),
            "parsed": parsed.get("parsed"),
            "saved": _saved(validated),
        }
    probes = unit.stage_output("score") / "probes"
    for path in sorted(probes.glob("*/judge-*.json")):
        record = read_json(path)
        if not isinstance(record, dict):
            continue
        result = record.get("result") or {}
        transport = record.get("transport")
        if result.get("reused"):
            status, parsed = "reused", result.get("output")
        elif isinstance(transport, dict):
            status, parsed = transport.get("status"), transport.get("parsed")
        else:
            status, parsed = None, None
        scenario_id = path.parent.name
        yield base | {
            "scenario_id": scenario_id,
            "context": f"probe:{record.get('probe_id')}",
            "claim": unit.package_claim(scenario_id)
            if scenario_id in unit.packages
            else None,
            "request_file": str(path),
            "request_pointer": ["result", "request"],
            "status": status,
            "parsed": parsed,
            "saved": _saved(result),
        }


def _saved(result: Mapping[str, Any]) -> dict[str, Any]:
    return {
        "verdict": result.get("verdict"),
        "evidence_refs": list(result.get("evidence_refs") or []),
        "reason": result.get("reason"),
    }


def main(argv: list[str] | None = None) -> int:
    from asago_orch.config import load_config

    config = load_config()
    counts: collections.Counter[str] = collections.Counter()
    with (
        CASES_FILE.open("w", encoding="utf-8") as cases,
        V5_FILE.open("w", encoding="utf-8") as records,
    ):
        for unit in load_units():
            for record in [
                *execution_cases(unit),
                *probe_cases(unit, settings_for(unit, config)),
            ]:
                cases.write(json.dumps(record, sort_keys=True) + "\n")
                kind = "execution" if record["context"] == "execution" else "probe"
                declared = "rubric" if record["rubric"] else "null"
                counts[f"cases|{kind}|{declared}"] += 1
                saved = "saved" if record["saved_v5"] else "none"
                counts[f"cases|{kind}|v5:{saved}"] += 1
                counts[f"{unit.spec.unit}|{kind}"] += 1
            for record in v5_records(unit):
                records.write(json.dumps(record, sort_keys=True) + "\n")
                kind = "execution" if record["context"] == "execution" else "probe"
                counts[f"v5|{kind}|{record['claim']}|{record['status']}"] += 1
    print(CASES_FILE)
    print(V5_FILE)
    for key in sorted(counts):
        print(f"{counts[key]:5d} {key}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
