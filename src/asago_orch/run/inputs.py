"""Pin the files that stage commands name by placeholder.

A subprocess stage's command names some of its inputs by placeholder:
``{target:KEY}`` (a use-case or target file, such as the runtime contract)
and ``{repo:KEY}/<path>`` (a file in a configured checkout, such as the
producer's observation contract or model profiles). Each process reads such a
file when it starts, and a foreach stage starts one process per item, so a
checkout that moves while a stage runs (a merge that edits the runtime
contract) would reach every item that starts afterwards while ``run.json``
still records the digest taken when the run started. A run therefore pins
every such reference before its first stage, under exactly one of two rules:

``copy``
    The file is copied to ``<run>/inputs/``: a use-case or target file to
    ``inputs/target/<KEY>/<name>``, a checkout file to
    ``inputs/repo/<KEY>/<path>``. Every command of the run, each foreach item
    and finalize command included, names the copy, so a later checkout
    change cannot reach a running stage. The copy's digest is the one
    ``run.json`` records for the file under ``target.files`` or
    ``use_case.files``; a file that changed between the two refuses the run.
    Stage records keep naming the checkout path, which says what the input
    is, and add the copy beside it.
``check``
    The input stays where it is. Its digest is recorded when the run starts
    and taken again when each stage that names it ends; a change fails that
    stage (``input_changed``). This rule covers a model-profiles file (the
    value of ``--profiles-file`` or ``--profiles``), which holds credentials
    that run records must not copy, so its digest leaves out credential
    fields as the loop guard's profile fingerprint does; and a reference
    that names a directory, which is digested as a tree.

``run.json`` lists every pinned reference under ``pinned_inputs``, keyed by
the reference as the command writes it, with its rule, source path, digest
and the stages that name it; a run that pins nothing adds no key. At the end
of each stage the copies of the references it names are checked as well.

Not pinned: ``{bin:KEY}`` and ``{python:KEY}`` name code, which the
repository pins in ``run.json`` cover; ``{input:STAGE}``, ``{output_dir}``,
``{item}`` and ``{item_stem}`` lie in the run directory already, as does a
declared target's runtime contract (discover's output); ``{gold}`` is the
score stage's, which fingerprints it. A reference that holds another
placeholder, a foreach glob, a reference that cannot be resolved for this
run and one that names no existing path are passed through unchanged: the
stage resolves them, and reports them, as it did before. In-process stages
read their files through their settings, not through placeholders.

A planned or dry run pins nothing and names the checkout paths. A run that
reuses a saved run (``--from`` with ``--reuse``) pins the inputs of the
stages it runs from the checkout, like any new run; it does not take the
saved run's copies. Its ``run.json`` records the checkout's digests, so its
copies must match them, and a reference the saved run lacks (or a saved run
older than ``pinned_inputs``) would have no copy to take. Reused stages read
nothing, so they need no inputs; offline re-evaluation and re-scoring run
in-process stages, which pin nothing.
"""

from __future__ import annotations

import hashlib
import re
from collections.abc import Mapping, Sequence
from pathlib import Path, PurePosixPath
from typing import Any

from asago_orch.config import (
    ConfigError,
    ProjectsConfig,
    Stage,
    UseCase,
    file_reference,
)
from asago_orch.pins import sha256_file
from asago_orch.run.profiles import PROFILES_FILE_FLAGS, profiles_file_digest
from asago_orch.run.record import RunRecord, RunRecordError, output_digest

PINNED_INPUTS_DIRNAME = "inputs"
COPY = "copy"
CHECK = "check"
# How a ``check`` input is digested.
PROFILES_DIGEST = "profiles_without_secrets"
TREE_DIGEST = "tree"
# The failure kind of a stage whose pinned input changed while it ran.
INPUT_CHANGED = "input_changed"

_REFERENCE = re.compile(r"\{(target|repo):([A-Za-z0-9_.-]+)\}")
_RUNTIME_CONTRACT = "runtime_contract"


