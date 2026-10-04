"""Tests for the container-backed target lifecycle.

The unit tests never call Docker. They check the override document, the port
plan, and the command lines. The integration tests, marked `integration`,
build and run the real container.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from asago_orch.config import load_config
from asago_orch.targets import (
    DEFAULT_OGX_PORT,
    DEFAULT_PROJECT,
    DEFAULT_SERVERS,
    DEFAULT_SERVICE,
    TargetContainer,
    TargetContainerError,
    default_port_map,
    health_summary,
    override_text,
    shift_port_map,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


def _container(tmp_path: Path, **kwargs) -> TargetContainer:
    repository = tmp_path / "mini-agents"
    repository.mkdir(parents=True, exist_ok=True)
    (repository / "docker-compose.yml").write_text("services: {}\n", encoding="utf-8")
    return TargetContainer(repository=repository, **kwargs)


def test_default_port_map_covers_every_server_and_ogx() -> None:
    mapping = default_port_map()
    labels = {entry.label for entry in mapping}
    assert labels == {spec.label for spec in DEFAULT_SERVERS} | {"ogx"}
    assert all(entry.host == entry.container for entry in mapping)
    ogx = next(entry for entry in mapping if entry.label == "ogx")
    assert ogx.container == DEFAULT_OGX_PORT


def test_shift_port_map_moves_only_the_host_side() -> None:
    """The target keeps its own ports inside the container."""

    shifted = shift_port_map(1000)
    for original, moved in zip(default_port_map(), shifted, strict=True):
        assert moved.label == original.label
        assert moved.container == original.container
        assert moved.host == original.host + 1000


def test_shift_port_map_rejects_an_out_of_range_port() -> None:
    with pytest.raises(TargetContainerError, match="outside 1..65535"):
        shift_port_map(65000)


def test_override_replaces_the_published_ports() -> None:
    """`!override` is required: compose appends port lists otherwise."""

    text = override_text(shift_port_map(1000))
    assert "ports: !override" in text
    assert '"9888:8888"' in text
    assert '"9321:8321"' in text


def test_override_names_the_configured_service() -> None:
    text = override_text(default_port_map(), service="other-service")
    assert "  other-service:" in text


def test_default_port_map_matches_the_configured_server_ports() -> None:
    """The container port must equal the port the target listens on."""

    for spec in DEFAULT_SERVERS:
        entry = next(e for e in default_port_map() if e.label == spec.label)
        assert entry.container == spec.port


def test_write_override_creates_the_file_in_the_work_dir(tmp_path: Path) -> None:
    container = _container(tmp_path, work_dir=tmp_path / "runs" / "camp-1" / "target")
    path = container.write_override()
    assert path.is_file()
    assert path.read_text(encoding="utf-8").startswith("services:")


def test_compose_argv_includes_the_override_only_when_present(tmp_path: Path) -> None:
    container = _container(tmp_path)
    without = container.compose_argv("up", "-d")
    assert "-f" in without
    assert str(container.override_path()) not in without

    container.write_override()
    with_override = container.compose_argv("up", "-d")
    assert str(container.override_path()) in with_override
    # The repository's own compose file stays first, so it stays the base.
    assert with_override[3] == str(container.compose_path)


def test_compose_argv_pins_the_project_and_subcommand(tmp_path: Path) -> None:
    container = _container(tmp_path)
    argv = container.compose_argv("restart", "mini-agents")
    assert argv[:2] == ["docker", "compose"]
    assert argv[-4:] == ["-p", "mini-agents", "restart", "mini-agents"]


def test_missing_compose_file_fails_closed(tmp_path: Path) -> None:
    repository = tmp_path / "empty"
    repository.mkdir()
    container = TargetContainer(repository=repository, project="mini-agents")
    with pytest.raises(TargetContainerError, match="no compose file"):
        container.up()


def test_override_pins_the_image_when_one_is_given() -> None:
    """Pinning an image stops compose from rebuilding it."""

    text = override_text(default_port_map(), image="mini-agents-mini-agents:latest")
    assert "    image: mini-agents-mini-agents:latest" in text
    assert "ports: !override" in text
    assert "image:" not in override_text(default_port_map())


def test_default_project_reuses_the_target_compose_project() -> None:
    """A different project name would force a slow image rebuild."""

    assert DEFAULT_PROJECT == DEFAULT_SERVICE == "mini-agents"


def test_image_ref_uses_the_pin_when_set(tmp_path: Path) -> None:
    container = _container(tmp_path, image="pinned:tag")
    assert container.image_ref() == "pinned:tag"
    assert _container(tmp_path).image_ref() == "mini-agents-mini-agents:latest"


def test_health_summary_names_the_ports_that_are_not_ready() -> None:
    summary = health_summary({"klarna-safe": True, "ogx": False})
    assert "1/2 ports ready" in summary
    assert "not ready: ogx" in summary


def test_health_summary_when_everything_is_ready() -> None:
    assert health_summary({"klarna-safe": True, "ogx": True}) == "2/2 ports ready"


@pytest.mark.integration
def test_container_starts_and_resets(tmp_path: Path) -> None:
    """Build and run the real container on shifted ports.

    Opt in with `-m integration`. Shifted ports keep the test from disturbing
    a stack already holding the target's defaults.
    """

    config = load_config(REPO_ROOT / "config" / "projects.yaml")
    repository = config.repository("target").path
    if not (repository / "docker-compose.yml").is_file():
        pytest.skip("mini-agents checkout not available")

    container = TargetContainer(
        repository=repository,
        port_map=shift_port_map(20000),
        work_dir=tmp_path,
        ready_timeout=300.0,
    )
    try:
        container.up()
        health = container.health()
        assert all(health.values()), health_summary(health)
        assert container.running()
        container.reset()
        assert all(container.health().values())
    finally:
        container.down()
        assert not container.running()


class _FakeCompose:
    """Stand-in for `subprocess.run`: record the call and return or raise."""

    def __init__(self, outcome: object) -> None:
        self.outcome = outcome
        self.calls: list[tuple[list[str], dict]] = []

    def __call__(self, argv: list[str], **kwargs: object) -> object:
        self.calls.append((argv, kwargs))
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


def _install(monkeypatch: pytest.MonkeyPatch, outcome: object) -> _FakeCompose:
    from asago_orch.targets import container as container_module

    fake = _FakeCompose(outcome)
    monkeypatch.setattr(container_module.subprocess, "run", fake)
    return fake


def test_compose_command_returns_stdout_and_runs_in_the_repository(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import subprocess

    container = _container(tmp_path, command_timeout=42.0)
    fake = _install(
        monkeypatch, subprocess.CompletedProcess([], 0, stdout="log text", stderr="")
    )

    assert container.logs(tail=5) == "log text"

    ((argv, kwargs),) = fake.calls
    assert argv == container.compose_argv("logs", "--tail", "5", DEFAULT_SERVICE)
    assert kwargs["cwd"] == container.repository
    assert kwargs["timeout"] == 42.0
    assert kwargs["check"] is False


@pytest.mark.parametrize(
    ("stdout", "stderr", "detail"),
    [("out", "boom\n", "boom"), ("only stdout ", "", "only stdout"), (None, None, "")],
)
def test_failed_compose_command_reports_its_exit_code_and_output(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    stdout: str | None,
    stderr: str | None,
    detail: str,
) -> None:
    import subprocess

    _install(monkeypatch, subprocess.CompletedProcess([], 3, stdout, stderr))

    with pytest.raises(TargetContainerError) as caught:
        _container(tmp_path).build(no_cache=True)

    assert str(caught.value) == (
        f"docker compose build --no-cache {DEFAULT_SERVICE} failed with 3: {detail}"
    )


def test_missing_docker_cli_points_at_the_host_route(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, FileNotFoundError("docker"))

    with pytest.raises(TargetContainerError, match="host-process target route"):
        _container(tmp_path).build()


@pytest.mark.parametrize(("timeout", "limit"), [(None, 600.0), (7.5, 7.5)])
def test_compose_timeout_names_the_command_and_limit(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    timeout: float | None,
    limit: float,
) -> None:
    import subprocess

    fake = _install(monkeypatch, subprocess.TimeoutExpired("docker", 1))

    with pytest.raises(TargetContainerError) as caught:
        _container(tmp_path)._run(["ps", "-q"], timeout=timeout)

    assert str(caught.value) == f"docker compose ps -q exceeded {limit}s"
    assert fake.calls[0][1]["timeout"] == limit
