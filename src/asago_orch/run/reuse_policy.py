"""Which saved runs a run may reuse.

A run reuses a stage that read the target only from a run of the same use
case and target, and only from a run whose target was of the same kind: a
declared target's discover profiles its declared files and a live target's
scans the running agent, so neither output stands in for the other, even
under one target id. A run reuses nothing of a run whose target was of a
kind orch does not know.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from asago_orch.config import (
    DECLARED,
    TARGET_FILE_KEYS,
    TARGET_KINDS,
    ConfigError,
    Stage,
)
from asago_orch.qualification.midojo_entry import TOOL_ID as MIDOJO
from asago_orch.run.adapt import SUMMARY_FILENAME as ADAPT_SUMMARY_FILENAME
from asago_orch.run.carrier_marking import APPLIED as MARKING_APPLIED
from asago_orch.run.carrier_marking import EVIDENCE_FILENAME as MARKING_EVIDENCE
from asago_orch.run.record import (
    STAGE_FILENAME,
    UNRECORDED_STATE,
    RunRecordError,
    read_run,
)

_ADAPT = "adapt"
_DISCOVER = "discover"
_EXECUTE = "execute"
# Hub stages whose output depends on the target whatever their configuration:
# discover and execute run against it, and score's leakage scan reads the
# target's files (the use case's ``used_files()`` include them).
TARGET_STAGES = frozenset({_DISCOVER, _EXECUTE, "score"})
_MANIFEST = "target.yaml"


def recorded_adapt_tools(source_root: Path) -> tuple[str, ...] | None:
    """Return the tools a saved run's adapt record names, or None if unreadable."""

    path = source_root / "stages" / _ADAPT / "output" / ADAPT_SUMMARY_FILENAME
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    tools = record.get("tools") if isinstance(record, dict) else None
    if not isinstance(tools, list) or not all(isinstance(t, str) for t in tools):
        return None
    return tuple(tools)


def target_readers(
    stages: Sequence[Stage],
    extra_argv: Mapping[str, Sequence[str]],
    tools: Sequence[str],
) -> frozenset[str]:
    """Return the stages that read the target in this run's configuration.

    A stage reads the target when one of its templates names a target-owned
    file (``{target:KEY}`` or a ``target_inputs`` key the target supplies),
    when it is a hub stage of :data:`TARGET_STAGES`, or when it is adapt and
    the run compiles for MiDojo.
    """

    return frozenset(
        stage.id
        for stage in stages
        if stage.id in TARGET_STAGES
        or (stage.id == _ADAPT and MIDOJO in tools)
        or set(stage.target_keys(extra_argv.get(stage.id, ()))) & set(TARGET_FILE_KEYS)
    )


def recorded_target_readers(
    source_root: Path, source: Mapping[str, Any], stage_ids: Sequence[str]
) -> frozenset[str]:
    """Return the source run's stages that read the target, or may have.

    The record of the run that produced a stage's output decides, not this
    run's configuration: a stage the source run reused is followed through
    each ``reused_from`` link to that run. A hub stage of
    :data:`TARGET_STAGES` reads the target; so does an adapt stage of a run
    whose ``tools`` name MiDojo or that recorded no tools, and a stage whose
    recorded inputs hold a file of the target's directory other than its
    manifest, which every stage of a run with a use case records. A stage
    whose records cannot rule it out counts too: no readable ``stage.json``
    or input list, no recorded target, or a reuse chain that is broken,
    unreadable or loops. Stages the source run did not record are not copied,
    so they are skipped.
    """

    recorded = source.get("stages") or {}
    return frozenset(
        stage_id
        for stage_id in stage_ids
        if stage_id in recorded
        and (
            stage_id in TARGET_STAGES
            or _produced_reading_target(Path(source_root), source, stage_id)
        )
    )


def _produced_reading_target(root: Path, run: Mapping[str, Any], stage_id: str) -> bool:
    """Follow ``stage_id`` back to the run that produced it and classify it there.

    A run that reused a stage records it from its own configuration, so a
    chain of reuses could otherwise hide that the output read the target.
    """

    seen: set[Path] = set()
    while True:
        key = root.resolve()
        if key in seen:
            return True
        seen.add(key)
        stage_dir = root / "stages" / stage_id
        record = _stage_record(stage_dir)
        if record is None:
            return True
        if record.get("status") != "reused" and record.get("reused_from") is None:
            return (stage_id == _ADAPT and _compiled_for_midojo(run)) or (
                _inputs_read_target(record, _recorded_target_dir(run))
            )
        producer = _producing_run(root, record.get("reused_from"), stage_id)
        if producer is None:
            return True
        root, run = producer


