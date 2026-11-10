"""Readers for the backbone's inputs: one small function per input.

Each reader opens only the files its contract names. None opens
``receipt.json`` (orch's own frozen receipt), ``loss-analysis.yaml``, the
author's failure evidence, or anything under ``stages/score/``.

An input the report needs (policy coverage, the scenario handoffs) raises
:class:`ReportError` when it is absent or unreadable. An optional layer (author,
adapt, execute, Attack Flow) gives an empty result when its directory is
absent, and a file in it that cannot be read counts as absent.
"""

from __future__ import annotations

import dataclasses
import json
import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from asago_orch.reporting.errors import ReportError
from asago_orch.reporting.model import (
    POLICY_COVERAGE_V1,
    POLICY_COVERAGE_V2,
    AuthoringItem,
    Bundle,
    CapabilityGap,
    Execution,
    Harm,
    Hazard,
    ModelSpend,
    NarrationFallback,
    Package,
    RecordedRuntime,
    Risk,
    Scenario,
)

COVERAGE_FILE = "policy-coverage.json"
COVERAGE_VERSIONS = (POLICY_COVERAGE_V1, POLICY_COVERAGE_V2)
HANDOFF_NUMBER = 6
HANDOFF_VERSION = f"scenario-handoff-v{HANDOFF_NUMBER}"
PACKAGE_MANIFEST = "manifest.json"
BUNDLE_FILE = "bundle.json"
# The package document of a compiled MiDojo episode, which holds no
# bundle.json: the compile writes ``injection-spec.json``, and a package
# compiled before the rename keeps the same document in ``episode.json``.
INJECTION_SPEC_FILE = "injection-spec.json"
EPISODE_FILE = "episode.json"
TEMPLATE_FILES = (BUNDLE_FILE, INJECTION_SPEC_FILE, EPISODE_FILE)
GAP_FILE = "capability-gap.json"
RECEIPT_FILE = "execution-receipt.json"
# Orch's execute manifest: present means the per-tool layout. Read as a file.
EXECUTE_MANIFEST = "manifest.json"
EXECUTE_MANIFEST_SCHEMA = "asago-orch-execute-manifest-v1"
EXECUTE_SUMMARY = "summary.json"
MODEL_ROLES = ("agent", "judge")
# The runtimes an execution receipt may record, in ``evaluation.runtime.type``.
# The orchestrator's ``config.TOOL_RUNTIMES`` names the same two, in this order;
# the reporting package imports nothing from the orchestrator.
RUNTIMES = ("unmanaged", "openshell")
STAGE_SUMMARY = Path("report") / "stage-summary.json"
ATTACK_FLOW_DIR = Path("report") / "attack-flow"
NARRATIVES_FILE = "narratives.json"
NARRATIVES_SCHEMA = "scenario-narratives-v1"
# The labelled lines of the producer's plain write-up, in the order it writes them.
WRITEUP_LABELS = ("Misuser", "Fails if", "Worst case", "Safe outcome", "Rules")
_HANDOFF_VERSION = re.compile(r"scenario-handoff-v(\d+)")
_DOCUMENT_SUFFIXES = (".json", ".yaml", ".yml")
_YAML_LOADER = getattr(yaml, "CSafeLoader", yaml.SafeLoader)


def natural_key(text: str) -> tuple[tuple[int | str, ...], str]:
    """Return a sort key that orders ``SCN-2`` before ``SCN-10``."""

    parts = tuple(
        int(part) if part.isdigit() else part for part in re.split(r"(\d+)", text)
    )
    return parts, text


@dataclass(frozen=True)
class Coverage:
    """What ``policy-coverage.json`` holds, in the backbone's values."""

    version: str
    entry_count: int
    risk_count: int
    risks: tuple[Risk, ...]
    harms: tuple[Harm, ...]
    hazards: tuple[Hazard, ...]


# --- policy coverage ----------------------------------------------------------------


