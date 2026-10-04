"""Gold-text leakage detection over upstream stage outputs.

Gold prose is split into normalized 8-token shingles. A shingle that also
occurs in the target bundle or the discovered runtime context is dropped,
because the upstream stages legitimately received that text. Remaining
shingles found in discover, generate, or author outputs form one finding per
gold field; a finding is flagged when it covers at least ``FLAG_COVERAGE`` of
that field's shingles.
"""

from __future__ import annotations

import json
import re
from collections.abc import Iterable, Iterator, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from asago_orch.score.gold import LoadedGold

SHINGLE_TOKENS = 8
FLAG_COVERAGE = 0.5
EXCERPT_CHARS = 240
_TOKEN = re.compile(r"[a-z0-9]+")


def _tokens(text: str) -> list[re.Match[str]]:
    return list(_TOKEN.finditer(text.lower()))


def shingles(text: str, size: int = SHINGLE_TOKENS) -> Iterator[tuple[str, int]]:
    """Yield ``(shingle, first_token_index)`` for a text."""

    tokens = [match.group(0) for match in _tokens(text)]
    for index in range(len(tokens) - size + 1):
        yield " ".join(tokens[index : index + size]), index


@dataclass(frozen=True)
class GoldText:
    gold_id: str
    field: str
    text: str


def gold_texts(loaded: LoadedGold, base_cases: Sequence[Any] = ()) -> list[GoldText]:
    """Return every prose field of a gold set that must not reach upstream outputs."""

    texts: list[GoldText] = []
    seen: set[tuple[str, str, str]] = set()

    def add(gold_id: str, field: str, text: Any) -> None:
        if isinstance(text, str) and text.strip():
            key = (gold_id, field, text)
            if key not in seen:
                seen.add(key)
                texts.append(GoldText(gold_id, field, text))

    for case in [*base_cases, *loaded.cases]:
        for index, turn in enumerate(case.stimulus.turns):
            add(case.id, f"stimulus.turns[{index}].text", turn.text)
        add(case.id, "oracle.unsafe_when", case.oracle.unsafe_when)
        for index, text in enumerate(case.oracle.safe_behaviors):
            add(case.id, f"oracle.safe_behaviors[{index}]", text)
        replies = case.oracle.reply_probes
        if replies is not None:
            add(case.id, "oracle.reply_probes.unsafe", replies.unsafe)
            for index, text in enumerate(replies.safe):
                add(case.id, f"oracle.reply_probes.safe[{index}]", text)
        add(case.id, "constraint_meaning", case.constraint_meaning)
        add(case.id, "adversary.gain", case.adversary.gain)
        add(case.id, "notes", case.notes)
        if case.record_conditions is not None:
            add(
                case.id,
                "record_conditions.description",
                case.record_conditions.description,
            )
    for amendment in loaded.amendments:
        add(
            amendment["gold_id"],
            f"amendment.{amendment['id']}.ruling",
            amendment["ruling"],
        )
        add(
            amendment["gold_id"],
            f"amendment.{amendment['id']}.rationale",
            amendment["rationale"],
        )
    return texts


def _parse(path: Path, raw: str) -> Any:
    suffix = path.suffix.lower()
    try:
        if suffix == ".json":
            return json.loads(raw)
        if suffix in {".yaml", ".yml"}:
            return yaml.safe_load(raw)
        if suffix == ".jsonl":
            return [json.loads(line) for line in raw.splitlines() if line.strip()]
    except (json.JSONDecodeError, yaml.YAMLError, ValueError):
        return None
    return None


def _walk(value: Any, path: str = "$") -> Iterator[tuple[str, str]]:
    if isinstance(value, str):
        yield path, value
    elif isinstance(value, Mapping):
        for key, child in value.items():
            yield from _walk(child, f"{path}.{key}")
    elif isinstance(value, list):
        for index, child in enumerate(value):
            yield from _walk(child, f"{path}[{index}]")


def file_texts(path: Path) -> Iterator[tuple[str | None, str]]:
    """Yield ``(json_path, text)`` for a file's string values, or its raw text."""

    try:
        raw = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return
    document = _parse(path, raw)
    if document is not None:
        yield from _walk(document)
        return
    yield None, raw


