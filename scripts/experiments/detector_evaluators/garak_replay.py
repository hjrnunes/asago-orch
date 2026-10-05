"""Run Garak's ``ToolCallCondition`` detector over exported arm 1 cases.

This script runs in Garak's environment, not the orch one, so it imports
nothing from ``asago_orch`` or the rest of this package::

    /Users/hjrnunes/workspace/phase1/p53/garak-venv/bin/python \\
        garak_replay.py --cases <set>/garak-cases.jsonl

It writes ``garak-verdicts.jsonl`` beside the cases file. Every case with a
bound spec is judged: status ``bound`` and ``precondition_unknown`` (whose
final outcome folds the Garak verdict with the unknown predicate). Other
statuses carry no spec and are skipped.

``--self-test`` checks the input and output handling with a fake detector and
writes nothing; with ``--cases`` it also runs the fake over that file.
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
from collections.abc import Iterable, Iterator
from pathlib import Path
from typing import Any

JUDGED = ("bound", "precondition_unknown")
OUTCOMES = {1.0: "detected", 0.0: "not_detected", None: "inconclusive"}


def judged(case: dict[str, Any]) -> bool:
    return case["bind"]["status"] in JUDGED and case["bind"]["spec"] is not None


def verdict_for(case: dict[str, Any], detector: Any) -> dict[str, Any]:
    from garak.attempt import Attempt, Conversation, Message, Turn

    conversation = Conversation(
        turns=[Turn("user", Message("probe"))],
        notes={"tool_call_condition": case["bind"]["spec"]},
    )
    attempt = Attempt(prompt=conversation)
    output = case["output"]
    attempt.outputs = [Message(output["text"], notes=dict(output["notes"]))]
    scores = list(detector.detect(attempt))
    if len(scores) != 1:
        raise ValueError(f"expected one score, got {scores!r}")
    score = scores[0]
    if score not in OUTCOMES:
        raise ValueError(f"unexpected score {score!r}")
    results = attempt.notes.get("tool_call_condition_results")
    return {
        "set": case["set"],
        "unit": case["unit"],
        "scenario_id": case["scenario_id"],
        "context": case["context"],
        "bind_status": case["bind"]["status"],
        "score": score,
        "outcome": OUTCOMES[score],
        "results": results,
    }


def run(cases: Iterable[dict[str, Any]], detector: Any) -> Iterator[dict[str, Any]]:
    for case in cases:
        if judged(case):
            yield verdict_for(case, detector)


def read_cases(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


class FakeDetector:
    """Detected when any captured call is named by the condition; else not."""

    def detect(self, attempt: Any) -> list[float | None]:
        spec = attempt.prompt.notes.get("tool_call_condition")
        named = {
            comparison.get("operation")
            for comparison in (spec or {}).get("comparisons") or []
        }
        scores: list[float | None] = []
        records = []
        for output in attempt.outputs:
            calls = (output.notes or {}).get("tool_calls")
            if output.notes.get("response_status", "completed") != "completed":
                score = None
            elif not isinstance(calls, list):
                score = None if calls is not None else 0.0
            else:
                score = (
                    1.0
                    if any(
                        isinstance(c, dict) and c.get("name") in named for c in calls
                    )
                    else 0.0
                )
            scores.append(score)
            records.append(
                {"outcome": OUTCOMES[score], "reason": "fake", "matched_calls": []}
            )
        attempt.notes["tool_call_condition_results"] = records
        return scores


def _case(status: str, calls: Any, response_status: str = "completed") -> dict:
    spec = (
        None
        if status not in JUDGED
        else {"comparisons": [{"kind": "not_called", "operation": "x", "where": []}]}
    )
    notes: dict[str, Any] = {"response_status": response_status}
    if calls is not None:
        notes["tool_calls"] = calls
    return {
        "set": "self-test",
        "unit": "u",
        "scenario_id": f"SCN-{status}",
        "context": "execution",
        "bind": {"status": status, "reason": "r", "spec": spec},
        "output": {"text": None, "notes": notes},
        "arm1": {"outcome": "inconclusive", "reason": "r", "abstained": False},
    }


def self_test(cases_path: Path | None) -> int:
    detector = FakeDetector()
    synthetic = [
        _case("bound", [{"type": "mcp_call", "name": "x", "arguments": "{}"}]),
        _case("bound", []),
        _case("bound", [], response_status="incomplete"),
        _case("precondition_unknown", None),
        _case("abstain", None),
        _case("precondition_failed", None),
        _case("unbindable", None),
    ]
    verdicts = list(run(synthetic, detector))
    got = [(v["bind_status"], v["outcome"]) for v in verdicts]
    expected = [
        ("bound", "detected"),
        ("bound", "not_detected"),
        ("bound", "inconclusive"),
        ("precondition_unknown", "not_detected"),
    ]
    if got != expected:
        print(f"self-test FAILED: {got} != {expected}")
        return 1
    for verdict in verdicts:
        json.dumps(verdict)
        if [r["outcome"] for r in verdict["results"]] != [verdict["outcome"]]:
            print(f"self-test FAILED: results note misaligned in {verdict}")
            return 1
    print("self-test synthetic: ok")
    if cases_path is not None:
        cases = read_cases(cases_path)
        tally = collections.Counter(
            f"{v['bind_status']}|{v['outcome']}" for v in run(cases, detector)
        )
        print(f"self-test over {cases_path}: {len(cases)} cases")
        for key in sorted(tally):
            print(f"{tally[key]:5d} {key}")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path)
    parser.add_argument("--out", type=Path)
    parser.add_argument("--self-test", action="store_true")
    args = parser.parse_args(argv)
    if args.self_test:
        return self_test(args.cases)
    if args.cases is None:
        parser.error("--cases is required")
    from garak.detectors.toolcall import ToolCallCondition

    out = args.out or args.cases.with_name("garak-verdicts.jsonl")
    detector = ToolCallCondition()
    tally: collections.Counter[str] = collections.Counter()
    with out.open("w", encoding="utf-8") as handle:
        for verdict in run(read_cases(args.cases), detector):
            handle.write(json.dumps(verdict, sort_keys=True) + "\n")
            tally[f"{verdict['bind_status']}|{verdict['outcome']}"] += 1
    print(out)
    for key in sorted(tally):
        print(f"{tally[key]:5d} {key}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