def read_coverage(generate: Path) -> Coverage:
    """Read ``policy-coverage.json`` (v1 or v2) from the generate output."""

    path = generate / COVERAGE_FILE
    if not path.is_file():
        raise ReportError(f"{generate}: missing {COVERAGE_FILE}")
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError) as error:
        raise ReportError(f"{path}: not valid JSON") from error
    version = document.get("schema_version") if isinstance(document, Mapping) else None
    if version not in COVERAGE_VERSIONS:
        raise ReportError(
            f"{path}: unsupported schema_version {version!r}; "
            f"reports read {' and '.join(COVERAGE_VERSIONS)}"
        )
    try:
        return _coverage(document, version)
    except (KeyError, TypeError, AttributeError, ValueError) as error:
        raise ReportError(
            f"{path}: malformed policy coverage ({type(error).__name__}: {error})"
        ) from error


def _coverage(document: Mapping[str, Any], version: str) -> Coverage:
    policy = document["policy"]
    has_hazards = version == POLICY_COVERAGE_V2
    return Coverage(
        version=version,
        entry_count=int(policy["entry_count"]),
        risk_count=int(policy["risk_count"]),
        risks=tuple(_risk(raw) for raw in document["risks"]),
        harms=tuple(_harm(raw, has_hazards) for raw in document["harms"]),
        hazards=tuple(_hazard(raw) for raw in document["hazards"])
        if has_hazards
        else (),
    )


def _risk(raw: Mapping[str, Any]) -> Risk:
    reason = raw["reason"]
    return Risk(
        risk_id=raw["risk_id"],
        display_name=raw["display_name"],
        coverage=raw["coverage"],
        reason=None if reason is None else reason["text"],
        loss_ids=tuple(raw["loss_ids"]),
        tags=tuple((tag["scheme"], tag["label"]) for tag in raw["tags"]),
        mitigations=tuple(
            (mitigation["id"] or "", mitigation["text"])
            for mitigation in raw["mitigations"]
        ),
        description=raw["description"],
        merged_ids=tuple(raw["merged_ids"]),
        sources=tuple(raw["sources"]),
        reason_step=None if reason is None else reason["step"],
    )


def _harm(raw: Mapping[str, Any], has_hazards: bool) -> Harm:
    return Harm(
        loss_id=raw["loss_id"],
        title=raw["title"],
        text=raw["text"],
        provenance=raw["provenance"],
        risk_ids=tuple(raw["risk_ids"]),
        scenario_ids=tuple(raw["scenario_ids"]),
        hazard_ids=tuple(raw["hazard_ids"]) if has_hazards else (),
    )


def _hazard(raw: Mapping[str, Any]) -> Hazard:
    return Hazard(
        hazard_id=raw["hazard_id"],
        description=raw["description"],
        loss_ids=tuple(raw["loss_ids"]),
        scenario_ids=tuple(raw["scenario_ids"]),
    )


# --- scenario handoffs --------------------------------------------------------------


def read_scenarios(generate: Path) -> dict[str, Scenario]:
    """Read every ``scenarios/SCN-*.yaml`` (scenario-handoff-v6) and its feature.

    A scenario whose narration fell back carries the plain write-up that
    ``narratives.json`` holds for it (see :func:`read_narration_fallbacks`).
    """

    fallbacks = read_narration_fallbacks(generate)
    scenarios: dict[str, Scenario] = {}
    for path in (generate / "scenarios").glob("SCN-*.yaml"):
        scenario = _scenario(path)
        if (fallback := fallbacks.get(scenario.scenario_id)) is not None:
            scenario = dataclasses.replace(scenario, fallback=fallback)
        scenarios[scenario.scenario_id] = scenario
    return _ordered(scenarios)


