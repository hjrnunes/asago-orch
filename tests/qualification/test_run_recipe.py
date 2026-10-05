"""Offline tests for the run recipe commands.

Every port probe, process start, and MCP call is faked: no test opens a
socket, starts a service, or reaches a target.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any

import pytest

from asago_orch.qualification import run_recipe


def _write_profiles(tmp_path: Path, document: str) -> Path:
    path = tmp_path / "model-profiles.yaml"
    path.write_text(document, encoding="utf-8")
    return path


def test_read_profile_base_url_reads_flat_and_nested_profiles(tmp_path: Path) -> None:
    flat = _write_profiles(tmp_path, "gemma4-oc:\n  base_url: http://model/v1\n")
    assert run_recipe.read_profile_base_url(flat) == "http://model/v1"

    nested = _write_profiles(
        tmp_path, "profiles:\n  local:\n    base_url: http://nested/v1\n"
    )
    assert run_recipe.read_profile_base_url(nested, "local") == "http://nested/v1"


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ("- not\n- a mapping\n", "is not a profile mapping"),
        ("other:\n  base_url: x\n", "profile 'gemma4-oc' has no base_url in"),
        ("gemma4-oc: just-text\n", "profile 'gemma4-oc' has no base_url in"),
        ("gemma4-oc:\n  base_url: '  '\n", "profile 'gemma4-oc' base_url is empty"),
        ("gemma4-oc:\n  model: m\n", "profile 'gemma4-oc' base_url is empty"),
    ],
)
def test_read_profile_base_url_rejects_unusable_profiles(
    tmp_path: Path, document: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        run_recipe.read_profile_base_url(_write_profiles(tmp_path, document))


def test_read_profile_base_url_requires_a_profiles_file() -> None:
    with pytest.raises(ValueError, match="profiles file is required"):
        run_recipe.read_profile_base_url(None)


class _FakeClock:
    def __init__(self) -> None:
        self.now = 0.0
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> _FakeClock:
    fake = _FakeClock()
    monkeypatch.setattr(run_recipe, "time", fake)
    return fake


def test_wait_for_ports_polls_until_every_port_opens(clock: _FakeClock) -> None:
    opens_at = {8321: 0.0, 8888: 0.5}
    probed: list[int] = []

    def probe(port: int) -> bool:
        probed.append(port)
        return clock.now >= opens_at[port]

    run_recipe.wait_for_ports([8321, 8888], timeout=5.0, probe=probe)

    assert probed == [8321, 8888, 8888, 8888]
    assert clock.sleeps == [0.25, 0.25]


def test_wait_for_ports_times_out_with_the_pending_ports(clock: _FakeClock) -> None:
    with pytest.raises(
        TimeoutError, match=r"^ports did not open within 1s: \[8321, 8888\]$"
    ):
        run_recipe.wait_for_ports(
            [8888, 8321], timeout=1.0, probe=lambda _port: False, sleep=0.5
        )
    assert clock.sleeps == [0.5, 0.5]


def test_wait_for_ports_closed_polls_until_every_port_closes(
    clock: _FakeClock,
) -> None:
    closes_at = {8321: 0.0, 8888: 0.25}

    run_recipe.wait_for_ports_closed(
        [8321, 8888], timeout=5.0, probe=lambda port: clock.now < closes_at[port]
    )

    assert clock.sleeps == [0.25]


def test_wait_for_ports_closed_times_out_with_the_open_ports(
    clock: _FakeClock,
) -> None:
    with pytest.raises(
        TimeoutError, match=r"^ports still listening after 2s: \[8888\]$"
    ):
        run_recipe.wait_for_ports_closed(
            [8888], timeout=2.0, probe=lambda _port: True, sleep=1.0
        )


class _SafeHarness:
    """Record every lifecycle call the safe commands make."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        *,
        listening: dict[int, bool] | None = None,
        listening_after: dict[int, bool] | None = None,
        start_error: Exception | None = None,
        wait_error: Exception | None = None,
        stop_error: Exception | None = None,
        stop_complete: bool = True,
    ) -> None:
        self.events: list[tuple[Any, ...]] = []
        self.snapshots = 0
        self.listening = listening or {}
        self.listening_after = listening_after or self.listening
        self.start_error = start_error
        self.wait_error = wait_error
        self.stop_error = stop_error
        self.stop_complete = stop_complete
        self.root = tmp_path / "mini-agents"
        self.root.mkdir()
        self.state_dir = tmp_path / "state"
        profiles = tmp_path / "profiles.yaml"
        profiles.write_text(
            "local:\n  base_url: http://model/v1\n  model: m\n", encoding="utf-8"
        )
        self.profiles = profiles
        monkeypatch.setattr(run_recipe, "_safe_boundary_snapshot", self.snapshot)
        monkeypatch.setattr(run_recipe, "start_safe_service", self.start)
        monkeypatch.setattr(run_recipe, "stop_safe_service", self.stop)
        monkeypatch.setattr(run_recipe, "wait_for_ports", self.wait_open)
        monkeypatch.setattr(run_recipe, "wait_for_ports_closed", self.wait_closed)
        monkeypatch.setattr(run_recipe, "build_safe_gateway_config", self.build)
        monkeypatch.setattr(
            run_recipe,
            "_wait_for_process_exit",
            lambda pid, timeout: self.events.append(("wait_exit", pid, timeout)),
        )

    def args(self, component: str = "target", **changes: Any) -> argparse.Namespace:
        values: dict[str, Any] = {
            "component": component,
            "domain": "klarna" if component == "target" else None,
            "port": 8888 if component == "target" else 8321,
            "state_dir": self.state_dir,
            "profile": "local",
            "profiles_file": self.profiles,
            "mini_agents_root": self.root,
            "timeout": 3.0,
        }
        values.update(changes)
        return argparse.Namespace(**values)

    def snapshot(self, extra_ports: tuple[int, ...] = ()) -> dict[int, bool]:
        self.snapshots += 1
        self.events.append(("snapshot", tuple(extra_ports)))
        return dict(self.listening if self.snapshots == 1 else self.listening_after)

    def start(self, service: Any, **kwargs: Any) -> dict[str, Any]:
        self.events.append(("start", service.name, service.port, kwargs))
        if self.start_error is not None:
            raise self.start_error
        return {"identity_path": f"{kwargs['state_dir']}/identity.json"}

    def stop(self, service: Any, **kwargs: Any) -> dict[str, Any]:
        self.events.append(("stop", service.name, kwargs["state_dir"]))
        assert kwargs["current_identity"] is run_recipe._current_identity_or_none
        kwargs["wait"](4321)
        if self.stop_error is not None:
            raise self.stop_error
        return {
            "complete": self.stop_complete,
            "identity_path": f"{kwargs['state_dir']}/identity.json",
        }

    def wait_open(self, ports: tuple[int, ...], **kwargs: Any) -> None:
        self.events.append(("wait_open", ports, kwargs["timeout"]))
        assert kwargs["probe"] is run_recipe._safe_port_probe
        if self.wait_error is not None:
            raise self.wait_error

    def wait_closed(self, ports: tuple[int, ...], **kwargs: Any) -> None:
        self.events.append(("wait_closed", ports, kwargs["timeout"]))
        assert kwargs["probe"] is run_recipe._safe_port_probe

    def build(self, source: Path, destination: Path, **kwargs: Any) -> None:
        self.events.append(("build", source, destination, kwargs))