def _stage_record(stage_dir: Path) -> Mapping[str, Any] | None:
    try:
        record = json.loads((stage_dir / STAGE_FILENAME).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return record if isinstance(record, Mapping) else None


def _producing_run(
    root: Path, link: Any, stage_id: str
) -> tuple[Path, Mapping[str, Any]] | None:
    """Return the run a reused stage was copied from, or None when unknown.

    A reuse source lives beside the run that reused it, under its run id.
    """

    if not isinstance(link, Mapping) or link.get("stage", stage_id) != stage_id:
        return None
    run_id = link.get("run_id")
    if not isinstance(run_id, str) or run_id in {"", ".", ".."}:
        return None
    if Path(run_id).name != run_id:
        return None
    source_root = root.parent / run_id
    try:
        source = read_run(source_root)
    except (RunRecordError, ValueError):
        return None
    if source.get("run_id") != run_id or stage_id not in (source.get("stages") or {}):
        return None
    return source_root, source


def _recorded_target_dir(source: Mapping[str, Any]) -> Path | None:
    target = source.get("target")
    if not isinstance(target, Mapping):
        return None
    key, root = target.get("id"), target.get("root")
    if not isinstance(key, str) or not isinstance(root, str):
        return None
    return Path(root) / key


def _compiled_for_midojo(source: Mapping[str, Any]) -> bool:
    tools = source.get("tools")
    return not isinstance(tools, list) or MIDOJO in tools


def _inputs_read_target(record: Mapping[str, Any], target: Path | None) -> bool:
    inputs = record.get("inputs")
    if not isinstance(inputs, list):
        return True
    for item in inputs:
        if not isinstance(item, Mapping) or item.get("kind") != "target_bundle":
            continue
        path = item.get("path")
        if target is None or not isinstance(path, str):
            return True
        if Path(path).is_relative_to(target) and Path(path).name != _MANIFEST:
            return True
    return False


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
    :func:`target_readers` and :func:`recorded_target_readers`); when a copied
    stage read it, the target must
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


def check_reuse_kind_known(*, source_kind: str | None, source: str) -> None:
    """Raise when the source record names a target kind orch does not know.

    ``source_kind`` is what :func:`~asago_orch.run.record.recorded_target_kind`
    reads (None when the record names no target, ``live`` when it names no
    kind). Any other value but one of :data:`~asago_orch.config.TARGET_KINDS`
    is refused whatever the run copies. ``source`` names the source run in the
    message: its run id, or its path when its record names none.
    """

    if source_kind is None or source_kind in TARGET_KINDS:
        return
    raise ConfigError(
        f"cannot reuse run '{source}': its target kind is {source_kind!r}; "
        f"known kinds are {', '.join(TARGET_KINDS)}"
    )


def check_reuse_target_kind(
    *,
    run_kind: str | None,
    source_kind: str | None,
    source_id: str | None,
    reused: Sequence[str],
    readers: frozenset[str],
) -> None:
    """Raise when the source's kind is unknown or a copied reader had another.

    ``run_kind`` is ``live`` or ``declared``; ``source_kind`` is what the
    source record names, refused as :func:`check_reuse_kind_known` refuses it.
    Otherwise a stage that read the target is copied only from a source of the
    run's kind. ``reused`` and ``readers`` are as for
    :func:`check_reuse_use_case`.
    """

    if source_id is None or source_kind is None:
        return
    check_reuse_kind_known(source_kind=source_kind, source=source_id)
    if run_kind is None:
        return
    copied = [stage for stage in reused if stage in readers]
    if copied and source_kind != run_kind:
        raise ConfigError(
            f"cannot reuse run '{source_id}': its target was {source_kind} and "
            f"this run's is {run_kind}; its {copied[0]} output was made from "
            f"the {source_kind} target"
        )


def check_reuse_declared_state(
    *,
    run_kind: str | None,
    run_state: str | None,
    source_kind: str | None,
    source_state: str | None,
    source_id: str | None,
    reused: Sequence[str],
    readers: frozenset[str],
) -> None:
    """Raise when a copied reader was made from other declared state.

    Declared discover writes the target's example state as the runtime context
    that generate, author and evaluate read, so a copied stage that read the
    target is reused only when the source's state is this run's: both declare
    none, or both the same file content. ``run_state`` and ``source_state`` are
    a state file's sha256 or None without state (``source_state`` as
    :func:`~asago_orch.run.record.recorded_declared_state` reads it). A live
    target's runtime context is captured, so live reuse is not checked here;
    a source of the other kind is refused by :func:`check_reuse_target_kind`.
    """

    if source_id is None or run_kind != DECLARED or source_kind != DECLARED:
        return
    copied = [stage for stage in reused if stage in readers]
    if not copied or source_state == run_state:
        return
    if source_state is not None and run_state is not None:
        raise ConfigError(
            f"cannot reuse run '{source_id}': its target's declared state was "
            f"{_state(source_state)} and this run's is {_state(run_state)}; its "
            f"{copied[0]} output was made from the other state"
        )
    raise ConfigError(
        f"cannot reuse run '{source_id}': its target declared "
        f"{_presence(source_state)} and this run's declares {_presence(run_state)}; "
        f"its {copied[0]} output was made {'with' if source_state else 'without'} "
        "declared state"
    )