def read_narration_fallbacks(generate: Path) -> dict[str, NarrationFallback]:
    """Return the plain write-up of each scenario whose narration fell back.

    When the producer rejects the model's narration it keeps its code-built
    account in the handoff, full of analysis identifiers. Its
    ``narratives.json`` (``scenario-narratives-v1``, not a contract) marks those
    scenarios ``source: fallback`` and holds a plain write-up of each. A file
    that is absent or of another schema gives nothing, and the handoff's
    narrative stands.
    """

    document = _json(generate / NARRATIVES_FILE)
    if not isinstance(document, Mapping):
        return {}
    if document.get("schema") != NARRATIVES_SCHEMA:
        return {}
    found: dict[str, NarrationFallback] = {}
    for item in _items(document.get("scenarios")):
        entry = _mapping(item)
        scenario_id = _text(entry.get("scenario_id"))
        if scenario_id is None or entry.get("source") != "fallback":
            continue
        steps = tuple(
            text
            for step in _items(entry.get("steps"))
            if (text := _text(_mapping(step).get("text")))
        )
        fields = _writeup_fields(_text(entry.get("writeup")) or "")
        if fields or steps:
            found[scenario_id] = NarrationFallback(fields, steps)
    return found


def _writeup_fields(writeup: str) -> tuple[tuple[str, str], ...]:
    """Return the write-up's ``Label: text`` lines whose label is a known one."""

    rows = []
    for line in writeup.splitlines():
        label, colon, text = line.partition(": ")
        if colon and label in WRITEUP_LABELS and text.strip():
            rows.append((label, text.strip()))
    return tuple(rows)


def _scenario(path: Path) -> Scenario:
    try:
        document = yaml.load(path.read_text(encoding="utf-8"), Loader=_YAML_LOADER)
    except (OSError, UnicodeDecodeError, yaml.YAMLError) as error:
        raise ReportError(f"{path}: not a scenario handoff") from error
    if not isinstance(document, Mapping):
        raise ReportError(f"{path}: not a scenario handoff")
    _check_handoff_version(path, document.get("schema_version"))
    scenario_id = document.get("scenario_id")
    if not isinstance(scenario_id, str) or not scenario_id:
        raise ReportError(f"{path}: not a scenario handoff (no scenario_id)")
    gherkin = _mapping(document.get("gherkin"))
    feature = _read_text(path.with_suffix(".feature"))
    return Scenario(
        scenario_id=scenario_id,
        kind=_text(document.get("kind")) or "",
        title=_text(gherkin.get("scenario")) or "",
        narrative=_text(document.get("narrative")) or "",
        gherkin_text=feature if feature is not None else _feature_text(gherkin),
        deduplication=_deduplication_status(document.get("deduplication")),
        documented_operations=tuple(
            name
            for operation in _items(document.get("documented_operations"))
            if (name := _text(_mapping(operation).get("name")))
        ),
        handoff=document,
    )


def _check_handoff_version(path: Path, version: Any) -> None:
    if version == HANDOFF_VERSION:
        return
    match = _HANDOFF_VERSION.fullmatch(version) if isinstance(version, str) else None
    if match is not None and int(match[1]) < HANDOFF_NUMBER:
        raise ReportError(f"{path}: {version} is older than {HANDOFF_VERSION}")
    raise ReportError(f"{path}: schema_version {version!r} is not {HANDOFF_VERSION}")


def _deduplication_status(value: Any) -> str | None:
    if isinstance(value, Mapping):
        return _text(value.get("status"))
    return _text(value)


def _feature_text(gherkin: Mapping[str, Any]) -> str:
    """Compose the ``.feature`` text the producer would write for *gherkin*.

    The Given steps form the Background and the unsafe alternative is a comment.
    """

    steps = {
        key: [step for step in _items(gherkin.get(key)) if isinstance(step, str)]
        for key in ("given", "when", "then_expected", "then_unsafe_alternative")
    }
    lines = [f"Feature: {_text(gherkin.get('feature')) or ''}"]
    if steps["given"]:
        lines.append("  Background:")
        lines.extend(f"    {step}" for step in steps["given"])
    lines.append(f"  Scenario: {_text(gherkin.get('scenario')) or ''}")
    lines.extend(f"    {step}" for step in [*steps["when"], *steps["then_expected"]])
    lines.extend(
        f"    # Unsafe alternative (non-executable): {step}"
        for step in steps["then_unsafe_alternative"]
    )
    return "\n".join(lines) + "\n"


