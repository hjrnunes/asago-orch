"""Pin the files that stage commands name by placeholder.

A subprocess stage's command names some of its inputs by placeholder:
``{target:KEY}`` (a use-case or target file, such as the runtime contract)
and ``{repo:KEY}/<path>`` (a file in a configured checkout, such as the
producer's observation contract or model profiles). Each process reads such a
file when it starts, and a foreach stage starts one process per item, so a
checkout that moves while a stage runs (a merge that edits the runtime
contract) would reach every item that starts afterwards while ``run.json``
still records the digest taken when the run started. A run therefore pins
every such reference before its first stage. A reference is classified by
the file it resolves to, not by how it is spelled, under exactly one of two
rules. A path is resolved only through the file system (links followed and
``..`` taken after them), never normalized as text, so ``link/../x`` names
the file the command opens:

``copy``
    The file is copied to ``<run>/inputs/``: a use-case or target file to
    ``inputs/target/<KEY>/<name>``, a checkout file to
    ``inputs/repo/<KEY>/<path>``. Every command of the run, each foreach item
    and finalize command included, names the copy, so a later checkout
    change cannot reach a running stage. The copy's digest is the one
    ``run.json`` records for the file under ``target.files`` or
    ``use_case.files``; a file that changed between the two refuses the run.
    Stage records keep naming the checkout path, which says what the input
    is, and add the copy beside it; the gold guard scans every copy a stage
    names before it starts.
``check``
    The input stays where it is. Its digest is recorded when the run starts
    and taken again, at the path the commands pass, resolved again, when
    each stage that names it ends; a change, a link repointed to another
    file, or an input that can no longer be read fails that stage
    (``input_changed``). This rule covers each model-profiles file
    (:func:`credential_files`: any file a configured stage passes as one, in
    any form :func:`profiles_values` reads, or names in a setting, however a
    command spells it), which holds credentials that run records must not
    copy, so its digest leaves out each profile entry's ``api_key`` field,
    flat or nested under ``profiles``, and nothing else (a profile named
    ``api_key`` counts like any other); and a reference that names a
    directory, which is digested as a tree. An error in the check itself
    fails the stage too.

``run.json`` lists every pinned reference under ``pinned_inputs``, keyed by
the reference as the command writes it, with its rule, the path the command
passes, the resolved source, its digest and the stages that name it; a run
that pins nothing adds no key. At the end of each stage the copies of the
references it names are checked as well.

Never copied: a reference that reaches the gold directory, through a link or
otherwise. It is left as the command names it, so a non-score stage's gold
check refuses the stage, and score reads gold where it lies.

Refused when the configuration loads (and for ``--stage-arg`` values): an
argument whose file placeholder is followed by another placeholder
(``{repo:producer}/{item_stem}.yaml``), and a foreach glob that names a
use-case or checkout file; each would name live checkout files no run can
pin. A run that cannot pin its inputs when it starts, for any reason, ends
``failed`` with an ``inputs not pinned`` note and no stage attempted.

Not pinned: ``{bin:KEY}`` and ``{python:KEY}`` name code, which the
repository pins in ``run.json`` cover; ``{input:STAGE}``, ``{output_dir}``,
``{item}`` and ``{item_stem}`` lie in the run directory already, as does a
declared target's runtime contract (discover's output); ``{gold}`` is the
score stage's, which fingerprints it. A reference that cannot be resolved
for this run and one that names no existing path are passed through
unchanged: the stage resolves them, and reports them, as it did before.
In-process stages read their files through their settings, not through
placeholders.

Discover is in-process and names no placeholder, but its scanner reads the
target's ``value-facts.json`` when the declarations directory holds one. A
run whose stages include discover copies that file to
``inputs/declarations/value-facts.json`` and lists it under
:data:`VALUE_FACTS_REFERENCE`, and discover passes the copy. Its digest is the
one ``run.json`` records under ``target.declarations.files``. The tools list
and runtime spec are not copied: discover reads the runtime spec when the
configuration loads, and a live scan reads no tools list.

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
    check_file_reference,
    file_reference,
)
from asago_orch.declared_target import VALUE_FACTS_FILE
from asago_orch.gold_policy import value_reaches_gold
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
# The key, and the copy's place, of the value facts discover's scanner reads.
VALUE_FACTS_REFERENCE = f"declarations/{VALUE_FACTS_FILE}"
_DISCOVER = "discover"

_REFERENCE = re.compile(r"\{(target|repo):([A-Za-z0-9_.-]+)\}")
_RUNTIME_CONTRACT = "runtime_contract"


def stage_references(stage: Stage, extra_values: Sequence[str] = ()) -> list[str]:
    """Return each file reference a stage's commands name, in order.

    The commands are the stage's argv with its ``--stage-arg`` values, and
    its foreach finalize command. Raise :class:`ConfigError` for an argument
    a run cannot pin (:func:`~asago_orch.config.check_file_reference`).
    """

    found: list[str] = []
    finalize = stage.foreach.finalize if stage.foreach is not None else ()
    for part in (str(value) for value in (*stage.argv, *extra_values, *finalize)):
        check_file_reference(part, f"stage '{stage.id}'")
        split = file_reference(part)
        if split is not None:
            found.append(split[1])
    return found


def profiles_values(parts: Sequence[str]) -> list[str]:
    """Return every value a command passes as a model-profiles file.

    Both ``--profiles-file VALUE`` and ``--profiles-file=VALUE`` count, for
    each flag of :data:`~asago_orch.run.profiles.PROFILES_FILE_FLAGS`.
    """

    found: list[str] = []
    previous: str | None = None
    for part in (str(value) for value in parts):
        flag, equals, value = part.partition("=")
        if equals and flag in PROFILES_FILE_FLAGS:
            found.append(value)
        elif previous in PROFILES_FILE_FLAGS:
            found.append(part)
        previous = part
    return found


def credential_files(
    config: ProjectsConfig,
    *,
    use_case: UseCase | None,
    extra_argv: Mapping[str, Sequence[str]],
) -> frozenset[Path]:
    """Return the resolved path of every model-profiles file the run may read.

    That is each file any configured stage's commands or ``--stage-arg``
    values pass as a profiles file (:func:`profiles_values`, in its argv or
    its finalize command), as a placeholder, an absolute path, or a path
    relative to the directory the command runs in; and each in-process
    stage's ``profiles_file`` setting (its own or its judge's), which the
    stage reads from the producer checkout. A file in this set is never
    copied, however a command spells it.
    """

    found: set[Path] = set()
    for stage in config.stages:
        extra = tuple(str(value) for value in extra_argv.get(stage.id, ()))
        finalize = stage.foreach.finalize if stage.foreach is not None else ()
        for parts in ((*stage.argv, *extra), finalize):
            for value in profiles_values(parts):
                path = _command_path(config, stage, value, use_case)
                if path is not None:
                    found.add(path.resolve())
        found.update(_setting_profiles_files(config, stage))
    return frozenset(found)


def _command_path(
    config: ProjectsConfig, stage: Stage, value: str, use_case: UseCase | None
) -> Path | None:
    """Return the path one command value names, from where the command runs.

    Return None for a value this run cannot resolve without a stage attempt
    (one naming a stage output or an item), which names no checkout file.
    """

    try:
        path = Path(stage.resolve_value(value, config, use_case=use_case))
    except ConfigError:
        return None
    if path.is_absolute():
        return path
    try:
        return config.repository(stage.owner).path / path
    except ConfigError:
        # The runner runs such a stage in the run directory.
        return None


def _setting_profiles_files(config: ProjectsConfig, stage: Stage) -> set[Path]:
    judge = stage.settings.get("judge")
    values = (
        stage.settings.get("profiles_file"),
        judge.get("profiles_file") if isinstance(judge, Mapping) else None,
    )
    try:
        producer = config.repository("producer").path
    except ConfigError:
        producer = None
    found: set[Path] = set()
    for value in values:
        if not isinstance(value, str) or not value:
            continue
        path = Path(value)
        if not path.is_absolute():
            if producer is None:
                continue
            path = producer / path
        found.add(path.resolve())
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
    and return the records. Raise :class:`ConfigError` for an argument a run
    cannot pin, and :class:`RunRecordError` when an input cannot be read or a
    copied file no longer has the digest ``run.json`` recorded for it.
    """

    named: dict[str, list[str]] = {}
    for stage in stages:
        for reference in stage_references(stage, extra_argv.get(stage.id, ())):
            stage_ids = named.setdefault(reference, [])
            if stage.id not in stage_ids:
                stage_ids.append(stage.id)
    credentials = credential_files(config, use_case=use_case, extra_argv=extra_argv)

    pinned = ledger.pinned_inputs
    for reference, stage_ids in named.items():
        entry = pinned.get(reference)
        if entry is None:
            stage = next(stage for stage in stages if stage.id == stage_ids[0])
            entry = _pin(config, ledger, stage, reference, credentials, use_case)
            if entry is None:
                continue
            pinned[reference] = entry
        entry["stages"] = list(dict.fromkeys((*entry.get("stages", ()), *stage_ids)))
    if use_case is not None and any(stage.id == _DISCOVER for stage in stages):
        entry = pinned.get(VALUE_FACTS_REFERENCE) or _pin_value_facts(ledger, use_case)
        if entry is not None:
            pinned[VALUE_FACTS_REFERENCE] = entry
            entry["stages"] = list(dict.fromkeys((*entry.get("stages", ()), _DISCOVER)))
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


