"""Run the re-judge: read the runs, compare, call the new judge and write.

A plain ``--offline`` run re-parses the saved replies only. With a judge
profile the command sends every saved judge request to the new judge, within
the call cap and the cache, and writes the new judge's fields beside the
re-parse. Re-judging is a deliberate second judge, not a replay: the strict
replay of graded judgements lives in midojo-spec and MiDojo's
``RecordedJudge``; orch's two consumers of saved judge records are this
reader and score's ``--judge-reuse``, which reuses a saved raw reply only
under the same judge identity.
"""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Any

from asago_orch.rejudge.call import (
    REPORT_STATUSES,
    JudgeOptions,
    plan_judge,
    run_judge,
)
from asago_orch.rejudge.compare import Comparison, compare_runs
from asago_orch.rejudge.reader import read_runs
from asago_orch.rejudge.shape import EXPLANATIONS, RejudgeError
from asago_orch.rejudge.write import write_report


def run_rejudge(
    run_dirs: Sequence[Path],
    *,
    out: Path | None,
    runs_dir: Path,
    offline: bool,
    judge: JudgeOptions | None = None,
) -> int:
    """Re-parse the runs' replies, write the documents and return the exit code.

    ``judge`` names the endpoint and the caps of a live or cached run; without
    it the command only re-parses. The exit code is 1 when an unexplained
    difference exists, 0 otherwise.
    """

    if not offline and judge is None:
        raise RejudgeError(
            "rejudge needs --offline (re-parse the saved replies) or "
            "--judge-profile NAME (call a new judge)"
        )
    names: set[str] = set()
    for run_dir in run_dirs:
        name = Path(run_dir).name
        if name in names:
            raise RejudgeError(f"{name} is listed twice")
        names.add(name)
    comparison = compare_runs(read_runs(run_dirs))
    if judge is not None:
        return _run_judged(
            comparison, out, runs_dir=runs_dir, offline=offline, judge=judge
        )
    if out is None:
        raise RejudgeError("--out is required unless --dry-run is given")
    summary = write_report(comparison, out, runs_dir=runs_dir, offline=True)
    _print_counts(summary)
    print(f"out: {summary['out']}")
    return 0 if summary["unexplained"] == 0 else 1


def _run_judged(
    comparison: Comparison,
    out: Path | None,
    *,
    runs_dir: Path,
    offline: bool,
    judge: JudgeOptions,
) -> int:
    plan = plan_judge(comparison, judge=judge, offline=offline)
    if judge.dry_run:
        print(f"judge profile: {judge.profile}")
        print(f"judge model: {judge.model}")
        print(f"planned calls: {plan.planned_calls}")
        print(f"cache hits: {plan.cache_hits}")
        print("out: none (--dry-run writes no file)")
        return 0
    if out is None:
        raise RejudgeError("--out is required unless --dry-run is given")
    report = run_judge(plan, judge=judge)
    summary = write_report(
        comparison, out, runs_dir=runs_dir, offline=offline, judge=report
    )
    _print_counts(summary)
    print(f"calls: {report.calls_made}")
    print(f"cache hits: {report.cache_hits}")
    _print_judge_counts(summary)
    print(f"out: {summary['out']}")
    return 0 if summary["unexplained"] == 0 else 1


def _print_judge_counts(summary: dict[str, Any]) -> None:
    """Print the new judge's row and item tallies, after the re-parse counts."""

    block = summary["judge"]
    for status in REPORT_STATUSES:
        print(f"judge rows {status}: {block['rows_by_status'][status]}")
    items = block["item_agreement"]
    print(f"judge items agree: {items['agree']}")
    print(f"judge items differ: {items['differ']}")
    print(f"judge items not compared: {items['not_compared']}")


def _print_counts(summary: dict[str, Any]) -> None:
    print(f"runs: {summary['runs']}")
    print(f"rows: {summary['rows']}")
    print(f"items: {summary['items']}")
    print(f"equal: {summary['equal']}")
    print(f"different: {summary['different']}")
    print(f"not_comparable: {summary['not_comparable']}")
    print(f"no_reply: {summary['no_reply']}")
    print(f"unreadable_request: {summary['unreadable_request']}")
    for name in EXPLANATIONS:
        print(f"{name}: {summary['rows_by_explanation'][name]}")
    print(f"unexplained: {summary['unexplained']}")
