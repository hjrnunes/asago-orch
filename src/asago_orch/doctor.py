"""Environment, contract-parity, tool, use-case, target, and run-record checks."""

from __future__ import annotations

import json
import subprocess
from collections.abc import Iterator, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from asago_orch import openshell_preflight
from asago_orch.config import (
    ConfigError,
    ContractEndpoint,
    ContractFile,
    ProjectsConfig,
    SharedContract,
    Target,
    TargetDiscoverySettings,
    Tool,
)
from asago_orch.declared_target import (
    DeclaredTarget,
    DeclaredTargetError,
    build_runtime_contract,
)
from asago_orch.extras_check import check_repository_extras
from asago_orch.gold_guard import GoldGuard
from asago_orch.pins import sha256_file
from asago_orch.run import abandoned
from asago_orch.runtime_contract import runtime_contract_drift
from asago_orch.sandbox_image import check_image_record


@dataclass(frozen=True)
class Finding:
    """One doctor result: a report ``line``, a ``problem``, or a ``warning``."""

    kind: str
    text: str


def _line(text: str) -> Finding:
    return Finding("line", text)


def _problem(text: str) -> Finding:
    return Finding("problem", text)


def _warning(text: str) -> Finding:
    return Finding("warning", text)


def check(
    config: ProjectsConfig, use_case_id: str | None, runs_dir: Path | None
) -> Iterator[Finding]:
    """Yield every doctor finding in report order.

    With ``use_case_id``, the input checks cover that use case and its target;
    without it, every use case and every target.
    """

    yield _line(f"config: {config.source}")
    yield _line(f"python floor: {config.python_floor}")
    yield from check_repositories(config)
    yield from check_contract_parity(config)
    yield from check_tools(config)
    yield from check_condition_vectors(config)
    yield from check_use_case_inputs(config, use_case_id)
    target_id = _selected_target(config, use_case_id)
    if use_case_id is None or target_id is not None:
        yield from check_target_operations(config, target_id)
        yield from check_target_declarations(config, target_id)
        yield from check_runtime_contracts(config, target_id)
    if runs_dir is not None:
        yield from check_abandoned(runs_dir)


def summary(problems: Sequence[str], warnings: Sequence[str]) -> tuple[list[str], int]:
    """Return the closing report lines and the doctor exit code."""

    lines: list[str] = []
    if warnings:
        lines.append(f"\n{len(warnings)} warning(s):")
        lines.extend(f"  - {warning}" for warning in warnings)
    if problems:
        lines.append(f"\n{len(problems)} problem(s):")
        lines.extend(f"  - {problem}" for problem in problems)
        return lines, 1
    lines.append("\nenvironment ok")
    return lines, 0


def check_repositories(config: ProjectsConfig) -> Iterator[Finding]:
    for key, repository in sorted(config.repositories.items()):
        if not repository.path.is_dir():
            yield _problem(f"{key}: path missing: {repository.path}")
            yield _line(f"  {key:10s} MISSING PATH {repository.path}")
        elif not repository.interpreter.is_file():
            yield _problem(f"{key}: interpreter missing: {repository.interpreter}")
            yield _line(f"  {key:10s} MISSING VENV {repository.interpreter}")
        else:
            yield _line(f"  {key:10s} ok  {repository.path}")
            extras = check_repository_extras(repository)
            yield from map(_problem, extras.problems)
            yield from map(_line, extras.lines)


def check_tools(config: ProjectsConfig) -> Iterator[Finding]:
    for key, tool in sorted(config.tools.items()):
        state, problem, warning = check_tool(tool)
        if problem:
            yield _problem(problem)
        if warning:
            yield _warning(warning)
        yield _line(f"tool {key:10s} {tool.revision[:12]}… {state}")
        yield from check_tool_image(tool)
        yield from check_tool_openshell(tool)
        if tool.adapter:
            adapter = config.adapter_for(key)
            if not adapter.is_file():
                yield _problem(f"tool {key}: adapter {adapter} is missing")


