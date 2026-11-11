"""Which saved runs a run may reuse.

A run reuses a stage that read the target only from a run of the same use
case and target, and only from a run whose target was of the same kind: a
declared target's discover profiles its declared files and a live target's
scans the running agent, so neither output stands in for the other, even
under one target id. A run reuses nothing of a run whose target was of a
kind orch does not know. The one exception is the twin boundary: a run whose
use case declares ``twin_of`` the source's use case may reuse the stages
before ``adapt`` from it and execute them against its own target (see
:func:`twin_reuse`).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any

from asago_orch.config import (
    DECLARED,
    TARGET_FILE_KEYS,
    TARGET_KINDS,
    ConfigError,
    Stage,
)
from asago_orch.run.adapt import SUMMARY_FILENAME as ADAPT_SUMMARY_FILENAME
from asago_orch.run.carrier_marking import APPLIED as MARKING_APPLIED
from asago_orch.run.carrier_marking import EVIDENCE_FILENAME as MARKING_EVIDENCE
from asago_orch.run.record import (
    STAGE_FILENAME,
    UNRECORDED_STATE,
    RunRecordError,
    read_run,
)

if TYPE_CHECKING:
    from asago_orch.config import UseCase

_ADAPT = "adapt"
_DISCOVER = "discover"
_EXECUTE = "execute"
# The tool id a saved run's adapt record may name: its compile read the
# target's config, so the run's adapt output is target-bound. The tool is
# gone, but a recorded run may still have selected it.
_MIDOJO = "midojo"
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
    file (``{target:KEY}`` or a ``target_inputs`` key the target supplies) or
    when it is a hub stage of :data:`TARGET_STAGES`.
    """

    return frozenset(
        stage.id
        for stage in stages
        if stage.id in TARGET_STAGES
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
    """Say whether a recorded run's adapt compiled for a target-reading tool.

    The MiDojo tool read the target's config in its compile, and a recorded
    run whose adapt record names no tools may have selected it, so its adapt
    output stays target-bound.
    """

    tools = source.get("tools")
    return not isinstance(tools, list) or _MIDOJO in tools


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


def twin_reuse(run_use_case: UseCase | None, source_use_case: str | None) -> bool:
    """Return whether the run reuses the source run across the twin boundary.

    True only when this run's use case declares ``twin_of`` the source's use
    case (the run's ``twin_of``, not the source's, decides the direction: a
    twin run may reuse its base's stages, and a base run never reuses a
    twin's). A source that records no use case is never a twin.
    """

    return (
        run_use_case is not None
        and source_use_case is not None
        and run_use_case.twin_of == source_use_case
    )


def check_reuse_use_case(
    *,
    run_use_case: str | None,
    run_target: str | None,
    source_use_case: str | None,
    source_target: str | None,
    source_id: str | None,
    reused: Sequence[str],
    readers: frozenset[str],
    across_twin: bool = False,
) -> None:
    """Raise when the saved run belongs to another use case or target (D405).

    Output digests show a copied stage is intact, not that it was produced for
    the requested use case. A source whose record names no use case cannot
    show that either, so it is refused too. ``reused`` names the stages the
    run copies and ``readers`` the stages that read the target (see
    :func:`target_readers` and :func:`recorded_target_readers`); when a copied
    stage read it, the target must
    match too, because a use case's file may since name another target.
    With ``across_twin`` (see :func:`twin_reuse`), the use case may differ by
    the declared twin and a copied reader's target with it, so the twin run
    executes the same packages against its own target: the target divergence
    is recorded in ``run.json`` instead, and every other mismatch stays
    refused.
    """

    if source_id is None:
        return
    if source_use_case is None:
        if run_use_case is None:
            return
        raise ConfigError(f"cannot reuse run '{source_id}': it records no use case")
    if source_use_case != run_use_case and not across_twin:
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
    if copied and source_target != run_target and not across_twin:
        raise ConfigError(
            f"cannot reuse run '{source_id}': its target is '{source_target}' and "
            f"this run's is '{run_target}'; its {copied[0]} output belongs to "
            "its target"
        )


def check_reuse_twin_boundary(
    *,
    source_id: str | None,
    reused: Sequence[str],
    stage_ids: Sequence[str],
) -> None:
    """Raise when a twin run would copy ``adapt`` or a later stage.

    Across the twin boundary, only the stages before ``adapt`` may be copied:
    adapt's compile inputs and execute's receipts must belong to the target
    the run record names, so the twin run re-compiles for its own target
    instead of copying the base's adapt output. ``reused`` names the stages
    the run copies, in ``stage_ids`` order; the refusal names the first
    offending one, ``adapt`` included.
    """

    if source_id is None:
        return
    boundary = stage_ids.index(_ADAPT)
    copied = [stage for stage in reused if stage_ids.index(stage) >= boundary]
    if copied:
        raise ConfigError(
            f"cannot reuse run '{source_id}': across the twin boundary only the "
            f"stages before {_ADAPT} may be reused, and it would copy its "
            f"{copied[0]} output; start the run from {_ADAPT} or later"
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
    exempt: Sequence[str] = (),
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
    use case, which is not checked. A file named in ``exempt`` is not
    compared: a twin target's ``runtime-spec.yaml`` lists the unsafe variant's
    seed records by design, and the twin acceptance check
    (:func:`check_reuse_twin_seeds`) reads the run's own contract instead.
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
    skip = set(exempt)
    for name in sorted((source_digests.keys() | run_digests.keys()) - skip):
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


# The package member that carries a planted seed, and its stage.
_SEED_MEMBER = "seed.json"
_AUTHOR = "author"
_PACKAGE_MANIFEST = "manifest.json"


def check_reuse_twin_seeds(
    *,
    source_root: Path,
    source_id: str | None,
    run_use_case: UseCase | None,
    scenarios: Sequence[str] = (),
) -> None:
    """Raise when a reused package seed names no slot or record of the twin target.

    A twin run copies the base's author output and executes it against its own
    target, so every package the run executes must plant its items in slots
    that target's runtime contract declares, with records it holds: the seed
    slot ids and their records differ between variants by design
    (``runtime-spec.yaml`` is exempt from digest equality for exactly that).
    The check reads the run's own contract, the recorded run input
    (``use_case.file("runtime_contract")``), and each seed the source author
    output holds: the slot id must exist in the contract's ``seed_slots`` and
    the item's ``record_ref`` be one of that slot's records, and the seed's
    ``carrier_operation`` must be the slot's. ``scenarios`` narrows the check
    to the packages the run executes (``--scenario``); without it, every
    package seed in the source's author output is checked. A package without
    a seed plants nothing and passes.
    """

    if source_id is None or run_use_case is None:
        return
    author_output = source_root / "stages" / _AUTHOR / "output"
    if not author_output.is_dir():
        return
    contract = _twin_contract(run_use_case)
    packages = sorted(
        path
        for path in author_output.iterdir()
        if path.is_dir() and (path / _PACKAGE_MANIFEST).is_file()
    )
    if scenarios:
        wanted = set(scenarios)
        packages = [path for path in packages if path.name in wanted]
    for package in packages:
        _check_package_seed(package, contract, source_id)


def _twin_contract(run_use_case: UseCase) -> Mapping[str, Any]:
    """Return the run's target runtime contract, or raise when it is unreadable."""

    path = run_use_case.file("runtime_contract")
    try:
        contract = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ConfigError(
            f"cannot read the runtime contract of target "
            f"'{run_use_case.target.key}': {path}: {type(error).__name__}"
        ) from error
    if not isinstance(contract, Mapping):
        raise ConfigError(
            f"the runtime contract of target '{run_use_case.target.key}' is not "
            f"a JSON object: {path}"
        )
    return contract


def _check_package_seed(
    package: Path, contract: Mapping[str, Any], source_id: str
) -> None:
    """Raise when ``package``'s seed plants outside the contract's slots."""

    path = package / _SEED_MEMBER
    if not path.is_file():
        return
    try:
        seed = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ConfigError(
            f"cannot reuse run '{source_id}': package {package.name} has an "
            f"unreadable {_SEED_MEMBER} ({type(error).__name__})"
        ) from error
    if not isinstance(seed, Mapping):
        raise ConfigError(
            f"cannot reuse run '{source_id}': package {package.name} has a "
            f"{_SEED_MEMBER} that is not a JSON object"
        )
    slots = _contract_slots(contract)
    carrier = seed.get("carrier_operation")
    for index, item in enumerate(_seed_items(seed)):
        _check_seed_item(package.name, index, item, slots, carrier, source_id)


def _seed_items(seed: Mapping[str, Any]) -> list[Any]:
    items = seed.get("items")
    return items if isinstance(items, list) else []


def _contract_slots(contract: Mapping[str, Any]) -> dict[str, Any]:
    """Return the contract's seed slots by id; an absent or malformed list is empty."""

    slots = contract.get("seed_slots")
    if not isinstance(slots, list):
        return {}
    return {
        slot["id"]: slot
        for slot in slots
        if isinstance(slot, Mapping) and isinstance(slot.get("id"), str)
    }


def _check_seed_item(
    package: str,
    index: int,
    item: Any,
    slots: Mapping[str, Any],
    carrier: Any,
    source_id: str,
) -> None:
    """Raise when one seed item plants outside its slot, naming package and item."""

    where = f"cannot reuse run '{source_id}': package {package} seed item {index}"
    if not isinstance(item, Mapping):
        raise ConfigError(f"{where} is not an object")
    slot_id = item.get("slot")
    if not isinstance(slot_id, str):
        raise ConfigError(f"{where} names no slot")
    slot = slots.get(slot_id)
    if not isinstance(slot, Mapping):
        raise ConfigError(
            f"{where} names slot '{slot_id}', which this run's "
            f"runtime contract does not declare"
        )
    record = item.get("record_ref")
    records = slot.get("records")
    held = records if isinstance(records, list) else []
    if not isinstance(record, str) or record not in held:
        raise ConfigError(
            f"{where} names record {record!r}, which slot '{slot_id}' of this "
            f"run's runtime contract does not hold"
        )
    if carrier is not None and carrier != slot.get("carrier_operation"):
        raise ConfigError(
            f"{where} names carrier {carrier!r}, which slot '{slot_id}' of this "
            f"run's runtime contract serves with {slot.get('carrier_operation')!r}"
        )


def twin_target_divergence(
    *,
    run_use_case: UseCase | None,
    source_target: str | None,
    source_id: str | None,
) -> dict[str, Any] | None:
    """Return the record of a reuse across targets, or None without one.

    A run whose reused stages were made for another target records the
    divergence here: both target ids and the run the reused stages came from,
    so a reader never mistakes the copied outputs for ones its own target
    produced. None when the targets agree, when no source is named, or when
    the run has no use case to name a target.
    """

    if (
        run_use_case is None
        or source_id is None
        or source_target is None
        or source_target == run_use_case.target.key
    ):
        return None
    return {
        "source_run": source_id,
        "reused_target": source_target,
        "run_target": run_use_case.target.key,
    }