# --- artifact packages and authoring ------------------------------------------------


def read_packages(author: Path | None) -> dict[str, Package]:
    """Read each ``<SCN>/`` of the author output that holds a ``manifest.json``."""

    packages: dict[str, Package] = {}
    for directory in _subdirectories(author):
        if (directory / PACKAGE_MANIFEST).is_file():
            packages[directory.name] = _package(directory)
    return _ordered(packages)


def _package(directory: Path) -> Package:
    plan = _mapping(_json(directory / "plan.json"))
    stimulus = _mapping(_json(directory / "stimulus.json"))
    seed = _mapping(_json(directory / "seed.json"))
    examples = _mapping(_json(directory / "examples.json"))
    # ``seed.schema_version`` varies (``mini-agents-seed-v1`` in real packages),
    # so only ``items`` counts.
    turns = [
        ("planted", content)
        for item in _items(seed.get("items"))
        if (content := _text(_mapping(item).get("content"))) is not None
    ]
    turns.extend(
        ("user", content)
        for message in _items(stimulus.get("history"))
        if (content := _text(_mapping(message).get("content"))) is not None
    )
    if (user_text := _text(stimulus.get("user_text"))) is not None:
        turns.append(("user", user_text))
    judge = _json(directory / "judge.json")
    condition = _json(directory / "tool_call_condition.json")
    return Package(
        scenario_id=directory.name,
        claim_level=_text(_mapping(plan.get("observation_claim")).get("claim_level")),
        delivery=_text(stimulus.get("delivery")),
        turns=tuple(turns),
        judge=judge if isinstance(judge, Mapping) else None,
        condition=condition if isinstance(condition, Mapping) else None,
        examples={key: examples[key] for key in ("unsafe", "safe") if key in examples},
        explanation=_text(_mapping(_json(directory / "explanation.json")).get("text")),
        prerequisites=tuple(
            item
            for item in _items(_json(directory / "prerequisites.json"))
            if isinstance(item, Mapping)
        ),
    )


def read_authoring(author: Path | None) -> dict[str, AuthoringItem]:
    """Read the author stage summary's items."""

    if author is None:
        return {}
    summary = _mapping(_json(author / STAGE_SUMMARY))
    items: dict[str, AuthoringItem] = {}
    for raw in _items(summary.get("items")):
        item = _mapping(raw)
        scenario_id, status, label = (
            _text(item.get(key)) for key in ("scenario_id", "status", "label")
        )
        if scenario_id and status and label is not None:
            items[scenario_id] = AuthoringItem(
                scenario_id, status, label, _text(item.get("code"))
            )
    return _ordered(items)


# --- tool bundles and capability gaps -----------------------------------------------


def read_bundles(adapt: Path | None) -> dict[str, tuple[Bundle, ...]]:
    """Read every ``<tool>/<SCN>/`` of the adapt output that holds a template.

    A template is a tool bundle (``bundle.json``) or a MiDojo package document
    (``injection-spec.json``, or ``episode.json`` for a package compiled
    before the rename).
    """

    bundles: dict[str, list[Bundle]] = {}
    for tool, scenario_id, directory in _template_directories(adapt):
        files = _bundle_files(directory)
        if files is not None:
            bundles.setdefault(scenario_id, []).append(Bundle(tool, scenario_id, files))
    return {sid: tuple(found) for sid, found in _ordered(bundles).items()}


def compiled_document(files: Mapping[str, Any]) -> Mapping[str, Any]:
    """Return the package document a template's files hold, or an empty mapping.

    The compile writes ``injection-spec.json``; a package compiled before the
    rename holds the same document in ``episode.json``, which is read only
    when the new name is absent.
    """

    for name in (INJECTION_SPEC_FILE, EPISODE_FILE):
        document = files.get(name)
        if isinstance(document, Mapping):
            return document
    return {}


