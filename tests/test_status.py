"""Tests for the stage status, reuse, outcome, and exit-code policy."""

from __future__ import annotations

from types import SimpleNamespace

import pytest

from asago_orch.run.status import (
    attempt_status,
    is_reusable_stage,
    item_succeeded,
    loop_guard_signature,
    plan_exit_code,
    run_exit_code,
    run_outcome,
)


@pytest.mark.parametrize(
    ("item", "expected"),
    [
        ({"exit_code": 0}, True),
        ({"exit_code": 1}, False),
        ({}, False),
        ({"exit_code": 1, "executed": True}, True),
        ({"exit_code": 0, "executed": False}, False),
        ({"exit_code": 0, "executed": 1}, False),
    ],
)
def test_item_succeeded(item: dict, expected: bool) -> None:
    assert item_succeeded(item) is expected


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        ({"status": "succeeded"}, True),
        ({"status": "partial"}, True),
        ({"status": "reused"}, True),
        ({"status": "blocked"}, False),
        ({"status": "not_attempted"}, False),
        (
            {
                "status": "failed",
                "failure": {"kind": "item_failures"},
                "items": [{"id": "A", "exit_code": 1}, {"id": "B", "exit_code": 0}],
            },
            True,
        ),
        (
            {
                "status": "failed",
                "failure": {"kind": "item_failures"},
                "items": [{"id": "A", "exit_code": 1}],
            },
            False,
        ),
        (
            {
                "status": "failed",
                "failure": {"kind": "exit_code"},
                "items": [{"id": "A", "exit_code": 0}],
            },
            False,
        ),
        (
            {
                "status": "failed",
                "failure": {"kind": "item_failures"},
                "items": [{"id": "A", "exit_code": 1, "executed": True}],
            },
            True,
        ),
        ({"status": "failed", "failure": "item_failures"}, False),
        (
            {
                "status": "failed",
                "failure": {"kind": "item_failures"},
                "items": ["A", {"exit_code": 0}],
            },
            True,
        ),
        (
            {
                "status": "failed",
                "failure": {"kind": "item_failures"},
                "items": {"A": {"exit_code": 0}},
            },
            False,
        ),
    ],
)
def test_reuse_eligibility_rule(document: dict, expected: bool) -> None:
    assert is_reusable_stage(document) is expected


@pytest.mark.parametrize(
    ("attempt", "expected"),
    [
        ({}, "succeeded"),
        ({"exit_code": 0}, "succeeded"),
        ({"exit_code": 2}, "failed"),
        ({"failure": {"kind": "exception"}}, "failed"),
        ({"failure": {"kind": "gold_leak"}}, "blocked"),
        ({"failure": {"kind": "missing_runner"}, "exit_code": 0}, "blocked"),
        ({"failure": {"kind": "item_failures"}, "items": [{"exit_code": 1}]}, "failed"),
        (
            {
                "failure": {"kind": "item_failures"},
                "items": [{"exit_code": 1}, {"exit_code": 0}],
            },
            "partial",
        ),
        ({"failure": {"kind": "gold_leak"}, "interrupted": True}, "interrupted"),
    ],
)
def test_attempt_status(attempt: dict, expected: str) -> None:
    arguments = {"failure": None, "exit_code": None, "items": [], "interrupted": False}
    arguments.update(attempt)
    assert attempt_status(**arguments) == expected


@pytest.mark.parametrize(
    ("status", "failure", "exit_code", "signature", "expected"),
    [
        (
            "failed",
            {"kind": "exit_code"},
            3,
            None,
            {"kind": "exit_code", "exit_code": 3},
        ),
        (
            "failed",
            {"kind": "timeout"},
            None,
            None,
            {"kind": "timeout", "exit_code": None},
        ),
        ("failed", {"kind": "x"}, 1, {"kind": "given"}, {"kind": "given"}),
        ("failed", None, 1, None, None),
        ("partial", {"kind": "item_failures"}, None, None, None),
        (
            "interrupted",
            {"kind": "interrupted"},
            None,
            {"signal": "s"},
            {"signal": "s"},
        ),
    ],
)
def test_loop_guard_signature(status, failure, exit_code, signature, expected) -> None:
    assert loop_guard_signature(status, failure, exit_code, signature) == expected


@pytest.mark.parametrize(
    ("flags", "expected"),
    [
        ({}, "succeeded"),
        ({"dry_run": True}, "partial"),
        ({"partial": True}, "partial"),
        ({"blocked": True}, "partial"),
        ({"failed": True, "blocked": True, "dry_run": True}, "failed"),
    ],
)
def test_run_outcome(flags: dict, expected: str) -> None:
    arguments = {"failed": False, "blocked": False, "partial": False, "dry_run": False}
    arguments.update(flags)
    assert run_outcome(**arguments) == expected


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"succeeded": ("a",)}, 0),
        ({"succeeded": ("a",), "partial": ("b",)}, 3),
        ({"partial": ("b",), "failed": ("c",)}, 1),
        ({"partial": ("b",), "blocked": ("c",)}, 1),
        ({"blocked": ("c",)}, 1),
    ],
)
def test_run_exit_code_distinguishes_partial(fields: dict, expected: int) -> None:
    result = SimpleNamespace(**{"failed": (), "blocked": (), "partial": (), **fields})
    assert run_exit_code(result) == expected


def _planned(status: str, kind: str | None = None) -> SimpleNamespace:
    return SimpleNamespace(
        status=status, failure={"kind": kind} if kind is not None else None
    )


@pytest.mark.parametrize(
    ("planned", "expected"),
    [
        ([], 0),
        ([_planned("not_attempted")], 0),
        ([_planned("blocked", "dependency")], 1),
        ([_planned("blocked")], 0),
        ([_planned("not_attempted"), _planned("blocked", "config")], 1),
        ([_planned("blocked", "gold_leak")], 1),
        ([_planned("blocked", "gold_guard")], 1),
        ([_planned("blocked", "missing_runner")], 0),
    ],
)
def test_plan_exit_code(planned: list, expected: int) -> None:
    assert plan_exit_code(planned) == expected