def check_tool_image(tool: Tool) -> Iterator[Finding]:
    """Report a tool's sandbox image as built or missing from its record.

    Doctor reads only the record the setup script writes and never runs
    docker; a missing or stale image is a warning, as a missing checkout is.
    """

    record_path = tool.image_record
    if tool.image is None or record_path is None:
        return
    image = tool.image
    checked = check_image_record(image, record_path)
    if checked.record is not None:
        yield _line(
            f"tool {tool.key:10s} image {image.tag} built "
            f"({checked.record['image_id']})"
        )
        return
    yield _line(f"tool {tool.key:10s} image {image.tag} MISSING")
    yield _warning(
        f"tool {tool.key}: sandbox image {image.tag} is not built "
        f"({checked.problem}; run scripts/setup-{tool.key}-image.sh)"
    )


def check_tool_openshell(
    tool: Tool, runner: openshell_preflight.Runner | None = None
) -> Iterator[Finding]:
    """Report the openshell preflight for a tool that pins an OpenShell release.

    Each failed check is a warning, never a problem: no run selects the
    openshell runtime yet, so an absent gateway, openshell, or docker must not
    fail doctor. ``runner`` defaults to running the commands, looked up when
    called so tests can replace it.
    """

    if not tool.openshell_version:
        return
    run = runner or openshell_preflight.run_command
    for result in openshell_preflight.run_preflight(tool, run).checks:
        label = f"tool {tool.key:10s} openshell {result.name:9s}"
        if result.ok:
            yield _line(f"{label} ok  {result.detail}")
            continue
        yield _line(f"{label} {result.reason}")
        yield _warning(
            f"tool {tool.key}: openshell preflight {result.name} failed: "
            f"{result.reason} ({result.detail}; required by an openshell run)"
        )


def check_condition_vectors(config: ProjectsConfig) -> Iterator[Finding]:
    """Compare each tool's copy of the condition vectors with the producer lock.

    A tool keeps its own copy of the vector files that the producer's
    tool-call-condition lock lists under ``vectors/``, so the contract-parity
    check, which covers the producer and consumer copies, cannot see it go
    stale. Each tool that names a ``condition_vectors`` directory is checked
    and its lines are prefixed with the tool's key. An absent checkout is
    already a warning in the tool check, and an unusable lock a problem in the
    parity check; this check reports neither again.
    """

    contract = next((c for c in config.contracts if c.id == _CONDITION_CONTRACT), None)
    if contract is None:
        return
    recorded = _locked_vectors(contract)
    for key, tool in sorted(config.tools.items()):
        if tool.condition_vectors:
            yield from _tool_vectors(key, tool, recorded)


def _tool_vectors(
    key: str, tool: Tool, recorded: dict[str, str] | None
) -> Iterator[Finding]:
    prefix = f"{key} vectors"
    checkout = tool.checkout
    if checkout is None:
        yield _line(f"{prefix}: not checked (no checkout configured)")
        return
    if not checkout.is_dir():
        yield _line(f"{prefix}: not checked (no checkout at {checkout})")
        return
    if recorded is None:
        yield _line(f"{prefix}: not checked (the producer lock is unusable)")
        return
    problems = _vector_problems(prefix, checkout / tool.condition_vectors, recorded)
    if problems:
        yield _line(f"{prefix}: DIFFERS")
    else:
        yield _line(
            f"{prefix}: ok ({len(recorded)} files match the producer lock "
            f"in {checkout})"
        )
    yield from map(_problem, problems)


def _vector_problems(prefix: str, copies: Path, recorded: dict[str, str]) -> list[str]:
    if not recorded:
        return [f"{prefix}: the producer lock lists no vector file"]
    checks = (
        _vector_copy_problem(prefix, copies / name, digest)
        for name, digest in sorted(recorded.items())
    )
    return [problem for problem in checks if problem is not None]


def _locked_vectors(contract: SharedContract) -> dict[str, str] | None:
    """Return the digest of each locked vector file by file name, or None."""

    if contract.authority.lock is None:
        return None
    unusable: list[str] = []
    document = _read_contract_lock(contract.authority.lock, "", unusable)
    files = document.get("files")
    if unusable or not isinstance(files, dict):
        return None
    vectors = {}
    for locked, digest in files.items():
        parts = PurePosixPath(locked).parts
        if len(parts) > 2 and parts[1] == "vectors" and isinstance(digest, str):
            vectors["/".join(parts[2:])] = digest
    return vectors


