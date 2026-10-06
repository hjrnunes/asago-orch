from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from asago_orch.run.handoff import (
    DEFAULT_ITEM_FILTERS,
    ItemSkip,
    author_skip,
    duplicate_of,
    no_skip,
    non_executable_reason,
)

_ANALYTICAL = "observation: {assessment: {disposition: analytical_only%s}}\n"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("", None),
        ("- a list\n", None),
        ("observation: 1\n", None),
        ("observation: {assessment: {disposition: executable}}\n", None),
        (_ANALYTICAL % "", "unspecified"),
        (_ANALYTICAL % ", reason: ' why '", "why"),
        (_ANALYTICAL % ", reason: ' '", "unspecified"),
        (_ANALYTICAL % ", reason: 7", "unspecified"),
    ],
)
def test_non_executable_reason_reads_the_producer_assessment(
    text: str, expected: str | None
) -> None:
    assert non_executable_reason(yaml.safe_load(text)) == expected


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("deduplication: {status: unique}\n", None),
        ("deduplication: duplicate\n", None),
        ("deduplication: {status: duplicate, duplicate_of: ' '}\n", None),
        ("deduplication: {status: duplicate, duplicate_of: 7}\n", None),
        ("deduplication: {status: duplicate, duplicate_of: ' A '}\n", ("A", {})),
        ("deduplication: {status: duplicate, duplicate_of: A, key: [1]}\n", ("A", {})),
        (
            "deduplication: {status: duplicate, duplicate_of: A, key: {uca: 1}}\n",
            ("A", {"uca": 1}),
        ),
    ],
)
def test_duplicate_of_reads_the_producer_deduplication(
    text: str, expected: tuple | None
) -> None:
    assert duplicate_of(yaml.safe_load(text)) == expected


def _write(tmp_path: Path, text: str | bytes | None) -> Path:
    item = tmp_path / "SCN-1.yaml"
    if isinstance(text, bytes):
        item.write_bytes(text)
    elif text is not None:
        item.write_text(text, encoding="utf-8")
    return item


@pytest.mark.parametrize("text", [None, "{not yaml", b"reason: \xff\n", "id: SCN-1\n"])
def test_author_skip_runs_unmarked_or_unreadable_items(
    tmp_path: Path, text: str | bytes | None
) -> None:
    assert author_skip(_write(tmp_path, text)) is None


def test_author_skip_reports_an_analytical_only_scenario(tmp_path: Path) -> None:
    item = _write(tmp_path, _ANALYTICAL % ", reason: no_observable_outcome")

    assert author_skip(item) == ItemSkip(
        reason={
            "kind": "not_authored",
            "code": "non_executable",
            "reason": "no_observable_outcome",
        },
        label="not_authored:non_executable:no_observable_outcome",
    )


def test_author_skip_prefers_the_duplicate_mark(tmp_path: Path) -> None:
    item = _write(
        tmp_path,
        "deduplication: {status: duplicate, duplicate_of: SCN-0, key: {uca: 1}}\n"
        + _ANALYTICAL % ", reason: r",
    )

    assert author_skip(item) == ItemSkip(
        reason={
            "kind": "not_authored",
            "code": "duplicate",
            "duplicate_of": "SCN-0",
            "deduplication_key": {"uca": 1},
        },
        label="not_authored:duplicate:SCN-0",
    )


def test_only_authoring_filters_items_by_default(tmp_path: Path) -> None:
    item = _write(tmp_path, _ANALYTICAL % "")

    assert dict(DEFAULT_ITEM_FILTERS) == {"author": author_skip}
    assert no_skip(item) is None
