"""Offline tests for the run recipe commands.

Every port probe, process start, and MCP call is faked: no test opens a
socket, starts a service, or reaches a target.
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import re
from pathlib import Path
from typing import Any

import pytest

from asago_orch.qualification import run_recipe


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


def test_wait_for_exit_returns_once_the_process_is_gone(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    waits: list[tuple[int, float]] = []

    def fake_wait(pid: int, *, timeout: float) -> bool:
        waits.append((pid, timeout))
        return True

    monkeypatch.setattr(
        run_recipe._SAFE_LIFECYCLE, "wait_for_stopped_process", fake_wait
    )

    run_recipe._wait_for_exit(4321, timeout=7.0)

    assert waits == [(4321, 7.0)]


def test_wait_for_exit_times_out_when_the_process_survives(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(
        run_recipe._SAFE_LIFECYCLE,
        "wait_for_stopped_process",
        lambda pid, *, timeout: False,
    )

    with pytest.raises(TimeoutError, match=r"^process 4321 did not exit within 3s$"):
        run_recipe._wait_for_exit(4321, timeout=3.0)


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
        self.gateway_port = 8321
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
            "_wait_for_exit",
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
            "safe_gateway_port": 8321,
            "gateway_config_name": "ogx-config.yaml",
            "state_summary": False,
        }
        values.update(changes)
        self.gateway_port = values["safe_gateway_port"]
        return argparse.Namespace(**values)

    def snapshot(
        self, gateway_port: int, extra_ports: tuple[int, ...] = ()
    ) -> dict[int, bool]:
        self.snapshots += 1
        self.events.append(("snapshot", gateway_port, tuple(extra_ports)))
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
        _assert_safe_probe(kwargs["probe"], self.gateway_port)
        if self.wait_error is not None:
            raise self.wait_error

    def wait_closed(self, ports: tuple[int, ...], **kwargs: Any) -> None:
        self.events.append(("wait_closed", ports, kwargs["timeout"]))
        _assert_safe_probe(kwargs["probe"], self.gateway_port)

    def build(self, source: Path, destination: Path, **kwargs: Any) -> None:
        self.events.append(("build", source, destination, kwargs))


def _assert_safe_probe(probe: Any, gateway_port: int = 8321) -> None:
    assert probe.func is run_recipe._safe_port_probe
    assert probe.keywords == {"gateway_port": gateway_port}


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


@pytest.mark.parametrize("state_summary", [False, True])
def test_start_safe_target_lists_the_state_summary_only_when_asked(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, state_summary: bool
) -> None:
    harness = _SafeHarness(monkeypatch, tmp_path)
    started: list[tuple[str, ...]] = []
    monkeypatch.setattr(
        run_recipe,
        "start_safe_service",
        lambda service, **kwargs: started.append(service.start) or {},
    )

    run_recipe._command_start_safe(harness.args(state_summary=state_summary))

    assert ("--state-summary" in started[0]) is state_summary


def test_every_safe_lifecycle_command_accepts_the_state_summary_flag() -> None:
    parser = run_recipe.build_parser()
    common = (
        "--component target --domain klarna --port 8888 --state-dir s "
        "--safe-gateway-port 8321 --gateway-config-name ogx-config.yaml"
    ).split()

    for command in ("start-safe", "verify-safe", "stop-safe"):
        assert parser.parse_args([command, *common]).state_summary is False
        listed = parser.parse_args([command, *common, "--state-summary"])
        assert listed.state_summary is True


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


def test_start_safe_gateway_requires_a_profile(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    harness = _SafeHarness(monkeypatch, tmp_path)

    with pytest.raises(ValueError, match="profile is required for the gateway"):
        run_recipe._command_start_safe(harness.args("gateway", profile=None))


def test_start_safe_moves_the_boundary_with_the_configured_gateway_port(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    harness = _SafeHarness(monkeypatch, tmp_path)

    run_recipe._command_start_safe(
        harness.args("gateway", port=18321, safe_gateway_port=18321)
    )

    snapshots = [event for event in harness.events if event[0] == "snapshot"]
    assert snapshots == [("snapshot", 18321, (18321,))] * 2
    assert harness.events[1][3] == {"gateway_port": 18321}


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
            "--safe-gateway-port",
            "8321",
            "--gateway-config-name",
            "ogx-config.yaml",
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
    "command", ["start", "reset", "verify", "dirty", "status", "stop"]
)
def test_the_legacy_stack_commands_are_rejected(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        run_recipe.main([command])

    assert exit_info.value.code == 2
    assert f"invalid choice: '{command}'" in capsys.readouterr().err


def test_help_lists_only_the_safe_lifecycle_commands(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        run_recipe.main(["--help"])

    assert exit_info.value.code == 0
    commands = re.search(r"\{([^}]*)\}", capsys.readouterr().out)
    assert commands is not None
    assert commands.group(1).split(",") == ["start-safe", "verify-safe", "stop-safe"]


def test_the_legacy_stack_modules_and_names_are_gone() -> None:
    assert importlib.util.find_spec("asago_orch.qualification.stack_cleanup") is None
    for name in (
        "STACK_SERVERS",
        "STATE_TOOL",
        "KLARNA_SEED",
        "DEFAULT_DIRTY",
        "start_stack",
        "stop_stack",
        "run_stack_cleanup",
    ):
        assert not hasattr(run_recipe, name)