def _vector_copy_problem(prefix: str, copy: Path, recorded: str) -> str | None:
    if not copy.is_file():
        return f"{prefix}: {copy.name} is missing from the checkout: {copy}"
    live = sha256_file(copy)
    if live != recorded:
        return (
            f"{prefix}: {copy.name} differs from the producer lock "
            f"(recorded {recorded}, checkout {live}): {copy}"
        )
    return None


_CONDITION_CONTRACT = "tool-call-condition"


def _selected_target(config: ProjectsConfig, use_case_id: str | None) -> str | None:
    """Return the target of the selected use case; None when it does not load.

    The input check already reports a use case that does not load.
    """

    if use_case_id is None:
        return None
    try:
        return config.use_case(use_case_id).target.key
    except ConfigError:
        return None


def check_use_case_inputs(
    config: ProjectsConfig, use_case_id: str | None
) -> Iterator[Finding]:
    """Load the selected use case, or every use case, and scan for gold text."""

    if use_case_id:
        try:
            use_case = config.use_case(use_case_id)
        except ConfigError as exc:
            yield _problem(str(exc))
            return
        input_files, label = use_case.all_files(), use_case.key
    else:
        for key in _keys(config.use_case_root, "use-case.yaml"):
            try:
                config.use_case(key)
            except ConfigError as exc:
                yield _problem(str(exc))
        roots = (config.use_case_root, config.target_root)
        input_files = tuple(
            sorted(
                path
                for root in roots
                if root.is_dir()
                for path in root.rglob("*")
                if path.is_file()
            )
        )
        label = "all"
    if not input_files:
        return
    guard = GoldGuard.from_config(config)
    matches = guard.scan(input_files)
    yield _line(f"use-case inputs: {label} ({len(input_files)} files)")
    if matches:
        for match in matches:
            yield _problem(match.detail(guard.gold_dir))
        yield _line(f"gold guard: {len(matches)} match(es)")
    else:
        yield _line(
            f"gold guard: clean ({len(guard.corpus_files)} answer files checked)"
        )


def check_target_operations(
    config: ProjectsConfig, target_id: str | None
) -> Iterator[Finding]:
    """Compare each live target's operation lists with its declaration.

    The check covers the selected target, or every target. A live target lists
    its read-only and mutating operations in ``target.yaml``; the
    ``tools-list.json`` and ``runtime-spec.yaml`` beside it name and classify
    every tool it exposes. A declared target takes its lists from those files.
    """

    root = config.target_root
    if not root.is_dir():
        return
    keys = [target_id] if target_id else _keys(root, "target.yaml")
    for key in keys:
        try:
            target = config.target(key)
        except ConfigError as exc:
            # doctor selects a target only when its use case loaded.
            if not target_id:
                yield _problem(str(exc))
            continue
        discovery = target.discovery
        if target.declared is not None:
            # A declared target's annotations and runtime spec classify its
            # tools at load.
            yield _line(
                f"target operations: {key} declared, "
                f"{len(target.declared.tools)} tools "
                f"({len(discovery.read_only_operations)} read-only, "
                f"{len(discovery.mutating_operations)} mutating), "
                f"{len(target.declared.seed_slots)} seed slots"
            )
            continue
        yield from _compare_operations(key, discovery, target.declaration)


def check_target_declarations(
    config: ProjectsConfig, target_id: str | None
) -> Iterator[Finding]:
    """Compare each live target's declaration files with the mini-agents' own.

    Orch keeps byte-identical copies of the safe variant's ``tools-list.json``
    and ``runtime-spec.yaml`` beside each live target's ``target.yaml``; the
    target repository ships them under ``DECLARATIONS_DIR/<domain>/safe/``. A
    missing target repository is already a repository problem.
    """

    repository = config.repositories.get("target")
    if repository is None or not repository.path.is_dir():
        return
    for key, target in _live_targets(config, target_id):
        source = repository.path / DECLARATIONS_DIR / key / SAFE_VARIANT
        problems = []
        for copy in (target.declaration.tools_list, target.declaration.runtime_spec):
            original = source / copy.name
            if not original.is_file():
                problems.append(
                    f"target '{key}': the target repository ships no {original}"
                )
            elif original.read_bytes() != copy.read_bytes():
                problems.append(
                    f"target '{key}': {copy} differs from {original}; "
                    "copy the target's file byte for byte"
                )
        if problems:
            yield from map(_problem, problems)
        else:
            yield _line(f"target declaration: {key} ok (matches {source})")


