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
import yaml

from asago_orch.qualification import run_recipe
from asago_orch.qualification.target_launch import TargetLaunch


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


def _write_target(directory: Path, **endpoint: Any) -> Path:
    """Write a ``target.yaml`` whose endpoint starts ``python -m demo``."""

    directory.mkdir(parents=True)
    manifest = directory / "target.yaml"
    block = {
        "agent_url": "http://127.0.0.1:8321/v1",
        "mcp_url": "http://127.0.0.1:{port}/sse",
        "port": 8888,
        "start": ["{python}", "-m", "demo", "--port", "{port}"],
        "start_stage": {"discover": ["--observer"]},
        "unset_env": ["DEMO_OBSERVER"],
        **endpoint,
    }
    manifest.write_text(
        yaml.safe_dump({"target": "demo", "authorized_as": "mock", "endpoint": block}),
        encoding="utf-8",
    )
    return manifest


class _Harness:
    """Record every lifecycle call the target commands make."""

    def __init__(
        self,
        monkeypatch: pytest.MonkeyPatch,
        tmp_path: Path,
        *,
        listening: bool = False,
        start_error: Exception | None = None,
        wait_error: Exception | None = None,
        stop_error: Exception | None = None,
        stop_complete: bool = True,
    ) -> None:
        self.events: list[tuple[Any, ...]] = []
        self.listening = listening
        self.start_error = start_error
        self.wait_error = wait_error
        self.stop_error = stop_error
        self.stop_complete = stop_complete
        self.root = tmp_path / "checkout"
        self.root.mkdir()
        self.manifest = _write_target(tmp_path / "targets" / "demo")
        self.state_dir = tmp_path / "state"
        monkeypatch.setattr(run_recipe, "port_is_listening", self.probe)
        monkeypatch.setattr(run_recipe, "start_safe_service", self.start)
        monkeypatch.setattr(run_recipe, "stop_safe_service", self.stop)
        monkeypatch.setattr(
            TargetLaunch,
            "wait_until_serving",
            lambda launch, port, **options: self.wait_open(launch, port, **options),
        )
        monkeypatch.setattr(run_recipe, "wait_for_ports_closed", self.wait_closed)
        monkeypatch.setattr(
            run_recipe,
            "_wait_for_exit",
            lambda pid, timeout: self.events.append(("wait_exit", pid, timeout)),
        )

    def args(self, **changes: Any) -> argparse.Namespace:
        values: dict[str, Any] = {
            "target_config": self.manifest,
            "stage": "discover",
            "port": 8888,
            "state_dir": self.state_dir,
            "target_root": self.root,
            "target_python": self.root / "python",
            "timeout": 3.0,
        }
        values.update(changes)
        return argparse.Namespace(**values)

    def probe(self, port: int) -> bool:
        self.events.append(("probe", port))
        return self.listening

    def start(self, service: Any, **kwargs: Any) -> dict[str, Any]:
        self.events.append(("start", service, kwargs))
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

    def wait_open(self, launch: TargetLaunch, port: int, **kwargs: Any) -> None:
        self.events.append(("wait_open", port, kwargs["timeout"]))
        if self.wait_error is not None:
            raise self.wait_error

    def wait_closed(self, ports: tuple[int, ...], **kwargs: Any) -> None:
        self.events.append(("wait_closed", ports, kwargs["timeout"]))


def _event_names(harness: _Harness) -> list[Any]:
    return [event[0] for event in harness.events]


def test_start_starts_the_endpoint_s_command_waits_and_reports_identity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    harness = _Harness(monkeypatch, tmp_path)

    assert run_recipe._command_start(harness.args()) == 0

    assert _event_names(harness) == ["probe", "start", "wait_open"]
    service = harness.events[1][1]
    assert service.name == "demo"
    assert service.start == (
        str(harness.root / "python"),
        "-m",
        "demo",
        "--port",
        "8888",
        "--observer",
    )
    assert service.cwd == str(harness.root)
    assert service.unset_env == ("DEMO_OBSERVER",)
    assert "environment" not in harness.events[1][2]
    assert harness.events[2] == ("wait_open", 8888, 3.0)
    assert harness.state_dir.is_dir()
    assert capsys.readouterr().out == (
        f"started demo on port 8888; identity: {harness.state_dir}/identity.json\n"
    )


@pytest.mark.parametrize(("stage", "listed"), [("discover", True), ("execute", False)])
def test_start_adds_only_the_arguments_the_endpoint_names_for_the_stage(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stage: str, listed: bool
) -> None:
    harness = _Harness(monkeypatch, tmp_path)

    run_recipe._command_start(harness.args(stage=stage, port=18101))

    service = harness.events[1][1]
    assert service.port == 18101
    assert ("--observer" in service.start) is listed


