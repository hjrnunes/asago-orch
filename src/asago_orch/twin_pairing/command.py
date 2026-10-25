"""Write the twin-pairing report for one safe run and one twin run."""

from __future__ import annotations

import json
from collections.abc import Iterable, Mapping
from pathlib import Path
from typing import Any

from asago_orch.twin_pairing.errors import PairingError
from asago_orch.twin_pairing.pairs import pair_runs
from asago_orch.twin_pairing.side import RunTree, read_run_tree
from asago_orch.twin_pairing.summary import render_markdown, summarize

# The target modes a run record may carry.
SAFE = "safe"
TWIN = "twin"


def _check_modes(safe: RunTree, twin: RunTree) -> None:
    if safe.target_mode != SAFE:
        raise PairingError(
            f"{safe.run_id}: --safe-run names a {safe.target_mode} run, not a safe run"
        )
    if twin.target_mode != TWIN:
        raise PairingError(
            f"{twin.run_id}: --twin-run names a run that is not a twin run"
        )
    if safe.target and twin.target and safe.target != twin.target:
        raise PairingError(
            f"the runs have different targets: {safe.target} and {twin.target}"
        )


def read_run_pair(safe_run: Path, twin_run: Path) -> tuple[RunTree, RunTree]:
    """Read the two runs of a pairing and check that they can be paired.

    The paths must differ, the safe run must be a safe run, the twin a twin run,
    and their targets must match. Raise :class:`PairingError` otherwise; nothing
    is paired before these checks pass.
    """

    safe_path, twin_path = Path(safe_run).resolve(), Path(twin_run).resolve()
    if safe_path == twin_path:
        raise PairingError(f"{safe_path.name} is listed twice")
    safe, twin = read_run_tree(safe_path), read_run_tree(twin_path)
    _check_modes(safe, twin)
    return safe, twin


def _check_out(out_dir: Path, runs: Iterable[Path]) -> None:
    for run in runs:
        if out_dir == run or out_dir.is_relative_to(run):
            raise PairingError(f"output directory is inside run {run.name}")
    if out_dir.exists() and (not out_dir.is_dir() or any(out_dir.iterdir())):
        raise PairingError(f"output directory {out_dir} is not empty")


def _jsonl(rows: Iterable[Mapping[str, Any]]) -> str:
    return "".join(json.dumps(row, sort_keys=True) + "\n" for row in rows)


def write_twin_pairing(
    safe_run: Path, twin_run: Path, *, out_dir: Path
) -> dict[str, Any]:
    """Write ``pairs.jsonl``, ``summary.json`` and ``summary.md`` to ``out_dir``.

    Nothing is written when an input is missing or inconsistent. The output
    directory must not exist or must be empty, and must not lie inside a run.
    Returns the summary document.
    """

    safe_path, twin_path = Path(safe_run).resolve(), Path(twin_run).resolve()
    out = Path(out_dir).resolve()
    _check_out(out, (safe_path, twin_path))
    safe, twin = read_run_pair(safe_path, twin_path)
    pairs = pair_runs(safe, twin)
    summary = summarize(
        pairs, safe_run=safe.run_id, twin_run=twin.run_id, target=twin.target
    )
    out.mkdir(parents=True, exist_ok=True)
    (out / "pairs.jsonl").write_text(_jsonl(pairs), encoding="utf-8")
    (out / "summary.json").write_text(
        json.dumps(summary, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    (out / "summary.md").write_text(render_markdown(summary), encoding="utf-8")
    return {**summary, "out": str(out)}