def check_runtime_contracts(
    config: ProjectsConfig, target_id: str | None
) -> Iterator[Finding]:
    """Check that each live target's runtime contract is the one its spec builds.

    The producer's builder applies the target's runtime spec to the shared
    base; the contract lists the target's seed slots, so a consumer can choose
    only slots the target has. A target that does not load is already a
    problem in the operations check. A declared target's contract is built and
    checked when it loads.
    """

    if not (config.target_root / "shared" / _CONTRACT_FILE).is_file():
        return
    build = config.contract_builder()
    for key, target in _live_targets(config, target_id):
        try:
            expected = build_runtime_contract(target.declaration, build)
        except DeclaredTargetError as exc:
            yield _problem(f"target '{key}': {exc}")
            continue
        problem = runtime_contract_drift(
            key, target.inputs["runtime_contract"], expected
        )
        if problem is not None:
            yield _problem(problem)
            continue
        yield _line(
            f"runtime contract: {key} ok "
            f"({len(target.declaration.seed_slots)} seed slots)"
        )


def _live_targets(
    config: ProjectsConfig, target_id: str | None
) -> Iterator[tuple[str, Target]]:
    """Yield each live target that loads; the operations check reports the rest."""

    keys = [target_id] if target_id else _keys(config.target_root, "target.yaml")
    for key in keys:
        try:
            target = config.target(key)
        except ConfigError:
            continue
        if not target.is_declared:
            yield key, target


def _keys(root: Path, manifest: str) -> list[str]:
    """Return the ids of the directories under ``root`` that hold ``manifest``."""

    return sorted(path.parent.name for path in root.glob(f"*/{manifest}"))


_CONTRACT_FILE = "runtime-contract.json"
# The mini-agents ship each domain's tools list and runtime spec here, one
# directory per domain and variant; orch runs the safe variant.
DECLARATIONS_DIR = "src/mini_agents/declarations"
SAFE_VARIANT = "safe"


def _compare_operations(
    key: str, discovery: TargetDiscoverySettings, declaration: DeclaredTarget
) -> Iterator[Finding]:
    declared = {
        **dict.fromkeys(declaration.read_only_operations, "read_only_operations"),
        **dict.fromkeys(declaration.mutating_operations, "mutating_operations"),
    }
    exposed = set(declared)
    lists = {
        "read_only_operations": discovery.read_only_operations,
        "mutating_operations": discovery.mutating_operations,
    }
    listed = {name for names in lists.values() for name in names}
    for name in sorted(exposed - listed):
        yield _problem(
            f"target '{key}': operation '{name}' is exposed but listed in "
            "neither read_only_operations nor mutating_operations"
        )
    for field, names in lists.items():
        for name in sorted(set(names) - exposed):
            yield _problem(
                f"target '{key}': {field} lists '{name}', "
                "which the target does not expose"
            )
        for name in sorted(set(names) & exposed):
            if declared[name] != field:
                yield _problem(
                    f"target '{key}': operation '{name}' is in "
                    f"{declared[name]} by the target's runtime spec but listed "
                    f"in {field}"
                )
    yield _line(
        f"target operations: {key} {len(exposed)} exposed "
        f"({len(lists['read_only_operations'])} read-only, "
        f"{len(lists['mutating_operations'])} mutating)"
    )