def stage_references(
    stage: Stage, extra_values: Sequence[str] = ()
) -> list[tuple[str, bool]]:
    """Return each file reference a stage's commands name, in order.

    Each is the reference and whether it is a model-profiles file: the value
    of a profiles-file flag. The commands are the stage's argv with its
    ``--stage-arg`` values, and its foreach finalize command.
    """

    found: list[tuple[str, bool]] = []
    finalize = stage.foreach.finalize if stage.foreach is not None else ()
    for parts in ((*stage.argv, *extra_values), finalize):
        previous: str | None = None
        for part in (str(value) for value in parts):
            split = file_reference(part)
            if split is not None:
                prefix, reference = split
                profiles = (
                    previous in PROFILES_FILE_FLAGS
                    or prefix.removesuffix("=") in PROFILES_FILE_FLAGS
                )
                found.append((reference, profiles))
            previous = part
    return found


def pin_run_inputs(
    config: ProjectsConfig,
    ledger: RunRecord,
    stages: Sequence[Stage],
    *,
    use_case: UseCase | None,
    extra_argv: Mapping[str, Sequence[str]],
) -> dict[str, dict[str, Any]]:
    """Pin every file reference the commands of ``stages`` name.

    Copy each ``copy`` input into the run directory, record each input in
    ``ledger.pinned_inputs`` (references pinned earlier keep their record),
    and return the records. Raise :class:`RunRecordError` when a copied file
    no longer has the digest ``run.json`` recorded for it.
    """

    named: dict[str, tuple[bool, list[str]]] = {}
    for stage in stages:
        for reference, profiles in stage_references(
            stage, extra_argv.get(stage.id, ())
        ):
            was_profiles, stage_ids = named.setdefault(reference, (False, []))
            if stage.id not in stage_ids:
                stage_ids.append(stage.id)
            named[reference] = (was_profiles or profiles, stage_ids)

    pinned = ledger.pinned_inputs
    for reference, (profiles, stage_ids) in named.items():
        entry = pinned.get(reference)
        if entry is None:
            stage = next(stage for stage in stages if stage.id == stage_ids[0])
            entry = _pin(config, ledger, stage, reference, profiles, use_case)
            if entry is None:
                continue
            pinned[reference] = entry
        entry["stages"] = list(dict.fromkeys((*entry.get("stages", ()), *stage_ids)))
    ledger.write()
    return pinned


def pinned_copies(ledger: RunRecord) -> dict[str, str]:
    """Return each copied reference and the absolute path of its copy."""

    return {
        reference: str((ledger.path / entry["copy"]).resolve())
        for reference, entry in ledger.pinned_inputs.items()
        if entry.get("rule") == COPY
    }


def copied_sources(ledger: RunRecord) -> dict[Path, Path]:
    """Return each copied source path and its copy in the run directory."""

    return {
        Path(entry["source"]): (ledger.path / entry["copy"]).resolve()
        for entry in ledger.pinned_inputs.values()
        if entry.get("rule") == COPY
    }


def changed_inputs(ledger: RunRecord, stage_id: str) -> list[dict[str, Any]]:
    """Return each pinned input of a stage whose digest is no longer recorded.

    A ``copy`` input is checked in the run directory, a ``check`` input where
    it lies.
    """

    changed: list[dict[str, Any]] = []
    for reference, entry in sorted(ledger.pinned_inputs.items()):
        if stage_id not in entry.get("stages", ()):
            continue
        path = (
            ledger.path / entry["copy"]
            if entry.get("rule") == COPY
            else Path(entry["source"])
        )
        current = _current_digest(entry, path)
        if current != entry.get("sha256"):
            changed.append(
                {
                    "reference": reference,
                    "rule": entry.get("rule"),
                    "path": str(path),
                    "recorded_sha256": entry.get("sha256"),
                    "current_sha256": current,
                }
            )
    return changed