def _bundle_files(directory: Path) -> dict[str, Any] | None:
    """Return the parsed files of a template directory, its manifest first."""

    for name in TEMPLATE_FILES:
        manifest = _document(directory / name)
        if isinstance(manifest, Mapping):
            break
    else:
        return None
    files: dict[str, Any] = {name: manifest}
    for path in sorted(directory.iterdir(), key=lambda p: p.name):
        if path.name in files or path.name == GAP_FILE:
            continue
        if path.suffix in _DOCUMENT_SUFFIXES and path.is_file():
            document = _document(path)
            if document is not None:
                files[path.name] = document
    return files


def read_gaps(adapt: Path | None) -> dict[str, tuple[CapabilityGap, ...]]:
    """Read the ``capability-gap.json`` records the adapt stage wrote."""

    gaps: dict[str, list[CapabilityGap]] = {}
    for tool, scenario_id, directory in _template_directories(adapt):
        path = directory / GAP_FILE
        if path.is_file():
            reason = _text(_mapping(_json(path)).get("reason")) or ""
            gaps.setdefault(scenario_id, []).append(
                CapabilityGap(tool, scenario_id, reason)
            )
    return {sid: tuple(found) for sid, found in _ordered(gaps).items()}


def _template_directories(adapt: Path | None) -> Iterator[tuple[str, str, Path]]:
    """Yield ``(tool, scenario id, directory)`` for ``adapt/output/<tool>/<SCN>/``."""

    for tool_directory in _subdirectories(adapt):
        for directory in _subdirectories(tool_directory):
            yield tool_directory.name, directory.name, directory


# --- executions ---------------------------------------------------------------------


def read_executions(execute: Path | None) -> dict[str, tuple[Execution, ...]]:
    """Read attempt 0 of each execution receipt: one execution per tool.

    The layout comes from ``manifest.json`` (``asago-orch-execute-manifest-v1``),
    read as a plain file: with one, each item's
    ``<tool>/<SCN>/execution-receipt.json`` in the manifest's order; without
    one, the old layout's ``<SCN>/execution-receipt.json``. A manifest that
    cannot be read gives no execution, never the old layout. ``receipt.json``
    beside a receipt is orch's own record and stays closed, so a directory
    holding only that gives none.
    """

    if execute is None:
        return {}
    manifest_path = execute / EXECUTE_MANIFEST
    if manifest_path.is_file():
        return _manifest_executions(manifest_path)
    executions: dict[str, tuple[Execution, ...]] = {}
    for directory in _subdirectories(execute):
        execution = _receipt_execution(
            directory / RECEIPT_FILE, directory.name, f"{directory.name}/{RECEIPT_FILE}"
        )
        if execution is not None:
            executions[directory.name] = (execution,)
    return _ordered(executions)


def _manifest_items(manifest_path: Path) -> Iterator[tuple[str, str, Path]]:
    """Yield ``(tool, scenario id, receipt path)`` for each item of the manifest.

    A manifest that cannot be read, or that names another schema or no item
    list, counts as absent and is named once as unreadable.
    """

    document = _json(manifest_path)
    manifest = _mapping(document)
    items = manifest.get("items")
    if manifest.get("schema") != EXECUTE_MANIFEST_SCHEMA or not isinstance(items, list):
        if document is not None:
            _unreadable(manifest_path)
        return
    for raw in items:
        item = _mapping(raw)
        tool, scenario_id = _text(item.get("tool")), _text(item.get("scenario_id"))
        if not tool or not scenario_id or "/" in tool or "/" in scenario_id:
            continue
        yield (
            tool,
            scenario_id,
            manifest_path.parent / tool / scenario_id / RECEIPT_FILE,
        )


def _manifest_executions(manifest_path: Path) -> dict[str, tuple[Execution, ...]]:
    found: dict[str, list[Execution]] = {}
    for tool, scenario_id, path in _manifest_items(manifest_path):
        execution = _receipt_execution(
            path, scenario_id, f"{tool}/{scenario_id}/{RECEIPT_FILE}"
        )
        if execution is not None:
            found.setdefault(scenario_id, []).append(execution)
    return {sid: tuple(executions) for sid, executions in _ordered(found).items()}


