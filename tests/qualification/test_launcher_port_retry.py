"""A launcher run whose target port is taken restarts the target on a fresh one."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from test_boundary_launcher import (
    _jsonl,
    _launch,
    _NetworkAdapter,
    _ServingLifecycle,
    judge_upstream,  # noqa: F401
)

from asago_orch.qualification import frozen_live_dispatch
from asago_orch.qualification import run_fresh_package_live as fresh
from asago_orch.qualification.safe_lifecycle import ServiceBindConflict, free_port_range

# The consumer prepares each package, as it does for a run.
pytestmark = pytest.mark.usefixtures("consumer_packages")


class _TakenTargetPort(_ServingLifecycle):
    """The first target start finds its port taken; the next one serves."""

    def __init__(self, **kwargs: Any) -> None:
        super().__init__(**kwargs)
        self.rebound: list[tuple[str, int]] = []
        self.started: list[tuple[str, int]] = []

    def rebind(self, name: str, port: int) -> None:
        self.rebound.append((name, port))

    def start(self, name: str, port: int) -> dict[str, Any]:
        self.started.append((name, port))
        if name != "gateway" and not self.rebound:
            raise ServiceBindConflict(name, port) from RuntimeError("port taken")
        return super().start(name, port)


def test_a_taken_target_port_moves_the_proxy_the_capture_and_the_records(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    judge_upstream: str,  # noqa: F811
) -> None:
    adapter = _NetworkAdapter()
    args, run_dir = _launch(tmp_path, monkeypatch, judge_upstream, adapter)
    lifecycles: list[_TakenTargetPort] = []

    def build(**kwargs: Any) -> _TakenTargetPort:
        lifecycles.append(_TakenTargetPort(**kwargs))
        return lifecycles[0]

    monkeypatch.setattr(frozen_live_dispatch, "SafeOnlyLifecycle", build)

    assert fresh._run(args) == 0

    (lifecycle,) = lifecycles
    ((service, moved),) = lifecycle.rebound
    # The run's own range: ASAGO_ORCH_FREE_PORT_RANGE may set another one.
    low, high = free_port_range()
    assert service == "occiai"
    assert low <= moved <= high
    # The adapter's tool call reached the target that serves on the new port.
    calls = _jsonl(run_dir / "mcp_capture" / "calls.jsonl")
    assert [(call["name"], call["status"]) for call in calls] == [
        ("process_refund", "ok")
    ]
    receipt = json.loads((run_dir / "receipt.json").read_text())
    assert receipt["live_dispatch"]["target"]["target_port"] == moved
    assert receipt["launcher_controls"]["ports"]["target"] == moved
    controls = json.loads((run_dir / "launcher-controls.json").read_text())
    assert controls["ports"] == receipt["launcher_controls"]["ports"]
    assert controls["port_selection"]["target"] == "free"
