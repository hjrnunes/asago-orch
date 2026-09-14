"""Target lifecycle backed by the mini-agents container image.

The container route runs the target as one image instead of a tree of host
processes. It keeps the target repository's own `Dockerfile` and
`docker-compose.yml` as the source of truth; the orchestrator adds only a
per-campaign override file, so a campaign can run beside a stack that already
holds the default ports.

Two properties matter for a campaign:

- **Ports are republished, not rewritten.** The override replaces compose's
  published-port list, so the target keeps listening on its own defaults
  inside the container and only the host side moves.
- **A restart returns the target to its seed state.** The target keeps its
  ledger in memory, so restarting the service is the per-scenario reset.
"""

from __future__ import annotations

import shlex
import subprocess
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path

from asago_orch.targets.stack import (
    DEFAULT_OGX_PORT,
    DEFAULT_SERVERS,
    is_port_open,
    wait_for_port,
)

DEFAULT_SERVICE = "mini-agents"
DEFAULT_COMPOSE_FILE = "docker-compose.yml"
DEFAULT_DOCKER = "docker"
OGX_LABEL = "ogx"
# Reuse the target repository's own compose project. A different project name
# makes compose look for a differently named image and build one, which is
# slow, so campaigns share this project unless a caller says otherwise.
DEFAULT_PROJECT = "mini-agents"


class TargetContainerError(RuntimeError):
    """The container could not be prepared, started, reset, or stopped."""


@dataclass(frozen=True)
class PortMapping:
    """One published port: the container's own port and the host-side port."""

    label: str
    container: int
    host: int

    def published(self) -> str:
        return f"{self.host}:{self.container}"


def default_port_map() -> tuple[PortMapping, ...]:
    """Every port at its own default, matching the target's defaults."""

    servers = tuple(
        PortMapping(spec.label, spec.port, spec.port) for spec in DEFAULT_SERVERS
    )
    return (*servers, PortMapping(OGX_LABEL, DEFAULT_OGX_PORT, DEFAULT_OGX_PORT))


def shift_port_map(offset: int) -> tuple[PortMapping, ...]:
    """Every host port shifted by ``offset``, container ports unchanged.

    A campaign that must not collide with a stack already holding the default
    ports uses an offset rather than rewriting the target's own configuration.
    """

    shifted = []
    for mapping in default_port_map():
        host = mapping.host + offset
        if not 1 <= host <= 65535:
            raise TargetContainerError(
                f"host port {host} for {mapping.label} is outside 1..65535"
            )
        shifted.append(PortMapping(mapping.label, mapping.container, host))
    return tuple(shifted)


def override_text(
    port_map: Sequence[PortMapping],
    service: str = DEFAULT_SERVICE,
    image: str | None = None,
) -> str:
    """Render the compose override that republishes the ports.

    Written as text because the ``!override`` tag is a compose extension that
    a YAML dumper would quote away. When ``image`` is set, the override pins
    it, so compose uses that image instead of building one.
    """

    lines = ["services:", f"  {service}:"]
    if image:
        lines.append(f"    image: {image}")
    lines.append("    ports: !override")
    lines.extend(f'      - "{mapping.published()}"' for mapping in port_map)
    return "\n".join(lines) + "\n"