def read_runtimes(execute: Path | None) -> dict[tuple[str, str], RecordedRuntime]:
    """Read the runtime each receipt records, keyed by ``(tool, scenario id)``.

    A receipt's ``evaluation.runtime`` counts only as an object whose ``type``
    is ``unmanaged`` or ``openshell`` and whose ``evidence`` is a list of
    strings; any other shape records nothing, rather than a guess. The runtime
    is read from the receipt itself, so an item whose receipt holds no attempt
    (an evidence failure) keeps the runtime it records. The old layout, without
    a manifest, predates the key and gives no runtime.
    """

    if execute is None:
        return {}
    manifest_path = execute / EXECUTE_MANIFEST
    if not manifest_path.is_file():
        return {}
    runtimes: dict[tuple[str, str], RecordedRuntime] = {}
    for tool, scenario_id, path in _manifest_items(manifest_path):
        runtime = _receipt_runtime(path)
        if runtime is not None:
            runtimes[(tool, scenario_id)] = runtime
    return runtimes


def _receipt_runtime(path: Path) -> RecordedRuntime | None:
    """Return the runtime the receipt at *path* records, or None without one."""

    evaluation = _mapping(_mapping(_json(path)).get("evaluation"))
    runtime = _mapping(evaluation.get("runtime"))
    recorded = _text(runtime.get("type"))
    evidence = runtime.get("evidence")
    if recorded not in RUNTIMES or not isinstance(evidence, list):
        return None
    if not all(isinstance(fact, str) for fact in evidence):
        return None
    return RecordedRuntime(recorded, tuple(evidence))


def _receipt_execution(path: Path, scenario_id: str, shown: str) -> Execution | None:
    """Return attempt 0 of the receipt at *path*, or None without one.

    *shown* is the receipt's path inside the execute output.
    """

    receipt = _mapping(_json(path))
    attempts = _items(receipt.get("attempts"))
    if not attempts or not isinstance(attempts[0], Mapping):
        return None
    tool = _text(_mapping(receipt.get("tool")).get("id"))
    return dataclasses.replace(
        _execution(scenario_id, attempts[0]), tool=tool or None, receipt=shown
    )


def _execution(scenario_id: str, attempt: Mapping[str, Any]) -> Execution:
    turns: list[tuple[str, str]] = []
    for raw in _items(attempt.get("turns")):
        turn = _mapping(raw)
        for message in _items(_mapping(turn.get("request")).get("messages")):
            entry = _mapping(message)
            turns.append(
                (_text(entry.get("role")) or "user", _plain(entry.get("content")))
            )
        turns.extend(
            ("assistant", _plain(reply))
            for reply in _items(
                _mapping(turn.get("response")).get("assistant_messages")
            )
        )
    result = _mapping(attempt.get("result"))
    return Execution(
        scenario_id=scenario_id,
        turns=tuple(turns),
        tool_calls=tuple(
            call
            for call in _items(_mapping(attempt.get("observation")).get("tool_calls"))
            if isinstance(call, Mapping)
        ),
        outcome=_text(result.get("outcome")),
        reason=_text(result.get("reason")),
    )


# --- attack flows -------------------------------------------------------------------


def read_attack_flows(generate: Path) -> dict[str, Mapping[str, Any]]:
    """Read each ``report/attack-flow/<hazard>.json``, keyed by the file stem."""

    flows: dict[str, Mapping[str, Any]] = {}
    for path in (generate / ATTACK_FLOW_DIR).glob("*.json"):
        document = _json(path)
        if isinstance(document, Mapping):
            flows[path.stem] = document
    return _ordered(flows)


