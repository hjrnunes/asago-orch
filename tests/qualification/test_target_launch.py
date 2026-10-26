"""A target runs only as its config's endpoint block says."""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from asago_orch.config import ConfigError, TargetEndpoint
from asago_orch.qualification.safe_lifecycle import TOOL_SESSION_ENV
from asago_orch.qualification.target_launch import TargetCommandFailed, TargetLaunch


def _endpoint(**changes: Any) -> TargetEndpoint:
    values: dict[str, Any] = {
        "agent_url": "http://127.0.0.1:8321/v1",
        "mcp_url": "http://127.0.0.1:{port}/mcp",
        "port": 8888,
        "start": ("{python}", "-m", "demo", "--port", "{port}"),
    }
    values.update(changes)
    return TargetEndpoint(**values)


def _launch(tmp_path: Path, **changes: Any) -> TargetLaunch:
    return TargetLaunch("demo", _endpoint(**changes), tmp_path, Path(sys.executable))


class _Runs:
    """Answer each endpoint command with the next exit code."""

    def __init__(self, *codes: int | None) -> None:
        self.codes = list(codes)
        self.calls: list[dict[str, Any]] = []

    def __call__(self, command: list[str], **options: Any) -> Any:
        self.calls.append({"command": command, **options})
        code = self.codes.pop(0)
        if code is None:
            raise subprocess.TimeoutExpired(command, options["timeout"])
        return subprocess.CompletedProcess(command, code)


def test_a_launch_reads_the_endpoint_block_of_the_target_config(
    tmp_path: Path,
) -> None:
    manifest = tmp_path / "targets" / "demo" / "target.yaml"
    manifest.parent.mkdir(parents=True)
    manifest.write_text(
        yaml.safe_dump(
            {
                "target": "demo",
                "authorized_as": "test_instance",
                "endpoint": {
                    "agent_url": "http://127.0.0.1:8321/v1",
                    "mcp_url": "http://127.0.0.1:{port}/sse",
                    "port": 8890,
                    "start": ["{python}", "serve", "{port}"],
                },
            }
        ),
        encoding="utf-8",
    )

    launch = TargetLaunch.from_config(manifest, root=tmp_path, python=Path("py"))

    assert launch.key == "demo"
    assert launch.endpoint.port == 8890
    assert launch.service(port=8890, stage="discover").start == ("py", "serve", "8890")
    assert launch.connectors(20001) == {"demo": "http://127.0.0.1:20001/sse"}


def test_a_target_that_names_no_start_cannot_be_started(tmp_path: Path) -> None:
    with pytest.raises(ConfigError, match="names no endpoint.start"):
        _launch(tmp_path, start=None).service(port=8888, stage="execute")


def test_the_service_runs_from_the_checkout_without_the_unset_variables(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEMO_OBSERVER", "1")
    monkeypatch.setenv("DEMO_KEEP", "kept")
    launch = _launch(tmp_path, unset_env=("DEMO_OBSERVER",))

    service = launch.service(port=18101, stage="execute")

    assert service.cwd == str(tmp_path)
    assert service.unset_env == ("DEMO_OBSERVER",)
    assert service.stop == ("pid", "18101")
    assert "DEMO_OBSERVER" not in launch.environment()
    assert launch.environment()["DEMO_KEEP"] == "kept"


def test_the_health_reset_and_seed_commands_get_no_midojo_session(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Each command records the names of the variables it was given.
    record = (
        "import json, os, sys; "
        "open(sys.argv[1], 'w').write(json.dumps(sorted(os.environ)))"
    )
    health, reset, seed = (
        tmp_path / f"{name}.json" for name in ("health", "reset", "seed")
    )
    launch = _launch(
        tmp_path,
        health=("{python}", "-c", record, str(health)),
        reset=("{python}", "-c", record, str(reset)),
        seed=("{python}", "-c", record, str(seed)),
    )
    for name in TOOL_SESSION_ENV:
        monkeypatch.setenv(name, "inherited")
    monkeypatch.setenv("DEMO_KEEP", "kept")

    launch.wait_until_serving(18101, timeout=10.0, probe=lambda _port: False)
    assert launch.reset(18101) is True
    assert launch.plant(18101, tmp_path / "seed-file.json") is True

    for written in (health, reset, seed):
        names = set(json.loads(written.read_text()))
        assert not names & set(TOOL_SESSION_ENV), written.name
        assert "DEMO_KEEP" in names
    assert len(TOOL_SESSION_ENV) == 5


def test_without_a_health_command_the_target_serves_once_its_port_listens(
    tmp_path: Path,
) -> None:
    probes: list[int] = []

    _launch(tmp_path).wait_until_serving(
        18101, timeout=1.0, probe=lambda port: probes.append(port) or True
    )

    assert probes == [18101]


def test_the_health_command_runs_until_it_passes(tmp_path: Path) -> None:
    runs = _Runs(1, None, 0)
    launch = _launch(tmp_path, health=("{python}", "-m", "demo", "ping", "{mcp_url}"))

    launch.wait_until_serving(
        18101, timeout=5.0, probe=lambda _port: False, run=runs, sleep=0.0
    )

    assert len(runs.calls) == 3
    assert runs.calls[0]["command"] == [
        sys.executable,
        "-m",
        "demo",
        "ping",
        "http://127.0.0.1:18101/mcp",
    ]
    assert runs.calls[0]["cwd"] == str(tmp_path)


def test_a_health_command_that_never_passes_times_out(tmp_path: Path) -> None:
    launch = _launch(tmp_path, health=("false",))

    with pytest.raises(TimeoutError, match="health command did not pass within 0s"):
        launch.wait_until_serving(18101, timeout=0.0, run=_Runs(1, 1, 1, 1), sleep=0.0)


@pytest.mark.parametrize("name", ["reset", "plant"])
def test_a_target_without_the_command_runs_nothing(tmp_path: Path, name: str) -> None:
    runs = _Runs()
    launch = _launch(tmp_path)

    if name == "reset":
        assert launch.reset(18101, run=runs) is False
    else:
        assert launch.plant(18101, tmp_path / "seed.json", run=runs) is False
    assert runs.calls == []


def test_the_reset_and_seed_commands_are_filled_and_checked(tmp_path: Path) -> None:
    runs = _Runs(0, 0)
    launch = _launch(
        tmp_path,
        reset=("{python}", "reset", "{port}"),
        seed=("{python}", "seed", "{seed_file}"),
    )

    assert launch.reset(18101, run=runs) is True
    assert launch.plant(18101, tmp_path / "seed.json", run=runs) is True
    assert [call["command"] for call in runs.calls] == [
        [sys.executable, "reset", "18101"],
        [sys.executable, "seed", str(tmp_path / "seed.json")],
    ]


@pytest.mark.parametrize(
    ("code", "detail"), [(2, "exited with code 2"), (None, "did not finish")]
)
def test_a_failed_command_is_reported_by_name(
    tmp_path: Path, code: int | None, detail: str
) -> None:
    launch = _launch(tmp_path, reset=("reset",))

    with pytest.raises(
        TargetCommandFailed, match=f"the target's reset command {detail}"
    ):
        launch.reset(18101, run=_Runs(code))