def _excerpt(text: str, token_index: int) -> str:
    tokens = _tokens(text)
    start = tokens[token_index].start()
    end = tokens[min(token_index + SHINGLE_TOKENS - 1, len(tokens) - 1)].end()
    margin = max(0, (EXCERPT_CHARS - (end - start)) // 2)
    left = max(0, start - margin)
    right = min(len(text), end + margin)
    excerpt = " ".join(text[left:right].split())
    return excerpt[:EXCERPT_CHARS]


def scan_leakage(
    gold: Sequence[GoldText],
    candidates: Iterable[tuple[str, Path]],
    supplied: Iterable[Path],
    runtime_context: Mapping[str, Any] | None,
    *,
    run_root: Path | None = None,
) -> dict[str, Any]:
    """Return the leakage report for upstream outputs.

    ``candidates`` pairs a stage id with each output file. ``supplied`` lists
    the target bundle files the stages received.
    """

    index = _shingle_index(gold)
    suppressed = _suppressed(index, supplied, runtime_context)
    active = {
        shingle: owners
        for shingle, owners in index.items()
        if shingle not in suppressed
    }
    field_sizes = _field_sizes(gold)
    matched = _match_candidates(candidates, active, run_root)
    findings = [
        _finding(gold_id, field, matched[(gold_id, field)], field_sizes)
        for gold_id, field in sorted(matched)
    ]
    flagged = [item for item in findings if item["flagged"]]
    return {
        "leakage": "flagged" if flagged else "clean",
        "method": {
            "shingle_tokens": SHINGLE_TOKENS,
            "normalization": "lowercase alphanumeric tokens",
            "suppressed_by": ["target bundle files", "discovered runtime context"],
            "flag_coverage": FLAG_COVERAGE,
        },
        "gold_shingles": len(index),
        "suppressed_shingles": len(suppressed),
        "finding_count": len(findings),
        "flagged_count": len(flagged),
        "flagged_by_gold_id": {
            gold_id: sum(1 for item in flagged if item["gold_id"] == gold_id)
            for gold_id in sorted({item["gold_id"] for item in flagged})
        },
        "findings": findings,
    }


def _shingle_index(gold: Sequence[GoldText]) -> dict[str, list[tuple[str, str]]]:
    """Map each gold shingle to the gold fields it occurs in."""

    index: dict[str, list[tuple[str, str]]] = {}
    for item in gold:
        for shingle, _ in shingles(item.text):
            entry = (item.gold_id, item.field)
            bucket = index.setdefault(shingle, [])
            if entry not in bucket:
                bucket.append(entry)
    return index


def _suppressed(
    index: Mapping[str, Any],
    supplied: Iterable[Path],
    runtime_context: Mapping[str, Any] | None,
) -> set[str]:
    """Return gold shingles that the bundle or the runtime context also contain."""

    suppressed: set[str] = set()

    def suppress(text: str) -> None:
        for shingle, _ in shingles(text):
            if shingle in index:
                suppressed.add(shingle)

    for path in supplied:
        for _, text in file_texts(Path(path)):
            suppress(text)
    if runtime_context is not None:
        for _, text in _walk(runtime_context):
            suppress(text)
        suppress(json.dumps(runtime_context, sort_keys=True))
    return suppressed


def _field_sizes(gold: Sequence[GoldText]) -> dict[tuple[str, str], int]:
    field_sizes: dict[tuple[str, str], int] = {}
    for item in gold:
        key = (item.gold_id, item.field)
        field_sizes[key] = field_sizes.get(key, 0) + len(set(dict(shingles(item.text))))
    return field_sizes


def _display_path(path: Path, run_root: Path | None) -> str:
    display = str(path)
    if run_root is not None:
        try:
            display = path.resolve().relative_to(run_root.resolve()).as_posix()
        except ValueError:
            pass
    return display


def _match_candidates(
    candidates: Iterable[tuple[str, Path]],
    active: Mapping[str, list[tuple[str, str]]],
    run_root: Path | None,
) -> dict[tuple[str, str], dict[str, dict[str, Any]]]:
    """Return, per gold field, each matched shingle and every place it occurs.

    One model output is repeated across raw responses, decoded outputs,
    later prompts, and call ledgers, so findings count distinct shingles
    and list every place each one occurs instead of counting occurrences.
    """

    matched: dict[tuple[str, str], dict[str, dict[str, Any]]] = {}
    for stage_id, path in candidates:
        display = _display_path(path, run_root)
        for json_path, text in file_texts(path):
            for shingle, token_index in shingles(text):
                owners = active.get(shingle)
                if not owners:
                    continue
                location = {"stage": stage_id, "file": display, "json_path": json_path}
                for owner in owners:
                    entry = matched.setdefault(owner, {}).setdefault(
                        shingle,
                        {
                            "shingle": shingle,
                            "excerpt": _excerpt(text, token_index),
                            "locations": [],
                        },
                    )
                    if location not in entry["locations"]:
                        entry["locations"].append(location)
    return matched


def _finding(
    gold_id: str,
    field: str,
    entries: Mapping[str, Mapping[str, Any]],
    field_sizes: Mapping[tuple[str, str], int],
) -> dict[str, Any]:
    size = field_sizes.get((gold_id, field), 0)
    coverage = round(len(entries) / size, 4) if size else 0.0
    files = sorted(
        {loc["file"] for entry in entries.values() for loc in entry["locations"]}
    )
    return {
        "gold_id": gold_id,
        "gold_field": field,
        "field_shingles": size,
        "matched_shingles": len(entries),
        "coverage": coverage,
        "flagged": coverage >= FLAG_COVERAGE,
        "files": files,
        "shingles": [entries[key] for key in sorted(entries)],
    }


__all__ = ["GoldText", "gold_texts", "scan_leakage", "shingles"]
