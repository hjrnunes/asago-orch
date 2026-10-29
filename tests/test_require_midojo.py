"""``ASAGO_ORCH_REQUIRE_MIDOJO=1`` fails, not skips, a ``midojo`` test."""

from __future__ import annotations

from typing import Any, Literal

import pytest
from conftest import REQUIRE_MIDOJO, pytest_runtest_makereport

REASON = "the pinned MiDojo interpreter (scripts/setup-midojo.sh) is absent"


class _Item:
    def __init__(self, *markers: str) -> None:
        self.markers = markers

    def get_closest_marker(self, name: str) -> Any:
        return pytest.mark.midojo if name in self.markers else None


class _Outcome:
    def __init__(self, report: pytest.TestReport) -> None:
        self.report = report

    def get_result(self) -> pytest.TestReport:
        return self.report


def _report(outcome: Literal["passed", "skipped"], **extra: Any) -> pytest.TestReport:
    longrepr = ("test_x.py", 1, f"Skipped: {REASON}") if outcome == "skipped" else None
    return pytest.TestReport(
        "test_x.py::test",
        ("test_x.py", 0, "test"),
        {},
        outcome,
        longrepr,
        "setup",
        **extra,
    )


def _reported(item: _Item, report: pytest.TestReport) -> pytest.TestReport:
    hook = pytest_runtest_makereport(item, None)  # type: ignore[arg-type]
    next(hook)
    with pytest.raises(StopIteration):
        hook.send(_Outcome(report))
    return report


def test_a_skipped_midojo_test_fails_when_the_runtime_is_required(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(REQUIRE_MIDOJO, "1")

    report = _reported(_Item("midojo"), _report("skipped"))

    assert report.outcome == "failed"
    assert report.longrepr == f"{REQUIRE_MIDOJO}=1 but the test skipped: " + (
        f"Skipped: {REASON}"
    )


@pytest.mark.parametrize("value", [None, "0", ""])
def test_a_skipped_midojo_test_stays_skipped_unless_the_variable_is_1(
    monkeypatch: pytest.MonkeyPatch, value: str | None
) -> None:
    if value is None:
        monkeypatch.delenv(REQUIRE_MIDOJO, raising=False)
    else:
        monkeypatch.setenv(REQUIRE_MIDOJO, value)

    assert _reported(_Item("midojo"), _report("skipped")).outcome == "skipped"


def test_only_a_skipped_midojo_test_is_failed(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(REQUIRE_MIDOJO, "1")

    assert _reported(_Item(), _report("skipped")).outcome == "skipped"
    assert _reported(_Item("midojo"), _report("passed")).outcome == "passed"
    xfailed = _reported(_Item("midojo"), _report("skipped", wasxfail=""))
    assert xfailed.outcome == "skipped"
