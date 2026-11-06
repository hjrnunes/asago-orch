"""Run the offline re-judge: read the runs, compare and write the report."""

from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path

from asago_orch.rejudge.compare import compare_runs
from asago_orch.rejudge.reader import read_runs
from asago_orch.rejudge.shape import EXPLANATIONS, RejudgeError
from asago_orch.rejudge.write import write_report


def run_rejudge(
    run_dirs: Sequence[Path],
    *,
    out: Path,
    runs_dir: Path,
    offline: bool,
) -> int:
    """Re-parse the runs' saved replies, write the documents and return the exit code.

    The exit code is 1 when an unexplained difference exists, 0 otherwise.
    """

    if not offline:
        raise RejudgeError(
            "rejudge supports --offline only in this build; pass --offline"
        )
    names: set[str] = set()
    for run_dir in run_dirs:
        name = Path(run_dir).name
        if name in names:
            raise RejudgeError(f"{name} is listed twice")
        names.add(name)
    comparison = compare_runs(read_runs(run_dirs))
    summary = write_report(comparison, out, runs_dir=runs_dir, offline=True)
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
    print(f"out: {summary['out']}")
    return 0 if summary["unexplained"] == 0 else 1