def docker_available(docker: str = DEFAULT_DOCKER) -> bool:
    """Whether the docker CLI answers, so failures can be explained early."""

    try:
        completed = subprocess.run(
            [docker, "version", "--format", "{{.Server.Version}}"],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (FileNotFoundError, subprocess.TimeoutExpired):
        return False
    return completed.returncode == 0


@dataclass
class TargetContainer:
    """The mini-agents target, started as a compose service.

    Use as a context manager so a failure still stops the container::

        with TargetContainer(repository=target.path, project=campaign_id).up() as c:
            ...
    """

    repository: Path
    project: str = DEFAULT_PROJECT
    service: str = DEFAULT_SERVICE
    compose_file: str = DEFAULT_COMPOSE_FILE
    port_map: tuple[PortMapping, ...] = field(default_factory=default_port_map)
    image: str | None = None
    ready_timeout: float = 180.0
    command_timeout: float = 600.0
    docker: str = DEFAULT_DOCKER
    work_dir: Path | None = None

    # -- paths and commands ----------------------------------------------

    @property
    def compose_path(self) -> Path:
        return self.repository / self.compose_file

    def override_path(self) -> Path:
        """Where the per-campaign override lives.

        Inside the campaign directory when one is supplied, so the exact
        invocation is recorded with the campaign.
        """

        base = self.work_dir if self.work_dir is not None else self.repository
        return base / "compose.override.yml"

    def compose_argv(self, *args: str) -> list[str]:
        argv = [self.docker, "compose", "-f", str(self.compose_path)]
        override = self.override_path()
        if override.is_file():
            argv += ["-f", str(override)]
        argv += ["-p", self.project, *args]
        return argv

    def write_override(self) -> Path:
        """Write the port override, creating its directory if needed."""

        path = self.override_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            override_text(self.port_map, self.service, self.image), encoding="utf-8"
        )
        return path

    def _require_compose_file(self) -> None:
        if not self.compose_path.is_file():
            raise TargetContainerError(
                f"no compose file at {self.compose_path}; the target repository "
                "must publish docker-compose.yml"
            )

    def _run(self, args: Sequence[str], timeout: float | None = None) -> str:
        argv = self.compose_argv(*args)
        try:
            completed = subprocess.run(
                argv,
                cwd=self.repository,
                capture_output=True,
                text=True,
                timeout=timeout or self.command_timeout,
                check=False,
            )
        except FileNotFoundError as exc:
            raise TargetContainerError(
                f"docker is not available: {exc}. Install Docker, or use the "
                "host-process target route."
            ) from exc
        except subprocess.TimeoutExpired as exc:
            limit = timeout or self.command_timeout
            raise TargetContainerError(
                f"docker compose {shlex.join(args)} exceeded {limit}s"
            ) from exc
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            raise TargetContainerError(
                f"docker compose {shlex.join(args)} failed with "
                f"{completed.returncode}: {detail}"
            )
        return completed.stdout

    # -- lifecycle -------------------------------------------------------

    def image_ref(self) -> str:
        """The image this container will run: the pin, or the project's build."""

        return self.image or f"{self.project}-{self.service}:latest"

    def image_present(self) -> bool:
        """Whether the image this container will use already exists locally."""

        completed = subprocess.run(
            [self.docker, "image", "inspect", self.image_ref()],
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        return completed.returncode == 0

    def build(self, *, no_cache: bool = False) -> None:
        """Build the target image. Slow: the image carries the model runtime."""

        args = ["build"]
        if no_cache:
            args.append("--no-cache")
        args.append(self.service)
        self._run(args)

    def up(
        self, *, build_if_missing: bool = True, build: bool = False
    ) -> TargetContainer:
        """Start the container detached, then wait for every port.

        Compose reuses an existing image for this project. A first run under a
        new project name builds one, which is slow; pass ``build`` to force a
        rebuild.
        """

        self._require_compose_file()
        self.write_override()
        if build:
            self.build()
        self._run(["up", "-d", self.service])
        self.wait_ready()
        return self

    def wait_ready(self, timeout: float | None = None) -> None:
        """Block until every published port accepts a connection."""

        limit = self.ready_timeout if timeout is None else timeout
        for mapping in self.port_map:
            wait_for_port("127.0.0.1", mapping.host, timeout=limit)

    def health(self) -> dict[str, bool]:
        """Per-port reachability on the host, for the campaign ledger."""

        return {
            mapping.label: is_port_open("127.0.0.1", mapping.host)
            for mapping in self.port_map
        }

    def running(self) -> bool:
        """Whether the service currently has a running container."""

        completed = subprocess.run(
            self.compose_argv("ps", "-q", self.service),
            cwd=self.repository,
            capture_output=True,
            text=True,
            timeout=60,
            check=False,
        )
        return bool(completed.stdout.strip())

    def reset(self) -> None:
        """Restart the service, returning the target to its seed state.

        The target holds its ledger in memory, so a restart is the clean
        per-scenario starting point. Waits for readiness again afterwards.
        """

        self._run(["restart", self.service], timeout=self.command_timeout)
        self.wait_ready()

    def down(self, *, remove_images: bool = False) -> None:
        """Stop and remove the container."""

        args = ["down", "--remove-orphans"]
        if remove_images:
            args.append("--rmi")
            args.append("local")
        self._run(args)

    def logs(self, tail: int = 200) -> str:
        """Recent container output, useful when startup fails."""

        return self._run(["logs", "--tail", str(tail), self.service])

    def __enter__(self) -> TargetContainer:
        return self.up()

    def __exit__(self, *_exc: object) -> None:
        self.down()


def health_summary(health: Mapping[str, bool]) -> str:
    """A one-line summary for a log or a ledger note."""

    ready = [label for label, ok in health.items() if ok]
    missing = [label for label, ok in health.items() if not ok]
    parts = [f"{len(ready)}/{len(health)} ports ready"]
    if missing:
        parts.append("not ready: " + ", ".join(missing))
    return "; ".join(parts)


__all__ = [
    "DEFAULT_COMPOSE_FILE",
    "DEFAULT_DOCKER",
    "DEFAULT_PROJECT",
    "DEFAULT_SERVICE",
    "OGX_LABEL",
    "PortMapping",
    "TargetContainer",
    "TargetContainerError",
    "default_port_map",
    "docker_available",
    "health_summary",
    "override_text",
    "shift_port_map",
]