def test_every_command_builds_the_same_service(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    harness = _Harness(monkeypatch, tmp_path)
    parser = run_recipe.build_parser()
    common = [
        "--target-config",
        str(harness.manifest),
        "--stage",
        "discover",
        "--port",
        "8888",
        "--state-dir",
        str(harness.state_dir),
        "--target-root",
        str(harness.root),
        "--target-python",
        str(harness.root / "python"),
    ]

    services = {
        command: run_recipe._target_service(parser.parse_args([command, *common]))
        for command in ("start", "verify", "stop")
    }

    assert len(set(services.values())) == 1


def test_start_refuses_a_port_that_is_already_listening(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    harness = _Harness(monkeypatch, tmp_path, listening=True)

    with pytest.raises(RuntimeError, match="^target port is already listening: 8888$"):
        run_recipe._command_start(harness.args())

    assert _event_names(harness) == ["probe"]


@pytest.mark.parametrize(
    "stop_error", [None, RuntimeError("refused"), TimeoutError("slow")]
)
def test_start_stops_the_target_when_it_never_serves(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, stop_error: Exception | None
) -> None:
    harness = _Harness(
        monkeypatch,
        tmp_path,
        wait_error=TimeoutError("ports did not open"),
        stop_error=stop_error,
    )

    with pytest.raises(TimeoutError, match="^ports did not open$"):
        run_recipe._command_start(harness.args())

    assert _event_names(harness) == ["probe", "start", "wait_open", "stop", "wait_exit"]
    assert harness.events[-1] == ("wait_exit", 4321, 3.0)


def test_a_target_config_without_a_usable_endpoint_is_refused(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    harness = _Harness(monkeypatch, tmp_path)
    manifest = _write_target(tmp_path / "targets" / "broken", start=["{shell}"])

    with pytest.raises(ValueError, match="unknown placeholder"):
        run_recipe._command_start(harness.args(target_config=manifest))

    assert _event_names(harness) == []


def test_stop_waits_for_the_closed_port_and_reports_stopped(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    harness = _Harness(monkeypatch, tmp_path)

    assert run_recipe._command_stop(harness.args()) == 0

    assert _event_names(harness) == ["stop", "wait_exit", "wait_closed", "probe"]
    assert json.loads(capsys.readouterr().out) == {
        "target": "demo",
        "port": 8888,
        "status": "stopped",
        "identity_path": f"{harness.state_dir}/identity.json",
        "observed_ports": {"8888": False},
    }


def test_stop_reports_a_refused_stop_without_waiting(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    harness = _Harness(monkeypatch, tmp_path, stop_complete=False)

    assert run_recipe._command_stop(harness.args()) == 1

    assert "wait_closed" not in _event_names(harness)
    assert json.loads(capsys.readouterr().out)["status"] == "refused"


def test_main_reports_handler_errors_with_exit_two(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    status = run_recipe.main(
        [
            "start",
            "--target-config",
            str(tmp_path / "missing" / "target.yaml"),
            "--stage",
            "discover",
            "--port",
            "8888",
            "--state-dir",
            str(tmp_path),
            "--target-root",
            str(tmp_path),
            "--target-python",
            "python",
        ]
    )

    assert status == 2
    assert capsys.readouterr().err == (
        f"error: target config is missing: {tmp_path / 'missing' / 'target.yaml'}\n"
    )


@pytest.mark.parametrize(
    ("listening", "identity_status", "status"),
    [
        (True, "verified", "verified"),
        (True, "mismatch", "failed"),
        (False, "verified", "failed"),
    ],
)
def test_verify_requires_a_listening_port_and_a_verified_identity(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
    listening: bool,
    identity_status: str,
    status: str,
) -> None:
    harness = _Harness(monkeypatch, tmp_path, listening=listening)
    verified: list[Any] = []

    def fake_verify(service: Any, **kwargs: Any) -> dict[str, str]:
        verified.append((service.port, kwargs))
        return {"status": identity_status}

    monkeypatch.setattr(
        run_recipe._SAFE_LIFECYCLE, "verify_persisted_identity", fake_verify
    )

    exit_code = run_recipe._command_verify(harness.args())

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
        "target": "demo",
        "port": 8888,
        "listening": listening,
        "identity_status": identity_status,
        "status": status,
        "observed_ports": {"8888": listening},
    }


@pytest.mark.parametrize(
    "command", ["start-safe", "verify-safe", "stop-safe", "reset", "dirty", "status"]
)
def test_the_retired_commands_are_rejected(
    command: str, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        run_recipe.main([command])

    assert exit_info.value.code == 2
    assert f"invalid choice: '{command}'" in capsys.readouterr().err


def test_help_lists_only_the_target_lifecycle_commands(
    capsys: pytest.CaptureFixture[str],
) -> None:
    with pytest.raises(SystemExit) as exit_info:
        run_recipe.main(["--help"])

    assert exit_info.value.code == 0
    commands = re.search(r"\{([^}]*)\}", capsys.readouterr().out)
    assert commands is not None
    assert commands.group(1).split(",") == ["start", "verify", "stop"]


def test_the_legacy_stack_modules_and_names_are_gone() -> None:
    assert importlib.util.find_spec("asago_orch.qualification.stack_cleanup") is None
    for name in (
        "STACK_SERVERS",
        "STATE_TOOL",
        "KLARNA_SEED",
        "DEFAULT_DIRTY",
        "SAFE_TARGET_PORTS",
        "UNSAFE_PORTS",
        "TargetTopology",
        "start_stack",
        "stop_stack",
        "run_stack_cleanup",
    ):
        assert not hasattr(run_recipe, name)