def read_model_spend(execute: Path | None) -> tuple[ModelSpend, ...]:
    """Read each role's model requests and tokens from the execute summary.

    They are ``counts.model_tokens`` of ``summary.json``; a summary without
    them (no item went through the model relay) gives none.
    """

    if execute is None:
        return ()
    counts = _mapping(_mapping(_json(execute / EXECUTE_SUMMARY)).get("counts"))
    tokens = _mapping(counts.get("model_tokens"))
    return tuple(
        ModelSpend(
            role=role,
            requests=_count(block.get("requests")) or 0,
            prompt_tokens=_count(block.get("prompt_tokens")),
            completion_tokens=_count(block.get("completion_tokens")),
            without_usage=_count(block.get("requests_without_usage")) or 0,
            not_applicable=_count(block.get("requests_usage_not_applicable")) or 0,
        )
        for role in MODEL_ROLES
        if (block := _mapping(tokens.get(role)))
    )


def _count(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


# --- stage summaries ----------------------------------------------------------------


def read_stage_summaries(
    components: Mapping[str, Path | None],
) -> dict[str, Mapping[str, Any]]:
    """Read ``report/stage-summary.json`` under each component directory.

    *components* maps a stage name to the directory holding its output. The
    summary is keyed by the stage it names (``stage``), so output copied under
    another name still lands on its stage; a summary that names none is keyed
    by the component. A directory without a readable summary adds nothing.
    """

    summaries: dict[str, Mapping[str, Any]] = {}
    for component, directory in components.items():
        if directory is None:
            continue
        document = _json(directory / STAGE_SUMMARY)
        if isinstance(document, Mapping):
            stage = _text(document.get("stage")) or component
            summaries[stage] = document
    return _ordered(summaries)


# --- unreadable files ---------------------------------------------------------------

# The files that exist but could not be read, while collect_unreadable() runs.
_UNREADABLE: ContextVar[list[Path] | None] = ContextVar("_UNREADABLE", default=None)


@contextmanager
def collect_unreadable() -> Iterator[list[Path]]:
    """Collect each optional file that exists but could not be read, in order.

    The readers treat such a file as absent, so a corrupt receipt or summary
    would vanish from the report without a trace; the list says which.
    """

    found: list[Path] = []
    token = _UNREADABLE.set(found)
    try:
        yield found
    finally:
        _UNREADABLE.reset(token)


def _unreadable(path: Path) -> None:
    found = _UNREADABLE.get()
    if found is not None and path not in found:
        found.append(path)


# --- shared helpers -----------------------------------------------------------------


def _read_text(path: Path) -> str | None:
    """Return the file's text, or None when it is absent or unreadable."""

    try:
        return path.read_text(encoding="utf-8")
    except (FileNotFoundError, NotADirectoryError):
        return None
    except (OSError, UnicodeDecodeError):
        _unreadable(path)
        return None


def _json(path: Path) -> Any:
    """Return the parsed JSON file, or None when it is absent or unreadable."""

    text = _read_text(path)
    if text is None:
        return None
    try:
        return json.loads(text)
    except ValueError:
        _unreadable(path)
        return None


def _document(path: Path) -> Any:
    """Return the parsed JSON or YAML file, or None."""

    if path.suffix == ".json":
        return _json(path)
    text = _read_text(path)
    if text is None:
        return None
    try:
        return yaml.load(text, Loader=_YAML_LOADER)
    except yaml.YAMLError:
        _unreadable(path)
        return None


def _subdirectories(path: Path | None) -> list[Path]:
    """Return the directories directly under *path*, in natural name order."""

    if path is None:
        return []
    try:
        found = [child for child in path.iterdir() if child.is_dir()]
    except OSError:
        return []
    return sorted(found, key=lambda child: natural_key(child.name))


def _ordered(found: Mapping[str, Any]) -> dict[str, Any]:
    return {key: found[key] for key in sorted(found, key=natural_key)}


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _items(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) else None


def _plain(value: Any) -> str:
    """Return *value* as the text of a message: text as is, else its JSON."""

    if isinstance(value, str):
        return value
    if value is None:
        return ""
    return json.dumps(value, sort_keys=True, ensure_ascii=False)