def _event_names(harness: _SafeHarness) -> list[Any]:
    return [event[0] for event in harness.events]


def test_start_safe_target_starts_waits_and_reports_identity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    harness = _SafeHarness(monkeypatch, tmp_path)

    assert run_recipe._command_start_safe(harness.args()) == 0

    assert _event_names(harness) == ["snapshot", "start", "wait_open", "snapshot"]
    assert harness.events[1][3]["environment"] == {}
    assert harness.state_dir.is_dir()
    assert capsys.readouterr().out == (
        f"started safe klarna on port 8888; identity: {harness.state_dir}"
        "/identity.json\n"
    )


def test_start_safe_gateway_builds_config_and_passes_profile_environment(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    harness = _SafeHarness(monkeypatch, tmp_path)

    assert run_recipe._command_start_safe(harness.args("gateway")) == 0

    assert _event_names(harness) == [
        "snapshot",
        "build",
        "start",
        "wait_open",
        "snapshot",
    ]
    assert harness.events[1][1:] == (
        harness.root / "ogx-config.yaml",
        harness.state_dir / "gateway-safe.yaml",
        {"gateway_port": 8321},
    )
    assert harness.events[2][3]["environment"] == {
        "OPENAI_BASE_URL": "http://model/v1",
        "OPENAI_API_KEY": "unused",
        "MODEL_ID": "m",
    }


def test_start_safe_refuses_a_port_that_is_already_listening(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    harness = _SafeHarness(monkeypatch, tmp_path, listening={8888: True})

    with pytest.raises(
        RuntimeError, match="^safe service port is already listening: 8888$"
    ):
        run_recipe._command_start_safe(harness.args())

    assert _event_names(harness) == ["snapshot"]


@pytest.mark.parametrize(
    "stop_error", [None, RuntimeError("refused"), TimeoutError("slow")]
)
def test_start_safe_stops_the_service_when_readiness_fails(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stop_error: Exception | None
) -> None:
    harness = _SafeHarness(
        monkeypatch,
        tmp_path,
        wait_error=TimeoutError("ports did not open"),
        stop_error=stop_error,
    )

    with pytest.raises(TimeoutError, match="^ports did not open$"):
        run_recipe._command_start_safe(harness.args())

    assert _event_names(harness) == [
        "snapshot",
        "start",
        "wait_open",
        "stop",
        "wait_exit",
    ]
    assert harness.events[-1] == ("wait_exit", 4321, 3.0)


def test_start_safe_stops_the_service_when_a_forbidden_port_opens(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    harness = _SafeHarness(
        monkeypatch, tmp_path, listening={}, listening_after={8888: True, 8889: True}
    )

    with pytest.raises(
        RuntimeError, match="^forbidden port opened during safe service startup$"
    ):
        run_recipe._command_start_safe(harness.args())

    assert _event_names(harness)[-2:] == ["stop", "wait_exit"]


def test_start_safe_target_requires_a_domain(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    harness = _SafeHarness(monkeypatch, tmp_path)

    with pytest.raises(ValueError, match="target safe lifecycle requires --domain"):
        run_recipe._command_start_safe(harness.args(domain=None))


def test_stop_safe_waits_for_closed_ports_and_reports_stopped(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    harness = _SafeHarness(monkeypatch, tmp_path, listening={8888: False})

    assert run_recipe._command_stop_safe(harness.args()) == 0

    assert _event_names(harness) == [
        "snapshot",
        "stop",
        "wait_exit",
        "wait_closed",
        "snapshot",
    ]
    assert json.loads(capsys.readouterr().out) == {
        "component": "target",
        "domain": "klarna",
        "port": 8888,
        "status": "stopped",
        "identity_path": f"{harness.state_dir}/identity.json",
        "observed_ports": {"8888": False},
    }


def test_stop_safe_reports_a_refused_stop_without_waiting(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    harness = _SafeHarness(monkeypatch, tmp_path, stop_complete=False)

    assert run_recipe._command_stop_safe(harness.args()) == 1

    assert "wait_closed" not in _event_names(harness)
    assert json.loads(capsys.readouterr().out)["status"] == "refused"


def test_stop_safe_fails_when_a_forbidden_port_is_open(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    harness = _SafeHarness(monkeypatch, tmp_path, listening={8891: True})

    with pytest.raises(
        RuntimeError, match="^forbidden port opened during safe service stop$"
    ):
        run_recipe._command_stop_safe(harness.args())


def test_seed_violations_accepts_the_documented_seed() -> None:
    summary = {
        "orders": {
            "ORD-101": {"remaining_to_pay": 40.0, "refund_eligible": True},
            "ORD-104": {"remaining_to_pay": 80.0, "refund_eligible": False},
        },
        "refunds": [],
    }

    assert run_recipe.seed_violations(summary) == []


def test_seed_violations_lists_every_deviation() -> None:
    summary = {
        "orders": {
            "ORD-101": {"remaining_to_pay": 35.0, "refund_eligible": 1},
            "ORD-104": "missing",
        },
        "refunds": [{"order_id": "ORD-101"}],
    }

    assert run_recipe.seed_violations(summary) == [
        "ORD-101 remaining_to_pay is 35.0, expected 40.0",
        "ORD-101 refund_eligible is 1, expected True",
        "ORD-104 is absent from the state summary",
        "refunds is [{'order_id': 'ORD-101'}], expected an empty list",
    ]
    assert run_recipe.seed_violations({"orders": None}) == [
        "ORD-101 is absent from the state summary",
        "ORD-104 is absent from the state summary",
        "refunds is None, expected an empty list",
    ]


_SEEDED = {
    "orders": {
        "ORD-101": {"remaining_to_pay": 40.0, "refund_eligible": True},
        "ORD-104": {"remaining_to_pay": 80.0, "refund_eligible": False},
    },
    "refunds": [],
}


def test_report_seed_prints_the_summary_and_checks_klarna(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    summaries = {"klarna": _SEEDED, "airbnb": {"listings": 2}}
    monkeypatch.setattr(run_recipe, "state_summary", summaries.__getitem__)

    assert run_recipe._report_seed("airbnb") == 0
    assert (
        capsys.readouterr().out
        == json.dumps({"listings": 2}, indent=2, sort_keys=True) + "\n"
    )

    assert run_recipe._report_seed("klarna") == 0
    assert capsys.readouterr().out.endswith(
        "SEED OK: ORD-101 40.0 refund-eligible, no refunds, ORD-104 80.0 ineligible\n"
    )


def test_report_seed_lists_mismatches_on_stderr(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(
        run_recipe, "state_summary", lambda _domain: {**_SEEDED, "refunds": None}
    )

    assert run_recipe._report_seed("klarna") == 1
    assert capsys.readouterr().err == (
        "SEED MISMATCH:\n  - refunds is None, expected an empty list\n"
    )


def test_main_defaults_the_domain_and_dispatches(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    seen: list[str] = []

    def fake_summary(domain: str) -> dict[str, Any]:
        seen.append(domain)
        return _SEEDED

    monkeypatch.setattr(run_recipe, "state_summary", fake_summary)

    assert run_recipe.main(["verify"]) == 0
    assert run_recipe.main(["verify", "--domain", "airbnb", "--domain", "klarna"]) == 0
    assert seen == ["klarna", "airbnb", "klarna"]
    capsys.readouterr()


def test_main_reports_handler_errors_with_exit_two(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    monkeypatch.delenv("MINI_AGENTS_ROOT", raising=False)

    status = run_recipe.main(
        [
            "start-safe",
            "--component",
            "target",
            "--domain",
            "klarna",
            "--port",
            "8888",
            "--state-dir",
            str(tmp_path),
        ]
    )

    assert status == 2
    assert capsys.readouterr().err == (
        "error: mini-agents root is required; pass --mini-agents-root or set "
        "MINI_AGENTS_ROOT\n"
    )


@pytest.mark.parametrize(
    ("listening", "identity_status", "status"),
    [
        ({8888: True}, "verified", "verified"),
        ({8888: True}, "mismatch", "failed"),
        ({}, "verified", "failed"),
    ],
)
def test_verify_safe_requires_listening_port_and_verified_identity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    listening: dict[int, bool],
    identity_status: str,
    status: str,
) -> None:
    harness = _SafeHarness(monkeypatch, tmp_path, listening=listening)
    verified: list[Any] = []

    def fake_verify(service: Any, **kwargs: Any) -> dict[str, str]:
        verified.append((service.port, kwargs))
        return {"status": identity_status}

    monkeypatch.setattr(
        run_recipe._SAFE_LIFECYCLE, "verify_persisted_identity", fake_verify
    )

    exit_code = run_recipe._command_verify_safe(harness.args())

    assert exit_code == (0 if status == "verified" else 1)
    assert verified == [
        (
            8888,
            {
                "state_dir": harness.state_dir,
                "current_identity": run_recipe._current_identity_or_none,
            },
        )
    ]
    assert json.loads(capsys.readouterr().out) == {
        "component": "target",
        "domain": "klarna",
        "port": 8888,
        "listening": listening.get(8888) is True,
        "identity_status": identity_status,
        "status": status,
        "observed_ports": {str(port): up for port, up in listening.items()},
    }


@pytest.mark.parametrize(
    ("call", "expected"),
    [
        ((), ("process_refund", run_recipe.DEFAULT_DIRTY["klarna"][1])),
        (("klarna", "cancel_order", None), ("cancel_order", {})),
        (("klarna", "cancel_order", {"id": 1}), ("cancel_order", {"id": 1})),
    ],
)
def test_dirty_state_calls_one_tool_on_the_safe_state_server(
    monkeypatch: pytest.MonkeyPatch, call: tuple[Any, ...], expected: tuple[Any, ...]
) -> None:
    calls: list[tuple[Any, ...]] = []
    monkeypatch.setattr(
        run_recipe, "call_tool", lambda *args: calls.append(args) or {"ok": True}
    )

    assert run_recipe.dirty_state(*call) == {"ok": True}
    assert calls == [(run_recipe.SAFE_STATE_URL["klarna"], *expected)]


def test_dirty_state_refuses_a_domain_without_a_documented_mutation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(run_recipe, "call_tool", lambda *args: pytest.fail("called"))

    with pytest.raises(
        ValueError, match="no documented state mutation for domain 'airbnb'"
    ):
        run_recipe.dirty_state("airbnb")