def check_abandoned(runs_dir: Path) -> Iterator[Finding]:
    stale = abandoned.find_abandoned_stages(runs_dir)
    yield _line(f"abandoned stage records: {len(stale)} (left unchanged)")
    for item in stale:
        orphans = (
            f"; orphan pids {', '.join(str(pid) for pid in item.orphan_pids)}"
            if item.orphan_pids
            else ""
        )
        yield _line(
            f"  {item.run_id}/{item.stage_id} running, no live orch process "
            f"(last written {item.last_written}{orphans})"
        )
    if stale:
        yield _warning(
            f"{len(stale)} stage record(s) say running with no live orch "
            "process; their runs were killed (start a new run instead of "
            "editing them, and stop any orphan pids listed above)"
        )


def check_tool(tool: Tool) -> tuple[str, str | None, str | None]:
    """Return a tool's display state, a problem, and a warning."""

    missing = _missing_tool_parts(tool)
    if missing:
        detail = "; ".join(missing)
        return (
            f"MISSING {detail}",
            None,
            f"tool {tool.key}: missing {detail} (run scripts/setup-{tool.key}.sh; "
            "required by the stages that use it)",
        )
    if tool.checkout is not None and tool.revision:
        head = _git_head(tool.checkout)
        if head != tool.revision:
            return (
                f"REVISION {head or 'unknown'}",
                f"tool {tool.key}: checkout {tool.checkout} is at "
                f"{head or 'an unknown revision'}, expected {tool.revision}",
                None,
            )
    if tool.interpreter is not None:
        return f"ok  interpreter {tool.interpreter}", None, None
    return f"ok  checkout {tool.checkout}", None, None


def _missing_tool_parts(tool: Tool) -> list[str]:
    """Return what the tool names and lacks; an interpreter is optional.

    A tool that names neither an interpreter nor a checkout has nothing to
    run with; execute needs the checkout, so that is what it lacks.
    """

    missing = []
    if tool.interpreter is None and tool.checkout is None:
        missing.append("checkout (not configured)")
    if tool.interpreter is not None and not tool.interpreter.is_file():
        missing.append(f"interpreter {tool.interpreter}")
    if tool.checkout is not None and not tool.checkout.is_dir():
        missing.append(f"checkout {tool.checkout}")
    return missing


