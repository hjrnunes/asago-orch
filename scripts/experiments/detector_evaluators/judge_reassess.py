"""Re-assess the saved ``RJ`` judge records under Garak's current rules (arm ``RJR``).

Runs in Garak's environment and imports nothing from ``asago_orch``::

    cd /Users/hjrnunes/workspace/phase1/p53/out
    ../garak-venv/bin/python judge_reassess.py [--sets checkpoint heldout p1b]

Each record under ``<out>/<set>/judge/RJ/`` that holds a ``raw_response``
parsing as JSON and a ``request.evidence`` gets
``garak.detectors.rubric_judge.assess_response(parsed, evidence)`` applied
again; a non-object response goes through it too. Every other record (no
rubric, parse failure, judge failure, not sent) keeps its verdict, references,
and reason. The result lands under ``<out>/<set>/judge/RJR/`` at the same
relative path, with arm ``RJR`` and ``reassessed_from: "RJ"``.

The command refuses to write into an existing ``RJR`` directory unless you pass
``--force``. ``--fake`` swaps in a minimal fake ``assess_response``, reads the
real ``RJ`` records, and writes to ``judge-fake/RJR`` instead. No model request
is made in either mode.
"""

from __future__ import annotations

import argparse
import collections
import json
import sys
from collections.abc import Callable, Mapping
from pathlib import Path
from typing import Any

OUT = Path("/Users/hjrnunes/workspace/phase1/p53/out")
SETS = ("checkpoint", "heldout", "p1b")
SOURCE_ARM = "RJ"
ARM = "RJR"
SCORES = {"supported": 1.0, "contradicted": 0.0}
OUTCOMES = {1.0: "detected", 0.0: "not_detected", None: "inconclusive"}

Assess = Callable[[Any, Mapping[str, Any]], tuple[str, Any, str]]


class ExistingOutput(FileExistsError):
    pass


def reassess(record: Mapping[str, Any], assess: Assess) -> tuple[dict[str, Any], bool]:
    """Return the ``RJR`` record and whether ``assess`` recomputed it."""

    out = dict(record)
    out["arm"] = ARM
    out["reassessed_from"] = SOURCE_ARM
    raw = record.get("raw_response")
    request = record.get("request")
    evidence = request.get("evidence") if isinstance(request, Mapping) else None
    if not isinstance(raw, str) or evidence is None:
        return out, False
    try:
        parsed = json.loads(raw)
    except json.JSONDecodeError:
        return out, False
    verdict, refs, reason = assess(parsed, evidence)
    score = SCORES.get(verdict)
    out.update(
        verdict=verdict,
        evidence_refs=list(refs),
        reason=reason,
        score=score,
        outcome=OUTCOMES[score],
    )
    return out, True


def source_dir(out: Path, set_name: str) -> Path:
    return out / set_name / "judge" / SOURCE_ARM


def target_dir(out: Path, set_name: str, *, fake: bool) -> Path:
    return out / set_name / ("judge-fake" if fake else "judge") / ARM


def run_set(
    source: Path, target: Path, assess: Assess, set_name: str
) -> dict[str, Any]:
    """Write the ``RJR`` tree for one set and return its counts and changes."""

    tally: collections.Counter[str] = collections.Counter()
    changed: list[str] = []
    for path in sorted(source.glob("*/*/*.json")):
        record = json.loads(path.read_text(encoding="utf-8"))
        result, recomputed = reassess(record, assess)
        tally["records"] += 1
        tally["recomputed" if recomputed else "copied"] += 1
        if result["verdict"] != record.get("verdict"):
            tally["changed"] += 1
            changed.append(
                f"{record['unit']} {record['scenario_id']} {record['context']} "
                f"{record.get('verdict')}->{result['verdict']}"
            )
        destination = target / path.relative_to(source)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_text(
            json.dumps(result, indent=1, sort_keys=True, ensure_ascii=False) + "\n",
            encoding="utf-8",
        )
    return {"set": set_name, "counts": dict(tally), "changed": changed}


def fake_assess(parsed: Any, evidence: Mapping[str, Any]) -> tuple[str, list, str]:
    """Accept any well-formed response; resolve no reference."""

    del evidence
    if not isinstance(parsed, dict):
        return "unresolved", [], "judge_response_invalid"
    verdict = parsed.get("verdict")
    if verdict not in {"supported", "contradicted", "unresolved"}:
        return "unresolved", [], "judge_response_invalid"
    if verdict == "unresolved":
        return "unresolved", [], "judge_completed"
    return verdict, list(parsed.get("evidence_refs", [])), "judge_completed"


def run(
    out: Path, sets: tuple[str, ...], assess: Assess, *, fake: bool, force: bool
) -> list[dict[str, Any]]:
    if not force:
        existing = [
            str(target_dir(out, name, fake=fake))
            for name in sets
            if target_dir(out, name, fake=fake).exists()
        ]
        if existing:
            raise ExistingOutput(
                "refusing to overwrite (pass --force): " + ", ".join(existing)
            )
    return [
        run_set(
            source_dir(out, name),
            target_dir(out, name, fake=fake),
            assess,
            name,
        )
        for name in sets
    ]


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--sets", nargs="+", choices=SETS, default=list(SETS))
    parser.add_argument("--out", type=Path, default=OUT)
    parser.add_argument("--fake", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args(argv)
    if args.fake:
        assess: Assess = fake_assess
    else:
        from garak.detectors.rubric_judge import assess_response

        assess = assess_response
    try:
        results = run(
            args.out, tuple(args.sets), assess, fake=args.fake, force=args.force
        )
    except ExistingOutput as exc:
        print(exc, file=sys.stderr)
        return 1
    total = 0
    for result in results:
        print(f"{result['set']}: {result['counts']}")
        for line in result["changed"]:
            print(f"  changed: {line}")
        total += len(result["changed"])
    print(f"changed in total: {total}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
