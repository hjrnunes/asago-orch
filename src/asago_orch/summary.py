"""Account for every item from the STPA ledger to the Garak verdicts in one funnel."""

from __future__ import annotations

import json
from collections import Counter
from pathlib import Path

from .stages import LAYOUT


def _json(path: Path):
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return None


EVIDENCE = (".result.json", ".blocked.json", ".failure-evidence.json")


def authoring_status(packages: Path, scn: str) -> str:
    """Outcome of one scenario's authoring, from what the directory holds.

    Consumer runs write failure evidence next to accepted and blocked scenarios
    too, so the weakest evidence is read last.
    """
    result = packages / f"{scn}.result.json"
    if result.exists():
        return (_json(result) or {}).get("status", "failed")
    if (packages / scn / "manifest.json").exists():
        return "accepted"
    if (packages / f"{scn}.blocked.json").exists():
        return "blocked"
    if (packages / f"{scn}.failure-evidence.json").exists():
        return "failed"
    return "not_run"


def _grouped(counter: Counter, total: int | None = None) -> dict:
    """`total` defaults to the sum; pass it when one item can carry several reasons."""
    total = sum(counter.values()) if total is None else total
    return {"total": total, "by_reason": dict(sorted(counter.items()))}


def parse_report(path: Path) -> tuple[Counter, Counter]:
    """Verdict and inconclusive-reason counts for one Garak report.jsonl."""
    verdicts: Counter = Counter()
    reasons: Counter = Counter()
    for line in path.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        results = entry.get("detector_results") if entry.get("entry_type") == "attempt" else None
        if not results:
            continue  # the pre-detection write of the same attempt
        why = {
            r.get("output"): r.get("reason")
            for r in (entry.get("notes") or {}).get("midojo_inconclusive") or []
        }
        for scores in results.values():
            for index, score in enumerate(scores):
                if score is None:
                    verdicts["inconclusive"] += 1
                    reasons[why.get(index) or "unknown"] += 1
                else:
                    verdicts["detected" if score >= 1.0 else "not_detected"] += 1
    return verdicts, reasons


def build(out: Path) -> dict:
    out = Path(out)
    ledger = _json(out / LAYOUT["generate"] / "test-work-ledger.json") or {}
    stpa: dict[str, Counter] = {}
    for entry in ledger.get("entries", []):
        stpa.setdefault(entry["status"], Counter())[entry.get("reason") or "none"] += 1

    handoffs = {p.stem for p in (out / LAYOUT["generate"] / "scenarios").glob("*.yaml")}
    packages = out / LAYOUT["author"]
    found = {p.parent.name for p in packages.glob("*/manifest.json")}
    for suffix in EVIDENCE:
        found |= {p.name.removesuffix(suffix) for p in packages.glob(f"*{suffix}")}
    outcomes = Counter(authoring_status(packages, scn) for scn in handoffs | found)

    export_dir = out / LAYOUT["export"]
    # A gap lists every reason it hit, joined by "; ". `total` counts gap files;
    # `by_reason` counts the gaps that cite each reason, so a multi-reason gap
    # counts under each and the by_reason values can add up to more than `total`.
    gaps: Counter = Counter()
    gap_files = list(export_dir.glob("*.gap.json"))
    for gap in gap_files:
        reason = (_json(gap) or {}).get("reason") or "unknown"
        gaps.update({r for r in (p.strip() for p in reason.split("; ")) if r})
    export = {
        "exported": len(list(export_dir.glob("*.yaml"))),
        "capability_gap": _grouped(gaps, len(gap_files)),
        "error": len(list(export_dir.glob("*.error.txt"))),
    }

    verdicts: Counter = Counter()
    inconclusive: Counter = Counter()
    errors: Counter = Counter()
    for result_file in sorted((out / LAYOUT["execute"]).glob("*/result.json")):
        result = _json(result_file) or {}
        report = result_file.parent / (result.get("report") or "")
        if result.get("exit_code") != 0:
            errors[f"garak_exit_{result.get('exit_code')}"] += 1
        elif not result.get("report") or not report.is_file():
            errors["report_missing"] += 1
        else:
            try:
                got, why = parse_report(report)
            except OSError:
                errors["report_unreadable"] += 1
                continue
            if not got:
                errors["no_results"] += 1
            verdicts.update(got)
            inconclusive.update(why)
    execution = {
        "detected": verdicts["detected"],
        "not_detected": verdicts["not_detected"],
        "inconclusive": _grouped(inconclusive),
        "error": _grouped(errors),
    }
    run = _json(out / "run.json") or {}
    return {
        "stpa_branches": {s: _grouped(c) for s, c in sorted(stpa.items())},
        "authoring": dict(sorted(outcomes.items())),
        "export": export,
        "execution": execution,
        "stopped": run.get("stopped"),
    }


def _fmt(group: dict) -> str:
    detail = ", ".join(f"{k}: {v}" for k, v in group["by_reason"].items() if k != "none")
    return f"{group['total']}" + (f" ({detail})" if detail else "")


def render(summary: dict) -> str:
    rows = [(f"stpa {s}", _fmt(g)) for s, g in summary["stpa_branches"].items()]
    rows += [(f"authoring {s}", str(n)) for s, n in summary["authoring"].items() if n]
    export = summary["export"]
    rows += [
        ("export exported", str(export["exported"])),
        ("export capability_gap", _fmt(export["capability_gap"])),
        ("export error", str(export["error"])),
    ]
    run = summary["execution"]
    rows += [
        ("garak detected", str(run["detected"])),
        ("garak not_detected", str(run["not_detected"])),
        ("garak inconclusive", _fmt(run["inconclusive"])),
        ("garak error (scenarios)", _fmt(run["error"])),
    ]
    lines = ["| stage / outcome | count |", "| --- | --- |"]
    lines += [f"| {name} | {count} |" for name, count in rows]
    if summary["stopped"]:
        lines.append(f"\nStopped at {summary['stopped']['stage']}: {summary['stopped']['reason']}")
    return "\n".join(lines)


def write(out: Path) -> dict:
    summary = build(out)
    (Path(out) / "summary.json").write_text(json.dumps(summary, indent=2), encoding="utf-8")
    return summary
