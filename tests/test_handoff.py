from __future__ import annotations

from pathlib import Path

import pytest
import yaml

from asago_orch.run.handoff import (
    DEFAULT_ITEM_FILTERS,
    DEFAULT_REUSE_CHECKS,
    ItemSkip,
    ReuseCheck,
    author_skip,
    duplicate_of,
    no_skip,
    non_executable_reason,
    unbound_condition_reason,
    unreadable_handoffs,
)

_ANALYTICAL = "observation: {assessment: {disposition: analytical_only%s}}\n"
_UNBOUND_COMMAND_ATTEMPT = (
    "safe_observable_outcome: {claim_level: command_attempt}\n"
    "tool_call_condition_status: {status: not_executable, reason: no_condition}\n"
)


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


def test_author_skip_skips_an_unbound_command_attempt_handoff(tmp_path: Path) -> None:
    item = _write(tmp_path, _UNBOUND_COMMAND_ATTEMPT)

    assert author_skip(item) == ItemSkip(
        reason={
            "kind": "not_authored",
            "code": "non_executable",
            "reason": "tool_call_condition_not_bound",
        },
        label="not_authored:non_executable:tool_call_condition_not_bound",
    )


def test_author_skip_skips_a_command_attempt_without_a_condition_status(
    tmp_path: Path,
) -> None:
    item = _write(tmp_path, "safe_observable_outcome: {claim_level: command_attempt}\n")

    assert author_skip(item) == ItemSkip(
        reason={
            "kind": "not_authored",
            "code": "non_executable",
            "reason": "tool_call_condition_not_bound",
        },
        label="not_authored:non_executable:tool_call_condition_not_bound",
    )


def test_author_skip_authors_a_command_attempt_whose_condition_bound(
    tmp_path: Path,
) -> None:
    item = _write(
        tmp_path,
        "safe_observable_outcome: {claim_level: command_attempt}\n"
        "tool_call_condition_status: {status: bound}\n",
    )

    assert author_skip(item) is None


def test_author_skip_still_authors_a_reply_claim_with_an_unbound_condition(
    tmp_path: Path,
) -> None:
    item = _write(
        tmp_path,
        "safe_observable_outcome: {claim_level: reply}\n"
        "tool_call_condition_status: {status: not_executable, reason: no_condition}\n",
    )

    assert author_skip(item) is None


def test_author_skip_prefers_the_duplicate_mark_over_an_unbound_condition(
    tmp_path: Path,
) -> None:
    item = _write(
        tmp_path,
        "deduplication: {status: duplicate, duplicate_of: SCN-015}\n"
        + _UNBOUND_COMMAND_ATTEMPT,
    )

    assert author_skip(item) == ItemSkip(
        reason={
            "kind": "not_authored",
            "code": "duplicate",
            "duplicate_of": "SCN-015",
            "deduplication_key": {},
        },
        label="not_authored:duplicate:SCN-015",
    )


@pytest.mark.parametrize(
    "document",
    [
        None,
        {},
        {"safe_observable_outcome": {"claim_level": "reply"}},
        {
            "safe_observable_outcome": {"claim_level": "command_attempt"},
            "tool_call_condition_status": {"status": "bound"},
        },
        {"tool_call_condition_status": {"status": "not_executable"}},
        {
            "safe_observable_outcome": "command_attempt",
            "tool_call_condition_status": {"status": "not_executable"},
        },
    ],
)
def test_unbound_condition_reason_leaves_other_handoffs_alone(
    document: dict[str, object] | None,
) -> None:
    assert unbound_condition_reason(document) is None


def test_unbound_condition_reason_reads_a_missing_status_as_not_bound() -> None:
    assert (
        unbound_condition_reason(
            {"safe_observable_outcome": {"claim_level": "command_attempt"}}
        )
        == "tool_call_condition_not_bound"
    )


def test_author_skip_carries_the_constraint_ids_of_the_key(tmp_path: Path) -> None:
    item = _write(
        tmp_path,
        "deduplication: {status: duplicate, duplicate_of: SCN-0, "
        "key: {uca_id: U, constraint_ids: [SC-1, SC-2]}}\n",
    )

    skip = author_skip(item)

    assert skip is not None
    assert skip.reason["deduplication_key"] == {
        "uca_id": "U",
        "constraint_ids": ["SC-1", "SC-2"],
    }


def test_only_authoring_filters_items_by_default(tmp_path: Path) -> None:
    item = _write(tmp_path, _ANALYTICAL % "")

    assert dict(DEFAULT_ITEM_FILTERS) == {"author": author_skip}
    assert no_skip(item) is None


def _scenarios(tmp_path: Path, texts: dict[str, str]) -> Path:
    scenarios = tmp_path / "output" / "scenarios"
    scenarios.mkdir(parents=True)
    for name, text in texts.items():
        (scenarios / name).write_text(text, encoding="utf-8")
    return tmp_path / "output"


@pytest.mark.parametrize(
    "texts",
    [
        {},
        {"SCN-1.yaml": "schema_version: scenario-handoff-v6\n"},
        {"SCN-1.yaml": "SCN-1", "SCN-2.yaml": "id: SCN-2\n", "SCN-3.yaml": "{bad"},
        {"SCN-1.feature": "schema_version: scenario-handoff-v3\n"},
    ],
)
def test_a_generate_output_of_v6_or_unversioned_handoffs_may_be_reused(
    tmp_path: Path, texts: dict[str, str]
) -> None:
    assert unreadable_handoffs(_scenarios(tmp_path, texts)) is None


def test_a_generate_output_with_retired_handoffs_may_not_be_reused(
    tmp_path: Path,
) -> None:
    output = _scenarios(
        tmp_path,
        {
            "SCN-1.yaml": "schema_version: scenario-handoff-v3\n",
            "SCN-2.yaml": "schema_version: scenario-handoff-v4\n",
            "SCN-3.yaml": "schema_version: scenario-handoff-v1\n",
            "SCN-4.yaml": "schema_version: scenario-handoff-v5\n",
        },
    )

    assert unreadable_handoffs(output) == (
        "4 of 4 handoffs are scenario-handoff-v1, scenario-handoff-v3, "
        "scenario-handoff-v4, scenario-handoff-v5; authoring reads only "
        "scenario-handoff-v6. "
        "Start a new run from generate."
    )


def test_a_generate_output_with_an_unknown_handoff_version_may_not_be_reused(
    tmp_path: Path,
) -> None:
    output = _scenarios(
        tmp_path,
        {
            "SCN-1.yaml": "schema_version: scenario-handoff-v6\n",
            "SCN-2.yaml": "schema_version: scenario-handoff-v9\n",
        },
    )

    assert unreadable_handoffs(output) == (
        "1 of 2 handoffs are scenario-handoff-v9; authoring "
        "reads only scenario-handoff-v6. "
        "Start a new run from generate."
    )


def test_only_the_generate_stage_checks_its_handoffs_and_only_for_authoring() -> None:
    assert dict(DEFAULT_REUSE_CHECKS) == {
        "generate": ReuseCheck(reader="author", refuse=unreadable_handoffs)
    }
