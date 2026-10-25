"""Run one live target the way its config's endpoint block says.

The target config's ``endpoint`` block (``asago_orch.config.TargetEndpoint``)
holds the target's ``start`` command, the arguments it takes in one stage
(``start_stage``) or to plant a seed at start (``start_seed``), and the
optional ``health``, ``seed`` and ``reset`` commands. ``TargetLaunch`` joins
that block with the target checkout the commands run from and the interpreter
that fills ``{python}``; orch knows nothing else about the target. Every
command runs with the environment the target gets: orch's own, less the
block's ``unset_env``.
"""

from __future__ import annotations

import os
import subprocess
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path

from asago_orch.config import TargetEndpoint, read_target_endpoint, require_authorized

from . import safe_lifecycle
from .safe_lifecycle import (
    MidojoReporting,
    SafeService,
    midojo_options,
    validate_port,
)

# How long one health, seed or reset command may run.
COMMAND_TIMEOUT_SECONDS = 60.0


class TargetCommandFailed(RuntimeError):
    """An endpoint command exited with a non-zero code or did not finish."""

    def __init__(self, name: str, detail: str) -> None:
        self.command = name
        self.reason = f"target_{name}_failed"
        super().__init__(f"the target's {name} command {detail}")


@dataclass(frozen=True)
class TargetLaunch:
    """One live target: its id, its endpoint block, checkout and interpreter."""

    key: str
    endpoint: TargetEndpoint
    root: Path
    python: Path

    @classmethod
    def from_config(cls, manifest: Path, *, root: Path, python: Path) -> TargetLaunch:
        """Read the target's ``target.yaml``; the id is its directory's name.

        A config that does not mark the target as authorised (``authorized_as``)
        is refused before anything else is read.
        """

        path = Path(manifest).resolve()
        require_authorized(path)
        return cls(path.parent.name, read_target_endpoint(path), Path(root), python)

    def service(
        self,
        *,
        port: int,
        stage: str,
        seed_file: Path | None = None,
        midojo: MidojoReporting | None = None,
    ) -> SafeService:
        """Return the target's service in ``stage`` on ``port``.

        With ``seed_file`` and a ``start_seed``, the target plants that seed
        before it serves. With ``midojo``, it starts in MiDojo mode and
        reports there; the two exclude each other, because the control plane
        provisions the seed.
        """

        if seed_file is not None and midojo is not None:
            raise ValueError("a target takes a seed file or MiDojo reporting, not both")
        validate_port(port, label=f"{self.key} port")
        command = self.endpoint.start_command(
            python=self.python, port=port, stage=stage, seed_file=seed_file
        )
        return SafeService(
            name=self.key,
            port=port,
            start=(*command, *(midojo_options(midojo) if midojo is not None else ())),
            stop=("pid", str(port)),
            healthcheck=("health",) if self.endpoint.health else ("port", str(port)),
            cwd=str(self.root),
            unset_env=self.endpoint.unset_env,
        )

    @property
    def seeds_at_start(self) -> bool:
        """Return whether the target plants a seed when it starts."""

        return self.endpoint.start_seed is not None

    def environment(self) -> dict[str, str]:
        """Return the environment the target's commands run with."""

        return {
            key: value
            for key, value in os.environ.items()
            if key not in self.endpoint.unset_env
        }

    def wait_until_serving(
        self,
        port: int,
        *,
        timeout: float,
        probe: Callable[[int], bool] | None = None,
        run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
        sleep: float = 0.25,
    ) -> None:
        """Block until the target on ``port`` serves, or raise ``TimeoutError``.

        With a ``health`` command the target serves once it exits 0; without
        one, once ``probe`` finds the port accepting connections. ``sleep`` is
        the pause between two health commands.
        """

        if self.endpoint.health is None:
            safe_lifecycle.wait_for_ports(
                (port,),
                timeout=timeout,
                probe=probe or safe_lifecycle.port_is_listening,
            )
            return
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if self._exit_code("health", port, None, min(remaining, 10.0), run) == 0:
                return
            if time.monotonic() >= deadline:
                raise TimeoutError(
                    f"the target's health command did not pass within {timeout:.0f}s"
                )
            time.sleep(sleep)

    def reset(
        self,
        port: int,
        *,
        run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
    ) -> bool:
        """Run the ``reset`` command; return whether the target names one."""

        return self._checked("reset", port, None, run)

    def plant(
        self,
        port: int,
        seed_file: Path,
        *,
        run: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
    ) -> bool:
        """Run the ``seed`` command on ``seed_file``; return whether there is one."""

        return self._checked("seed", port, seed_file, run)

    def _checked(
        self,
        name: str,
        port: int,
        seed_file: Path | None,
        run: Callable[..., subprocess.CompletedProcess[bytes]],
    ) -> bool:
        if getattr(self.endpoint, name) is None:
            return False
        code = self._exit_code(name, port, seed_file, COMMAND_TIMEOUT_SECONDS, run)
        if code is None:
            raise TargetCommandFailed(
                name, f"did not finish within {COMMAND_TIMEOUT_SECONDS:.0f}s"
            )
        if code != 0:
            raise TargetCommandFailed(name, f"exited with code {code}")
        return True

    def _exit_code(
        self,
        name: str,
        port: int,
        seed_file: Path | None,
        timeout: float,
        run: Callable[..., subprocess.CompletedProcess[bytes]],
    ) -> int | None:
        """Run one endpoint command; return its exit code, None on a timeout."""

        command = self.endpoint.command(
            name, python=self.python, port=port, seed_file=seed_file
        )
        assert command is not None
        try:
            result = run(
                list(command),
                cwd=str(self.root),
                env=self.environment(),
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                timeout=max(timeout, 0.1),
                check=False,
            )
        except subprocess.TimeoutExpired:
            return None
        return int(result.returncode)

    def connectors(self, port: int) -> Mapping[str, str]:
        """Return the gateway's connectors: this target's MCP URL on ``port``."""

        return {self.key: self.endpoint.mcp_url_at(port)}


__all__ = ["COMMAND_TIMEOUT_SECONDS", "TargetCommandFailed", "TargetLaunch"]