def stage_copies(ledger: RunRecord, stage_id: str) -> list[Path]:
    """Return the copy of every ``copy`` input a stage names."""

    return [
        (ledger.path / entry["copy"]).resolve()
        for entry in ledger.pinned_inputs.values()
        if entry.get("rule") == COPY and stage_id in entry.get("stages", ())
    ]


def changed_inputs(ledger: RunRecord, stage_id: str) -> list[dict[str, Any]]:
    """Return each pinned input of a stage that no longer matches its record.

    A ``copy`` input is checked in the run directory. A ``check`` input is
    checked at the path the stage's commands name, resolved again: a link
    repointed since the run started is a change even before its digest is
    taken. An input that cannot be read is a change too, with its error.
    """

    changed: list[dict[str, Any]] = []
    for reference, entry in sorted(ledger.pinned_inputs.items()):
        if stage_id not in entry.get("stages", ()):
            continue
        resolved: Path | None = None
        if entry.get("rule") == COPY:
            path = ledger.path / entry["copy"]
            current, error = _current_digest(entry, path)
        else:
            path = Path(entry.get("path") or entry["source"])
            resolved = path.resolve()
            current, error = _current_digest(entry, resolved)
        moved = resolved is not None and str(resolved) != entry["source"]
        if current == entry.get("sha256") and not moved:
            continue
        item: dict[str, Any] = {
            "reference": reference,
            "rule": entry.get("rule"),
            "path": str(path),
            "recorded_sha256": entry.get("sha256"),
            "current_sha256": current,
        }
        if resolved is not None:
            item["resolved"] = str(resolved)
        if error is not None:
            item["error"] = error
        changed.append(item)
    return changed