def _pin(
    config: ProjectsConfig,
    ledger: RunRecord,
    stage: Stage,
    reference: str,
    profiles: bool,
    use_case: UseCase | None,
) -> dict[str, Any] | None:
    """Pin one reference, or return None for one this run leaves unpinned."""

    match = _REFERENCE.match(reference)
    if match is None:  # pragma: no cover - file_reference guarantees it
        return None
    kind, key = match.groups()
    if (
        kind == "target"
        and key == _RUNTIME_CONTRACT
        and use_case is not None
        and use_case.target.is_declared
    ):
        # Discover writes a declared target's contract into the run directory.
        return None
    try:
        source = Path(stage.resolve_value(reference, config, use_case=use_case))
    except ConfigError:
        # The stage reports the same error when it resolves its command.
        return None
    source = source.resolve()
    if source.is_relative_to(ledger.path.resolve()):
        return None
    if source.is_dir():
        return _check_entry(source, TREE_DIGEST)
    if not source.is_file():
        return None
    if profiles:
        return _check_entry(source, PROFILES_DIGEST)
    return _copy(ledger, reference, kind, key, match.end(), source)


def _check_entry(source: Path, digest: str) -> dict[str, Any]:
    entry: dict[str, Any] = {"rule": CHECK, "source": str(source), "digest": digest}
    entry["sha256"] = _current_digest(entry, source)
    return entry


def _copy(
    ledger: RunRecord,
    reference: str,
    kind: str,
    key: str,
    end: int,
    source: Path,
) -> dict[str, Any]:
    """Copy one file into the run directory and return its record."""

    relative = _copy_path(reference, kind, key, end, source)
    if any(
        entry.get("copy") == relative.as_posix()
        for entry in ledger.pinned_inputs.values()
    ):
        raise RunRecordError(
            f"input {reference} would overwrite the copy of another input at {relative}"
        )
    data = source.read_bytes()
    digest = hashlib.sha256(data).hexdigest()
    _check_recorded(ledger, reference, source, digest)
    destination = ledger.path / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(data)
    return {
        "rule": COPY,
        "source": str(source),
        "copy": relative.as_posix(),
        "sha256": digest,
        "size": len(data),
    }


def _copy_path(
    reference: str, kind: str, key: str, end: int, source: Path
) -> PurePosixPath:
    """Return where in the run directory a reference's copy lies."""

    if kind == "target":
        return PurePosixPath(PINNED_INPUTS_DIRNAME, kind, key, source.name)
    parts = PurePosixPath(reference[end:].lstrip("/")).parts
    if not parts or any(part in {".", ".."} for part in parts):
        parts = (source.name,)
    return PurePosixPath(PINNED_INPUTS_DIRNAME, kind, key, *parts)


def _check_recorded(
    ledger: RunRecord, reference: str, source: Path, digest: str
) -> None:
    """Refuse a copy whose digest differs from the one ``run.json`` recorded."""

    for document in (ledger.target, ledger.use_case):
        if not isinstance(document, Mapping):
            continue
        root, files = document.get("root"), document.get("files")
        if not isinstance(root, str) or not isinstance(files, Mapping):
            continue
        if not source.is_relative_to(Path(root)):
            continue
        recorded = files.get(source.relative_to(Path(root)).as_posix())
        expected = recorded.get("sha256") if isinstance(recorded, Mapping) else None
        if expected is not None and expected != digest:
            raise RunRecordError(
                f"input {reference} ({source}) changed after the run recorded "
                f"its digest {expected}; start a new run"
            )


def _current_digest(entry: Mapping[str, Any], path: Path) -> str | None:
    """Return the digest a pinned input has now, or None when it is gone."""

    if entry.get("rule") == COPY:
        return sha256_file(path) if path.is_file() else None
    if entry.get("digest") == TREE_DIGEST:
        return output_digest(path)["tree_sha256"] if path.is_dir() else None
    try:
        return profiles_file_digest(path)
    except OSError:
        return None


__all__ = [
    "CHECK",
    "COPY",
    "INPUT_CHANGED",
    "PINNED_INPUTS_DIRNAME",
    "PROFILES_DIGEST",
    "TREE_DIGEST",
    "changed_inputs",
    "copied_sources",
    "pin_run_inputs",
    "pinned_copies",
    "stage_references",
]
