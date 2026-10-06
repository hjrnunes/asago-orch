"""Content-based protection against gold answers entering early stages."""

from __future__ import annotations

import hashlib
import json
import re
from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any

import yaml

from asago_orch.config import ConfigError, ProjectsConfig

_MIN_SUBTREE_BYTES = 256
_MIN_STRING_CHARS = 120
_WHITESPACE = re.compile(r"\s+")
_STRUCTURAL_HASH_VERSION = b"asago-gold-subtree-v1\0"


class GoldLeakError(ConfigError):
    """A stage command attempts to access the configured gold directory."""


class GoldGuardError(ConfigError):
    """A stage input contains content from the configured gold corpus."""


def _canonical_json(value: Any) -> bytes:
    """Return the compact, sorted-key representation used for exact matches."""

    return json.dumps(
        _json_compatible(value),
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")


def _json_compatible(value: Any) -> Any:
    """Convert YAML-only scalar types to deterministic JSON values."""

    if isinstance(value, Mapping):
        return {str(key): _json_compatible(child) for key, child in value.items()}
    if isinstance(value, list):
        return [_json_compatible(child) for child in value]
    if isinstance(value, (datetime, date)):
        return value.isoformat()
    if isinstance(value, tuple):
        return [_json_compatible(child) for child in value]
    return value


def _parse_structured(path: Path, raw: bytes) -> Any | None:
    """Parse JSON/YAML candidates, treating plain text as unstructured."""

    if path.suffix.lower() not in {".json", ".yaml", ".yml"}:
        return None
    try:
        if path.suffix.lower() == ".json":
            return json.loads(raw)
        return yaml.safe_load(raw)
    except (UnicodeDecodeError, json.JSONDecodeError, yaml.YAMLError):
        return None


def _canonical_scalar(value: Any) -> bytes:
    """Serialize scalar values with the same JSON rules as structured data."""

    return _canonical_json(value)


_SubtreeRecord = tuple[tuple[str, int], Any]


def _subtree_records(value: Any) -> tuple[str, int, list[_SubtreeRecord]]:
    """Return one subtree hash and every descendant hash without rehashing.

    Each record pairs ``(digest, size)`` with the node it describes, so a
    match can be inspected without walking the document again.
    """

    digest = hashlib.sha256()
    digest.update(_STRUCTURAL_HASH_VERSION)
    records: list[_SubtreeRecord] = []
    if isinstance(value, Mapping):
        digest.update(b"object\0")
        size = 2
        for key in sorted(value, key=lambda item: str(item)):
            key_bytes = _canonical_scalar(str(key))
            child_digest, child_size, child_records = _subtree_records(value[key])
            digest.update(len(key_bytes).to_bytes(8, "big"))
            digest.update(key_bytes)
            digest.update(bytes.fromhex(child_digest))
            size += len(key_bytes) + 1 + child_size
            records.extend(child_records)
        size += max(0, len(value) - 1)
    elif isinstance(value, list):
        digest.update(b"array\0")
        size = 2
        for child in value:
            child_digest, child_size, child_records = _subtree_records(child)
            digest.update(bytes.fromhex(child_digest))
            size += child_size
            records.extend(child_records)
        size += max(0, len(value) - 1)
    else:
        scalar = _canonical_scalar(value)
        digest.update(scalar)
        leaf = hashlib.sha256(digest.digest()).hexdigest(), len(scalar)
        return leaf[0], leaf[1], [(leaf, value)]
    result = digest.hexdigest(), size
    return result[0], result[1], [(result, value), *records]


def _iter_subtrees(value: Any) -> Iterator[tuple[str, int]]:
    """Yield every mapping/list subtree and scalar representation."""

    _, _, records = _subtree_records(value)
    for record, _node in records:
        yield record


def _iter_leaves(value: Any) -> Iterator[Any]:
    """Yield scalar values; mapping keys are schema, not content."""

    if isinstance(value, Mapping):
        for child in value.values():
            yield from _iter_leaves(child)
    elif isinstance(value, list):
        for child in value:
            yield from _iter_leaves(child)
    else:
        yield value


def _iter_strings(value: Any) -> Iterator[str]:
    if isinstance(value, str):
        yield value
    elif isinstance(value, Mapping):
        for child in value.values():
            yield from _iter_strings(child)
    elif isinstance(value, list):
        for child in value:
            yield from _iter_strings(child)


def _normalized_whitespace(value: str) -> str:
    return _WHITESPACE.sub(" ", value).strip()


@dataclass(frozen=True)
class GoldGuardMatch:
    """A gold match without copying any answer content into diagnostics."""

    candidate: Path
    check: str
    corpus_path: Path

    def detail(self, gold_dir: Path) -> str:
        try:
            corpus = self.corpus_path.relative_to(gold_dir).as_posix()
        except ValueError:
            corpus = str(self.corpus_path)
        return (
            f"gold guard {self.check} match: candidate {self.candidate} "
            f"matches corpus file {corpus}"
        )


@dataclass(frozen=True)
class SuppliedContent:
    """Values and text from the run's gold-free supplied inputs.

    A partial match made only of supplied content carries nothing the stage
    could not have read from its own inputs, such as a list of risk IDs
    copied from the supplied risk extraction.
    """

    scalars: frozenset[bytes]
    texts: tuple[str, ...]

    @classmethod
    def from_files(cls, paths: Iterable[Path | str]) -> SuppliedContent:
        scalars: set[bytes] = set()
        texts: list[str] = []
        for path in dict.fromkeys(Path(item).resolve() for item in paths):
            try:
                raw = path.read_bytes()
            except OSError:
                continue
            texts.append(_normalized_whitespace(raw.decode("utf-8", "replace")))
            structured = _parse_structured(path, raw)
            if structured is None:
                continue
            scalars.update(_canonical_scalar(leaf) for leaf in _iter_leaves(structured))
            texts.extend(
                _normalized_whitespace(value) for value in _iter_strings(structured)
            )
        return cls(scalars=frozenset(scalars), texts=tuple(texts))

    def covers_subtree(self, node: Any) -> bool:
        leaves = [_canonical_scalar(leaf) for leaf in _iter_leaves(node)]
        return bool(leaves) and all(leaf in self.scalars for leaf in leaves)

    def covers_string(self, normalized: str) -> bool:
        return any(normalized in text for text in self.texts)


_NO_SUPPLIED_CONTENT = SuppliedContent(scalars=frozenset(), texts=())


@dataclass(frozen=True)
class _Corpus:
    files: tuple[Path, ...]
    raw_digests: Mapping[str, Path]
    canonical_digests: Mapping[str, Path]
    subtree_digests: Mapping[tuple[str, int], Path]
    strings: tuple[tuple[str, Path], ...]


class GoldGuard:
    """Build a bounded answer corpus and check candidate files against it."""

    def __init__(self, gold_dir: Path | str, answer_globs: Iterable[str]) -> None:
        self.gold_dir = Path(gold_dir).resolve()
        self.answer_globs = tuple(answer_globs)
        self._corpus = self._build_corpus()

    @classmethod
    def from_config(cls, config: ProjectsConfig) -> GoldGuard:
        return cls(config.gold_dir, config.gold_guard_answers)

    @property
    def corpus_files(self) -> tuple[Path, ...]:
        return self._corpus.files

    def check_file(
        self,
        candidate: Path | str,
        supplied: SuppliedContent = _NO_SUPPLIED_CONTENT,
    ) -> tuple[GoldGuardMatch, ...]:
        """Return every content match for one candidate file.

        Embedded-subtree and long-string matches made entirely of
        ``supplied`` content are ignored. Whole-file matches always count.
        """

        path = Path(candidate).resolve()
        raw = _read_candidate(path)
        if raw is None:
            return ()

        structured = _parse_structured(path, raw)
        matches = [
            *self._whole_file_matches(path, raw, structured),
            *self._subtree_matches(path, structured, supplied),
            *self._string_matches(path, raw, structured, supplied),
        ]
        return tuple(_deduplicate_matches(matches))

    def _whole_file_matches(
        self, path: Path, raw: bytes, structured: Any | None
    ) -> list[GoldGuardMatch]:
        matches: list[GoldGuardMatch] = []
        raw_digest = hashlib.sha256(raw).hexdigest()
        corpus_path = self._corpus.raw_digests.get(raw_digest)
        if corpus_path is not None:
            matches.append(GoldGuardMatch(path, "raw_sha256", corpus_path))
        if structured is not None:
            canonical_digest = hashlib.sha256(_canonical_json(structured)).hexdigest()
            corpus_path = self._corpus.canonical_digests.get(canonical_digest)
            if corpus_path is not None:
                matches.append(GoldGuardMatch(path, "canonical_json", corpus_path))
        return matches

    def _subtree_matches(
        self, path: Path, structured: Any | None, supplied: SuppliedContent
    ) -> list[GoldGuardMatch]:
        """Return at most one embedded-subtree match not covered by supplied."""

        if structured is None:
            return []
        _, _, records = _subtree_records(structured)
        for subtree, node in records:
            if subtree[1] < _MIN_SUBTREE_BYTES:
                continue
            corpus_path = self._corpus.subtree_digests.get(subtree)
            if corpus_path is not None and not supplied.covers_subtree(node):
                return [GoldGuardMatch(path, "embedded_subtree", corpus_path)]
        return []

    def _string_matches(
        self,
        path: Path,
        raw: bytes,
        structured: Any | None,
        supplied: SuppliedContent,
    ) -> list[GoldGuardMatch]:
        """Return at most one long-string match not covered by supplied."""

        candidate_texts = [_normalized_whitespace(raw.decode("utf-8", "replace"))]
        if structured is not None:
            candidate_texts.extend(
                _normalized_whitespace(value) for value in _iter_strings(structured)
            )
        for string_value, corpus_path in self._corpus.strings:
            normalized = _normalized_whitespace(string_value)
            if (
                normalized
                and any(normalized in text for text in candidate_texts)
                and not supplied.covers_string(normalized)
            ):
                return [GoldGuardMatch(path, "long_string", corpus_path)]
        return []

    def scan(
        self,
        candidates: Iterable[Path | str],
        supplied_inputs: Iterable[Path | str] = (),
    ) -> tuple[GoldGuardMatch, ...]:
        """Check candidates in stable order and return all unique matches.

        ``supplied_inputs`` must already be trusted gold-free files; a
        candidate listed there would otherwise excuse its own content.
        """

        supplied = SuppliedContent.from_files(supplied_inputs)
        matches: list[GoldGuardMatch] = []
        for candidate in sorted((Path(path) for path in candidates), key=str):
            matches.extend(self.check_file(candidate, supplied))
        return tuple(_deduplicate_matches(matches))

    def _answer_files(self) -> tuple[Path, ...]:
        return tuple(
            sorted(
                {
                    path.resolve()
                    for pattern in self.answer_globs
                    for path in self.gold_dir.glob(pattern)
                    if path.is_file()
                }
            )
        )

    def _build_corpus(self) -> _Corpus:
        files = self._answer_files()
        raw_digests: dict[str, Path] = {}
        canonical_digests: dict[str, Path] = {}
        subtree_digests: dict[tuple[str, int], Path] = {}
        strings: list[tuple[str, Path]] = []

        for path in files:
            try:
                raw = path.read_bytes()
            except OSError:
                continue
            raw_digests.setdefault(hashlib.sha256(raw).hexdigest(), path)
            structured = _parse_structured(path, raw)
            if structured is None:
                continue
            canonical_digests.setdefault(
                hashlib.sha256(_canonical_json(structured)).hexdigest(),
                path,
            )
            for subtree in _iter_subtrees(structured):
                if subtree[1] >= _MIN_SUBTREE_BYTES:
                    subtree_digests.setdefault(subtree, path)
            strings.extend(
                (value, path)
                for value in _iter_strings(structured)
                if len(value) >= _MIN_STRING_CHARS
            )
        return _Corpus(
            files=files,
            raw_digests=raw_digests,
            canonical_digests=canonical_digests,
            subtree_digests=subtree_digests,
            strings=tuple(strings),
        )


def _read_candidate(path: Path) -> bytes | None:
    """Return a candidate's bytes, or None when it is not a readable file."""

    if not path.is_file():
        return None
    try:
        return path.read_bytes()
    except OSError:
        return None


def _deduplicate_matches(
    matches: Iterable[GoldGuardMatch],
) -> Iterator[GoldGuardMatch]:
    seen: set[tuple[Path, str, Path]] = set()
    for match in matches:
        key = (match.candidate, match.check, match.corpus_path)
        if key not in seen:
            seen.add(key)
            yield match


__all__ = ["GoldGuard", "GoldGuardMatch", "SuppliedContent"]