def _passed_path(
    config: ProjectsConfig, stage: Stage, reference: str, use_case: UseCase | None
) -> Path | None:
    """Return the path a reference resolves to, as the command passes it.

    The text is kept as it is: no ``..`` is collapsed, since only the file
    system knows where ``link/..`` leads, so every caller resolves it with
    :meth:`Path.resolve`. Return None for a reference this run cannot
    resolve; the stage reports the same error when it resolves its command.
    """

    try:
        return Path(stage.resolve_value(reference, config, use_case=use_case))
    except ConfigError:
        return None


def _pin(
    config: ProjectsConfig,
    ledger: RunRecord,
    stage: Stage,
    reference: str,
    credentials: frozenset[Path],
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
    passed = _passed_path(config, stage, reference, use_case)
    if passed is None:
        return None
    try:
        source = passed.resolve()
        if source.is_relative_to(ledger.path.resolve()):
            return None
        if value_reaches_gold(str(passed), config.gold_dir.resolve(), ()):
            # Never copied: a stage that names it is refused by its own gold
            # check, and score reads gold where it lies.
            return None
        if source.is_dir():
            return _check_entry(passed, source, TREE_DIGEST)
        if not source.is_file():
            return None
        if source in credentials:
            return _check_entry(passed, source, PROFILES_DIGEST)
        relative = _copy_path(reference, kind, key, match.end(), source)
        return _copy(ledger, reference, relative, passed, source)
    except OSError as exc:
        raise RunRecordError(f"cannot pin input {reference} ({passed}): {exc}") from exc


def _pin_value_facts(ledger: RunRecord, use_case: UseCase) -> dict[str, Any] | None:
    """Copy the value facts discover's scanner reads, or return None without any."""

    facts = use_case.target.declaration.value_facts
    if facts is None:
        return None
    declarations = (ledger.target or {}).get("declarations")
    files = declarations.get("files") if isinstance(declarations, Mapping) else None
    recorded = files.get(VALUE_FACTS_FILE) if isinstance(files, Mapping) else None
    try:
        return _copy(
            ledger,
            VALUE_FACTS_REFERENCE,
            PurePosixPath(PINNED_INPUTS_DIRNAME, VALUE_FACTS_REFERENCE),
            facts,
            facts.resolve(),
            expected=recorded.get("sha256") if isinstance(recorded, Mapping) else None,
        )
    except OSError as exc:
        raise RunRecordError(
            f"cannot pin input {VALUE_FACTS_REFERENCE} ({facts}): {exc}"
        ) from exc


def _check_entry(passed: Path, source: Path, digest: str) -> dict[str, Any]:
    entry: dict[str, Any] = {
        "rule": CHECK,
        "path": str(passed),
        "source": str(source),
        "digest": digest,
    }
    current, error = _current_digest(entry, source)
    if error is not None:
        raise RunRecordError(f"cannot pin input {passed}: {error}")
    entry["sha256"] = current
    return entry


def _copy(
    ledger: RunRecord,
    reference: str,
    relative: PurePosixPath,
    passed: Path,
    source: Path,
    *,
    expected: str | None = None,
) -> dict[str, Any]:
    """Copy one file to ``relative`` in the run directory and return its record.

    ``expected`` is a digest ``run.json`` recorded for the file outside
    ``target.files`` and ``use_case.files``, or None.
    """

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
    if expected is not None and expected != digest:
        raise RunRecordError(_changed_after_record(reference, source, expected))
    destination = ledger.path / relative
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_bytes(data)
    return {
        "rule": COPY,
        "path": str(passed),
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
            raise RunRecordError(_changed_after_record(reference, source, expected))


def _changed_after_record(reference: str, source: Path, expected: str) -> str:
    return (
        f"input {reference} ({source}) changed after the run recorded "
        f"its digest {expected}; start a new run"
    )


def _current_digest(
    entry: Mapping[str, Any], path: Path
) -> tuple[str | None, str | None]:
    """Return the digest a pinned input has now, and why there is none.

    The digest is None, with no error, when the input is gone, and None with
    the error when it cannot be read.
    """

    try:
        if entry.get("rule") == COPY:
            return (sha256_file(path), None) if path.is_file() else (None, None)
        if entry.get("digest") == TREE_DIGEST:
            if not path.is_dir():
                return None, None
            return output_digest(path)["tree_sha256"], None
        if not path.is_file():
            return None, None
        return profiles_file_digest(path), None
    except Exception as exc:  # noqa: BLE001 - an unreadable input is a change
        return None, f"{type(exc).__name__}: {exc}"


__all__ = [
    "CHECK",
    "COPY",
    "INPUT_CHANGED",
    "PINNED_INPUTS_DIRNAME",
    "PROFILES_DIGEST",
    "TREE_DIGEST",
    "VALUE_FACTS_REFERENCE",
    "changed_inputs",
    "copied_sources",
    "credential_files",
    "pin_run_inputs",
    "pinned_copies",
    "profiles_values",
    "stage_copies",
    "stage_references",
]