def check_reuse_declarations(
    *,
    run_digests: Mapping[str, str] | None,
    source_digests: Mapping[str, str] | None,
    source_id: str | None,
    reused: Sequence[str],
    readers: frozenset[str],
) -> None:
    """Raise when a copied reader was made from other declaration files.

    A target's ``tools-list.json`` and ``runtime-spec.yaml`` say what discover
    scans and which tools carry seed slots, and its ``value-facts.json``, when
    it has one, is what the scanner reads into the profile, so a stage that
    read the target is reused only when each file either side recorded has the
    same digest on the other. A file only one side names differs: a source
    from before value facts was scanned without them, so it is refused when
    this run's target has them. A source that recorded no declarations is
    refused too: nothing shows which files its discover scanned, and a run
    from before the record named them may have published its profile before
    discover marked the carriers, every ``attacker_influence`` left
    ``unknown``. The target checkout's commit (``target.revision``) is not
    compared: a source made at another commit, or from a dirty checkout, is
    reused when every digest matches. ``reused`` and ``readers`` are as for
    :func:`check_reuse_use_case`; ``run_digests`` is None for a run without a
    use case, which is not checked.
    """

    if source_id is None or run_digests is None:
        return
    copied = [stage for stage in reused if stage in readers]
    if not copied:
        return
    if source_digests is None:
        raise ConfigError(
            f"cannot reuse run '{source_id}': it records no declaration digests, "
            f"so its {copied[0]} output may predate carrier marking; "
            f"{_RERUN_DISCOVER}"
        )
    for name in sorted(source_digests.keys() | run_digests.keys()):
        then, now = source_digests.get(name), run_digests.get(name)
        if then != now:
            raise ConfigError(
                f"cannot reuse run '{source_id}': its target's {name} was "
                f"{_digest(then)} and this run's is {_digest(now)}; its {copied[0]} "
                "output was made from the other declaration"
            )


def check_reuse_carrier_marking(
    *,
    source_root: Path,
    source: Mapping[str, Any],
    source_id: str | None,
    reused: Sequence[str],
    readers: frozenset[str],
    run_use_case: str | None,
) -> None:
    """Raise when the copied discover output holds an unmarked profile.

    Discover marks the resources each seed slot's carrier reads as
    ``attacker_influence: indirect`` and writes ``carrier-marking.json``
    beside the profile it publishes. Reuse copies that profile byte for byte
    into generate's input, so a source discover output without the evidence,
    or whose status is not ``applied``, is refused: its profile was published
    before discover marked carriers, or unmarked, and generate would read
    every influence as ``unknown``. The copied output holds the evidence of
    the run that produced it, so a reuse chain is checked at its end. Re-marking
    the copy instead would change an output its source's digest records and
    unpair the runtime context bound to the profile's digest. A run without a
    use case (``run_use_case`` None) is not checked; ``reused`` and
    ``readers`` are as for :func:`check_reuse_use_case`.
    """

    if source_id is None or run_use_case is None:
        return
    if _DISCOVER not in reused or _DISCOVER not in readers:
        return
    if _DISCOVER not in (source.get("stages") or {}):
        return
    path = source_root / "stages" / _DISCOVER / "output" / MARKING_EVIDENCE
    try:
        evidence = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        reason = f"its {_DISCOVER} output has no {MARKING_EVIDENCE}"
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        reason = f"its {MARKING_EVIDENCE} is unreadable ({type(error).__name__})"
    else:
        status = evidence.get("status") if isinstance(evidence, Mapping) else None
        if status == MARKING_APPLIED:
            return
        reason = f"its {MARKING_EVIDENCE} status is {status!r}, not {MARKING_APPLIED!r}"
    raise ConfigError(
        f"cannot reuse run '{source_id}': {reason}, so its target profile was "
        f"published without carrier marking; {_RERUN_DISCOVER}"
    )


_RERUN_DISCOVER = (
    "run discover again: start the run from discover (--from discover) or "
    "without --reuse"
)


def _digest(value: str | None) -> str:
    return "missing" if value is None else f"sha256 {value[:12]}"


def _presence(state: str | None) -> str:
    return "no state" if state is None else "state"


def _state(digest: str) -> str:
    if digest == UNRECORDED_STATE:
        return "not recorded"
    return f"sha256 {digest[:12]}"


# Runs recorded before a twin run became a run on its own target id carry this
# key, and their target id names the safe variant they did not run against.
_LEGACY_MODE = "target_mode"


def check_reuse_twin_record(
    stage_ids: Sequence[str],
    *,
    source: Mapping[str, Any],
    source_id: str | None,
    from_stage: str | None,
) -> None:
    """Raise when the run would reuse execute output of an old twin-mode run.

    Such a run's record names the safe target, but its execute ran the
    packages against the unsafe variant, so its receipts belong to no target
    this run can name.
    """

    mode = source.get(_LEGACY_MODE)
    if source_id is None or from_stage is None or mode in (None, "safe"):
        return
    if _EXECUTE not in stage_ids or from_stage not in stage_ids:
        return
    if stage_ids.index(from_stage) <= stage_ids.index(_EXECUTE):
        return
    raise ConfigError(
        f"cannot reuse run '{source_id}': it is a {mode}-mode run, whose "
        f"{_EXECUTE} output ran against another target than its record names"
    )