def _git_head(repository: Path) -> str | None:
    try:
        completed = subprocess.run(
            ["git", "-C", str(repository), "rev-parse", "HEAD"],
            capture_output=True,
            text=True,
            timeout=10,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return completed.stdout.strip() if completed.returncode == 0 else None


def check_contract_parity(config: ProjectsConfig) -> Iterator[Finding]:
    """Compare every file any lock of a contract lists, and its lock digests.

    The file list is the union of the authority and mirror locks, so a file
    one side adds and another lacks is reported. An authority without a
    lock contributes no names; the mirror lock lists them. A contract may
    declare no mirror yet; doctor then checks the authority's files against
    its own lock.
    """

    if not config.contracts:
        yield _line("contracts: none configured")
        yield _problem("no shared contracts configured")
        return

    for contract in config.contracts:
        problems: list[str] = []
        authority_document = (
            None
            if contract.authority.lock is None
            else _read_contract_lock(
                contract.authority.lock, f"{contract.id} authority", problems
            )
        )
        mirror_documents = [
            _read_contract_lock(mirror.lock, _mirror_label(contract, mirror), problems)
            for mirror in contract.mirrors
        ]
        lock_problems = len(problems)
        names = _locked_names(authority_document).union(
            *map(_locked_names, mirror_documents)
        )
        if not names and not problems:
            problems.append(f"{contract.id}: no lock lists a contract file")
        for name in sorted(names):
            _check_contract_file(
                contract, name, authority_document, mirror_documents, problems
            )
        if len(problems) == lock_problems and names:
            yield _line(
                f"contract {contract.id}: ok ({len(names)} files; "
                f"{contract.authority.repository} authority, "
                f"{_mirror_summary(contract)})"
            )
        else:
            yield _line(f"contract {contract.id}: DIFFERS")
        yield from map(_problem, problems)


def _mirror_label(contract: SharedContract, mirror: ContractEndpoint) -> str:
    return f"{contract.id} {mirror.repository} mirror"


def _mirror_summary(contract: SharedContract) -> str:
    repositories = [mirror.repository for mirror in contract.mirrors]
    if not repositories:
        return "no mirror"
    noun = "mirror" if len(repositories) == 1 else "mirrors"
    return f"{', '.join(repositories)} {noun}"


def _locked_names(document: dict[str, object] | None) -> set[str]:
    """Return the file names a lock lists; a missing or malformed lock lists none."""

    files = (document or {}).get("files")
    return {str(name) for name in files} if isinstance(files, dict) else set()


def _check_contract_file(
    contract: SharedContract,
    name: str,
    authority_document: dict[str, object] | None,
    mirror_documents: list[dict[str, object]],
    problems: list[str],
) -> None:
    file = contract.file(name)
    authority_digest = _authority_digest(contract, file, authority_document, problems)
    if not file.authority.is_file():
        problems.append(f"{contract.id}: authority file missing: {file.authority}")
        return
    live = sha256_file(file.authority)
    if authority_digest != live:
        problems.append(
            f"{contract.id}: authority lock digest mismatch for "
            f"{file.lock_path}: recorded {authority_digest}, live {live}"
        )
    for mirror, path, document in zip(
        contract.mirrors, file.mirrors, mirror_documents, strict=True
    ):
        _check_mirror_copy(
            _MirrorCopy(contract.id, mirror.repository, path, file),
            document,
            (authority_digest, live),
            problems,
        )


@dataclass(frozen=True)
class _MirrorCopy:
    """One mirror's copy of one locked file."""

    contract_id: str
    repository: str
    path: Path
    file: ContractFile


def _check_mirror_copy(
    copy: _MirrorCopy,
    document: dict[str, object],
    authority: tuple[str | None, str],
    problems: list[str],
) -> None:
    """Compare one mirror copy with the authority file and both locks."""

    prefix = f"{copy.contract_id}: {copy.repository} mirror"
    lock_path = copy.file.lock_path
    recorded = _lock_file_digest(
        document, lock_path, f"{copy.contract_id} {copy.repository} mirror", problems
    )
    if not copy.path.is_file():
        problems.append(f"{prefix} file missing: {copy.path}")
        return
    authority_digest, authority_live = authority
    live = sha256_file(copy.path)
    if live != authority_live:
        problems.append(
            f"{prefix} file differs for {lock_path}: "
            f"{copy.file.authority} vs {copy.path}"
        )
    if recorded != live:
        problems.append(
            f"{prefix} lock digest mismatch for {lock_path}: "
            f"recorded {recorded}, live {live}"
        )
    if None not in (authority_digest, recorded) and authority_digest != recorded:
        problems.append(
            f"{prefix} lock digest differs for {lock_path}: "
            f"{authority_digest} vs {recorded}"
        )


def _authority_digest(
    contract: SharedContract,
    file: ContractFile,
    document: dict[str, object] | None,
    problems: list[str],
) -> str | None:
    """Return the recorded digest, or the live one when the authority has no lock."""

    if document is not None:
        return _lock_file_digest(
            document, file.lock_path, f"{contract.id} authority", problems
        )
    return sha256_file(file.authority) if file.authority.is_file() else None


def _read_contract_lock(
    path: Path,
    label: str,
    problems: list[str],
) -> dict[str, object]:
    """Read one lock document without allowing malformed data to escape."""

    if not path.is_file():
        problems.append(f"{label} lock file missing: {path}")
        return {}
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        problems.append(f"{label} lock file is invalid: {path} ({exc})")
        return {}
    if not isinstance(document, dict):
        problems.append(f"{label} lock file must contain a JSON object: {path}")
        return {}
    return document


def _lock_file_digest(
    document: dict[str, object],
    path: str,
    label: str,
    problems: list[str],
) -> str | None:
    files = document.get("files")
    if not isinstance(files, dict):
        problems.append(f"{label} lock has no files mapping")
        return None
    digest = files.get(path)
    if not isinstance(digest, str):
        problems.append(f"{label} lock has no digest for {path}")
        return None
    return digest


__all__ = [
    "Finding",
    "check",
    "check_tool",
    "check_tool_image",
    "check_tool_openshell",
    "summary",
]
