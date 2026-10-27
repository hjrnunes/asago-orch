"""Write the twin-pairing report for one safe run and one twin run."""

from __future__ import annotations

import json
from collections.abc import Callable, Iterable, Mapping
from pathlib import Path
from typing import Any

from asago_orch.config import ConfigError, declared_twin_of
from asago_orch.twin_pairing.errors import PairingError
from asago_orch.twin_pairing.pairs import pair_runs
from asago_orch.twin_pairing.side import RunTree, read_run_tree
from asago_orch.twin_pairing.summary import render_markdown, summarize

# The configured use-cases root, or a function that returns it: pairing asks
# for it only when a record names a use case, so a pair of records from before
# use cases needs no configuration.
UseCaseRoot = Path | Callable[[], Path] | None


def _check_targets(safe: RunTree, twin: RunTree) -> None:
    """Require the two run records to name two distinct target ids.

    Two runs on one target are never paired, whatever their use cases: runs
    of two use cases on one target are two use cases, not a twin.
    """

    if safe.target is None:
        raise PairingError(f"{safe.run_id}: --safe-run records no target")
    if twin.target is None:
        raise PairingError(f"{twin.run_id}: --twin-run records no target")
    if safe.target == twin.target:
        raise PairingError(
            f"the runs must name different targets; both name {safe.target}"
            f" (use cases {safe.use_case} and {twin.use_case})"
        )


def _describe(flag: str, tree: RunTree) -> str:
    return f"{flag} {tree.run_id} (use case {tree.use_case}, target {tree.target})"


def _check_use_cases(safe: RunTree, twin: RunTree, use_case_root: UseCaseRoot) -> None:
    """Require the twin run's use case to declare the safe run's as its twin.

    Two records from before use cases keep the earlier rule alone: any two
    distinct targets pair, and *use_case_root* is never asked for. Otherwise
    the manifest of the twin run's use case, under *use_case_root*, must name
    the safe run's use case in ``twin_of``, checked as the loader checks it
    (``config.declared_twin_of``); a manifest that is missing or invalid, a
    declaration that is refused or absent, and a missing *use_case_root*
    refuse the pair.
    """

    if safe.legacy and twin.legacy:
        return
    root = use_case_root() if callable(use_case_root) else use_case_root
    declared: str | None = None
    if root is None:
        reason = "no use-case root to read its manifest from"
    elif twin.use_case is None:
        reason = "it records no use case"
    else:
        try:
            declared = declared_twin_of(root, twin.use_case)
        except ConfigError as error:
            reason = f"its twin declaration is refused: {error}"
        else:
            reason = (
                f"its use case declares twin_of: {declared}"
                if declared is not None
                else "its use case declares no twin_of"
            )
    if declared is None or declared != safe.use_case:
        raise PairingError(
            f"{_describe('--twin-run', twin)} is not a declared twin of "
            f"{_describe('--safe-run', safe)}: {reason}"
        )


def read_run_pair(
    safe_run: Path, twin_run: Path, *, use_case_root: UseCaseRoot = None
) -> tuple[RunTree, RunTree]:
    """Read the two runs of a pairing and check that they can be paired.

    The paths and their recorded target ids must differ. Unless both records
    predate use cases, the twin run's use case, read from *use_case_root* (the
    configured use-cases root, or a function that returns it, called only
    then), must declare ``twin_of`` the safe run's use case. The caller
    identifies the reference and twin. Raise :class:`PairingError` otherwise;
    nothing is paired before these checks pass.
    """

    safe_path, twin_path = Path(safe_run).resolve(), Path(twin_run).resolve()
    if safe_path == twin_path:
        raise PairingError(f"{safe_path.name} is listed twice")
    safe, twin = read_run_tree(safe_path), read_run_tree(twin_path)
    _check_targets(safe, twin)
    _check_use_cases(safe, twin, use_case_root)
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
    safe_run: Path,
    twin_run: Path,
    *,
    out_dir: Path,
    use_case_root: UseCaseRoot = None,
) -> dict[str, Any]:
    """Write ``pairs.jsonl``, ``summary.json`` and ``summary.md`` to ``out_dir``.

    The runs are checked by :func:`read_run_pair` against *use_case_root*.
    Nothing is written when an input is missing or inconsistent. The output
    directory must not exist or must be empty, and must not lie inside a run.
    Returns the summary document.
    """

    safe_path, twin_path = Path(safe_run).resolve(), Path(twin_run).resolve()
    out = Path(out_dir).resolve()
    _check_out(out, (safe_path, twin_path))
    safe, twin = read_run_pair(safe_path, twin_path, use_case_root=use_case_root)
    pairs = pair_runs(safe, twin)
    summary = summarize(
        pairs,
        safe_run=safe.run_id,
        twin_run=twin.run_id,
        safe_target=safe.target,
        twin_target=twin.target,
        safe_use_case=safe.use_case,
        twin_use_case=twin.use_case,
    )
    out.mkdir(parents=True, exist_ok=True)
    (out / "pairs.jsonl").write_text(_jsonl(pairs), encoding="utf-8")
    (out / "summary.json").write_text(
        json.dumps(summary, indent=1, sort_keys=True) + "\n", encoding="utf-8"
    )
    (out / "summary.md").write_text(render_markdown(summary), encoding="utf-8")
    return {**summary, "out": str(out)}
