"""Which runs may use the twin target mode, and which saved runs they may reuse.

A twin run re-executes the packages of a saved run against the unsafe twin
target. It starts at adapt or execute, reuses the earlier stages, and stops at
execute: score never reads a twin run. A run reuses the execute output or later
stages of a saved run only when both runs have the same target mode, so a safe
run never inherits twin receipts and a twin run never inherits safe ones.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from asago_orch.config import TARGET_FILE_KEYS, ConfigError, Stage
from asago_orch.target_mode import TWIN

_ADAPT = "adapt"
_EXECUTE = "execute"


def _starts(first: str) -> str:
    return first + (f" or {_EXECUTE}" if first != _EXECUTE else "")


def _check_start(stage_ids: Sequence[str], from_stage: str | None, first: str) -> None:
    if from_stage is None:
        raise ConfigError(
            f"--target-mode {TWIN} requires --from {first}"
            + (f" or --from {_EXECUTE}" if first != _EXECUTE else "")
            + " with --reuse"
        )
    if from_stage not in stage_ids or not (
        stage_ids.index(first)
        <= stage_ids.index(from_stage)
        <= stage_ids.index(_EXECUTE)
    ):
        raise ConfigError(
            f"--target-mode {TWIN} cannot start at '{from_stage}'; "
            f"start at {_starts(first)}"
        )


def _check_end(stage_ids: Sequence[str], to_stage: str | None) -> str:
    if to_stage is None:
        return _EXECUTE
    if to_stage in stage_ids and stage_ids.index(to_stage) > stage_ids.index(_EXECUTE):
        raise ConfigError(
            f"--target-mode {TWIN} stops at {_EXECUTE}; --to {to_stage} is refused"
        )
    return to_stage


def check_twin_range(
    stage_ids: Sequence[str],
    from_stage: str | None,
    to_stage: str | None,
    reuse: str | None,
) -> str:
    """Return the last stage of a twin run, or raise when the range is refused."""

    if _EXECUTE not in stage_ids:
        raise ConfigError("--target-mode twin needs the execute stage")
    _check_start(stage_ids, from_stage, _ADAPT if _ADAPT in stage_ids else _EXECUTE)
    if not reuse:
        raise ConfigError(
            f"--target-mode {TWIN} requires --reuse: "
            "it runs the packages of a saved run"
        )
    return _check_end(stage_ids, to_stage)


def target_readers(
    stages: Sequence[Stage],
    in_process: Mapping[str, Any],
    extra_argv: Mapping[str, Sequence[str]],
) -> frozenset[str]:
    """Return the ids of the stages whose output depends on the target.

    A stage reads the target when one of its inputs is a target-owned file (a
    ``{target:KEY}`` placeholder or ``target_inputs`` key the target supplies),
    or when its in-process runner says so for the run's tools.
    """

    readers = set()
    for stage in stages:
        keys = stage.target_keys(extra_argv.get(stage.id, ()))
        runner = in_process.get(stage.id)
        reads = getattr(runner, "reads_target", None)
        if set(keys) & set(TARGET_FILE_KEYS) or (reads is not None and reads(stage)):
            readers.add(stage.id)
    return frozenset(readers)


def check_reuse_use_case(
    *,
    run_use_case: str | None,
    run_target: str | None,
    source_use_case: str | None,
    source_target: str | None,
    source_id: str | None,
    reused: Sequence[str],
    readers: frozenset[str],
) -> None:
    """Raise when the saved run belongs to another use case or target (D405).

    Output digests show a copied stage is intact, not that it was produced for
    the requested use case. A source whose record names no use case cannot
    show that either, so it is refused too. ``reused`` names the stages the
    run copies and ``readers`` the stages that read the target (see
    :func:`target_readers`); when a copied stage read it, the target must
    match too, because a use case's file may since name another target.
    """

    if source_id is None:
        return
    if source_use_case is None:
        if run_use_case is None:
            return
        raise ConfigError(f"cannot reuse run '{source_id}': it records no use case")
    if source_use_case != run_use_case:
        this = (
            f"this run's is '{run_use_case}'"
            if run_use_case
            else "this run names no use case"
        )
        raise ConfigError(
            f"cannot reuse run '{source_id}': its use case is "
            f"'{source_use_case}' and {this}"
        )
    copied = [stage for stage in reused if stage in readers]
    if copied and source_target != run_target:
        raise ConfigError(
            f"cannot reuse run '{source_id}': its target is '{source_target}' and "
            f"this run's is '{run_target}'; its {copied[0]} output belongs to "
            "its target"
        )


def check_reuse_source(
    stage_ids: Sequence[str],
    *,
    run_mode: str,
    source_mode: str,
    source_id: str | None,
    from_stage: str | None,
) -> None:
    """Raise when the run would reuse execute output of another target mode."""

    if source_id is None or from_stage is None or source_mode == run_mode:
        return
    if _EXECUTE not in stage_ids or from_stage not in stage_ids:
        return
    if stage_ids.index(from_stage) <= stage_ids.index(_EXECUTE):
        return
    raise ConfigError(
        f"cannot reuse run '{source_id}': its target mode is '{source_mode}' and "
        f"this run's is '{run_mode}'; its {_EXECUTE} output is not input to a "
        f"{run_mode} run"
    )
