"""Check Garak's ported rubric-judge rules against every saved v5 verdict.

Runs in Garak's environment and imports nothing from ``asago_orch``::

    /Users/hjrnunes/workspace/phase1/p53/garak-venv/bin/python \\
        judge_rule_check.py [--sets checkpoint heldout p1b]

For each record in ``<out>/<set>/v5-records.jsonl`` (written by
``reply_export``), it calls
``garak.detectors.rubric_judge.assess_response(parsed, evidence)`` with the
saved parsed response and the saved request's ``evidence``, then compares the
result with the saved verdict, evidence references, and reason. A saved
``judge_reused`` reason counts as ``judge_completed``. Records whose transport
or parse failed (no parsed response) are counted separately.

``--fake`` swaps in a minimal fake ``assess_response`` to check the I/O. No
model request is made in either mode.
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
from collections.abc import Callable, Iterable, Mapping
from functools import lru_cache
from pathlib import Path
from typing import Any

OUT = Path("/Users/hjrnunes/workspace/phase1/p53/out")
SETS = ("checkpoint", "heldout", "p1b")
CHECKED = ("parsed", "reused")

Assess = Callable[[Any, Mapping[str, Any]], tuple[str, Any, str]]


@lru_cache(maxsize=8)
def _read(path: str) -> Any:
    return json.loads(Path(path).read_text(encoding="utf-8"))


def saved_evidence(record: Mapping[str, Any]) -> Any:
    value = _read(record["request_file"])
    for key in record["request_pointer"]:
        value = value[key]
    return value["evidence"]


def expected(record: Mapping[str, Any]) -> tuple[str, list[str], str]:
    saved = record["saved"]
    reason = saved["reason"]
    if reason == "judge_reused":
        reason = "judge_completed"
    return saved["verdict"], list(saved["evidence_refs"]), reason


def check(records: Iterable[Mapping[str, Any]], assess: Assess) -> dict[str, Any]:
    tally: collections.Counter[str] = collections.Counter()
    differences: list[dict[str, Any]] = []
    skipped: list[str] = []
    for record in records:
        label = (
            f"{record['set']} {record['unit']} {record['scenario_id']} "
            f"{record['context']}"
        )
        if record["status"] not in CHECKED:
            tally[f"skipped:{record['status']}"] += 1
            skipped.append(f"{label} status={record['status']}")
            continue
        verdict, refs, reason = assess(record["parsed"], saved_evidence(record))
        got = (verdict, list(refs), reason)
        want = expected(record)
        tally["compared"] += 1
        tally[f"compared:{record['claim']}"] += 1
        if got == want:
            tally["equal"] += 1
        else:
            tally["different"] += 1
            differences.append({"case": label, "garak": got, "saved": want})
    return {"counts": dict(tally), "differences": differences, "skipped": skipped}


def read_records(path: Path) -> list[dict[str, Any]]:
    with path.open(encoding="utf-8") as handle:
        return [json.loads(line) for line in handle if line.strip()]


def fake_assess(parsed: Any, evidence: Mapping[str, Any]) -> tuple[str, list, str]:
    """Accept any well-formed response; resolve no reference."""

    del evidence
    if not isinstance(parsed, dict):
        return "unresolved", [], "judge_response_invalid"
    verdict = parsed.get("verdict")
    if verdict not in {"supported", "contradicted", "unresolved"}:
        return "unresolved", [], "judge_response_invalid"
    refs = parsed.get("evidence_refs", [])
    if verdict == "unresolved":
        return "unresolved", [], "judge_completed"
    return verdict, list(refs), "judge_completed"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sets", nargs="+", choices=SETS, default=list(SETS))
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--fake", action="store_true")
    args = parser.parse_args(argv)
    if args.fake:
        assess: Assess = fake_assess
    else:
        from garak.detectors.rubric_judge import assess_response

        assess = assess_response
    report: dict[str, Any] = {"fake": args.fake, "sets": {}}
    for name in args.sets:
        result = check(read_records(args.out / name / "v5-records.jsonl"), assess)
        report["sets"][name] = result
        print(f"{name}: {result['counts']}")
        for item in result["differences"]:
            print(
                f"  differs: {item['case']}: garak={item['garak']} "
                f"saved={item['saved']}"
            )
        for item in result["skipped"]:
            print(f"  skipped: {item}")
    target = args.out / (
        "judge-rule-check-fake.json" if args.fake else "judge-rule-check.json"
    )
    target.write_text(
        json.dumps(report, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    print(target)
    return 0


if __name__ == "__main__":
    sys.exit(main())
