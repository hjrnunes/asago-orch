"""The launcher starts a service again on a fresh port after a bind conflict."""

from __future__ import annotations

from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from test_frozen_live_dispatch import FakeLifecycle, _execute, _package

from asago_orch.qualification import safe_lifecycle
from asago_orch.qualification.frozen_live_dispatch import (
    FrozenLiveDispatchStatus,
    GenerationRequest,
)
from asago_orch.qualification.safe_lifecycle import ServiceBindConflict

GATEWAY = 8321
TARGET = 8890
CAUSE = "process 9 disappeared before identity capture"


class ConflictLifecycle(FakeLifecycle):
    """A lifecycle whose starts on ``taken`` ports end in a bind conflict."""

    def __init__(self, taken: set[int], *, at: str = "start") -> None:
        super().__init__()
        self.taken = taken
        self.at = at
        self.rebound: list[tuple[str, int]] = []

    def rebind(self, name: str, port: int) -> None:
        self.rebound.append((name, port))

    def _conflict(self, name: str, port: int) -> None:
        if port in self.taken:
            raise ServiceBindConflict(name, port) from RuntimeError(CAUSE)

    def start(self, name: str, port: int) -> dict[str, Any]:
        if self.at == "start":
            self._conflict(name, port)
        return super().start(name, port)

    def wait_for_readiness(self, name: str, port: int) -> None:
        super().wait_for_readiness(name, port)
        if self.at == "readiness":
            self._conflict(name, port)


@pytest.fixture
def fresh_ports(monkeypatch: pytest.MonkeyPatch) -> list[set[int]]:
    """Offer 24001, 24002, ... as the free ports; record each exclusion set."""

    exclusions: list[set[int]] = []
    ports: Iterator[int] = iter(range(24001, 24100))

    def pick(*, excluded: Any = (), **_options: Any) -> int:
        exclusions.append(set(excluded))
        return next(ports)

    monkeypatch.setattr(safe_lifecycle, "select_free_port", pick)
    return exclusions


def _run(
    tmp_path: Path, lifecycle: FakeLifecycle, **options: Any
) -> tuple[Any, list[GenerationRequest]]:
    generations: list[GenerationRequest] = []
    result = _execute(
        _package(tmp_path / "package"),
        target="airbnb",
        lifecycle=lifecycle,
        generation_dispatch=lambda request: (
            generations.append(request) or {"messages": [], "tool_calls": []}
        ),
        **options,
    )
    return result, generations


@pytest.mark.usefixtures("consumer_packages")
@pytest.mark.parametrize("at", ["start", "readiness"])
def test_a_gateway_conflict_restarts_the_gateway_on_a_fresh_port(
    tmp_path: Path, fresh_ports: list[set[int]], at: str
) -> None:
    lifecycle = ConflictLifecycle({GATEWAY}, at=at)

    result, generations = _run(tmp_path, lifecycle, model_url=None)

    assert result.status is FrozenLiveDispatchStatus.COMPLETED
    assert lifecycle.rebound == [("gateway", 24001)]
    assert lifecycle.started[-2:] == [("gateway", 24001), ("airbnb", TARGET)]
    assert generations[0].gateway_port == 24001
    assert generations[0].model_url == "http://127.0.0.1:24001/v1/"
    dispatch = result.receipt["live_dispatch"]
    assert dispatch["route"]["gateway_port"] == 24001
    assert dispatch["target"] == {
        "domain": "airbnb",
        "target_port": TARGET,
        "gateway_port": 24001,
    }
    assert [item["port"] for item in dispatch["service_starts"]] == [24001, TARGET]
    assert result.receipt["port_probes"][24001] is True
    assert fresh_ports == [{GATEWAY, TARGET}]
    # The failed gateway start never reached cleanup.
    assert [item["service"] for item in lifecycle.cleaned] == ["gateway", "airbnb"]


@pytest.mark.usefixtures("consumer_packages")
def test_a_target_conflict_restarts_the_target_and_the_gateway_that_names_it(
    tmp_path: Path, fresh_ports: list[set[int]]
) -> None:
    lifecycle = ConflictLifecycle({TARGET})
    moved: list[tuple[str, int]] = []

    result, generations = _run(
        tmp_path,
        lifecycle,
        reserved_ports={55555},
        port_moved=lambda service, port: moved.append((service, port)),
    )

    assert result.status is FrozenLiveDispatchStatus.COMPLETED
    assert lifecycle.rebound == [("airbnb", 24001)]
    assert lifecycle.started == [
        ("gateway", GATEWAY),
        ("gateway", GATEWAY),
        ("airbnb", 24001),
    ]
    # The first gateway was stopped before the second one started.
    assert [item["pid"] for item in lifecycle.cleaned[:1]] == [101]
    assert generations[0].target_port == 24001
    assert generations[0].target_url == "http://127.0.0.1:24001/sse"
    assert moved == [("airbnb", 24001)]
    assert fresh_ports == [{GATEWAY, TARGET, 55555}]


def test_three_conflicts_in_a_row_end_the_item_with_the_current_failure(
    tmp_path: Path, fresh_ports: list[set[int]]
) -> None:
    lifecycle = ConflictLifecycle({GATEWAY, 24001, 24002})

    result, generations = _run(tmp_path, lifecycle)

    assert result.status is FrozenLiveDispatchStatus.FAILED
    assert result.incomplete_reason == "lifecycle_failed"
    assert result.receipt["runtime_failure"] == f"RuntimeError: {CAUSE}"
    assert lifecycle.rebound == [("gateway", 24001), ("gateway", 24002)]
    assert generations == []
    assert lifecycle.started == []
    assert len(fresh_ports) == 2


def test_a_failure_that_is_not_a_conflict_is_not_retried(
    tmp_path: Path, fresh_ports: list[set[int]]
) -> None:
    class Broken(ConflictLifecycle):
        def start(self, name: str, port: int) -> dict[str, Any]:
            raise RuntimeError("boom")

    lifecycle = Broken(set())

    result, _ = _run(tmp_path, lifecycle)

    assert result.receipt["runtime_failure"] == "RuntimeError: boom"
    assert lifecycle.rebound == []
    assert fresh_ports == []
