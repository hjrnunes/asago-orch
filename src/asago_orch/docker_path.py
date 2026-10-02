"""Locate the Docker CLI on macOS and Linux hosts."""

from __future__ import annotations

import os
import shutil
from collections.abc import Callable, Sequence
from pathlib import Path

KNOWN_DOCKER_PATHS: tuple[str, ...] = (
    "/usr/local/bin/docker",
    "/opt/homebrew/bin/docker",
    "/Applications/Docker.app/Contents/Resources/bin/docker",
)


class DockerNotFoundError(FileNotFoundError):
    """Raised when no executable Docker CLI exists on the host."""


def _is_executable_file(path: str) -> bool:
    candidate = Path(path)
    return candidate.is_file() and os.access(candidate, os.X_OK)


def resolve_docker_path(
    preferred: str | None = None,
    *,
    which: Callable[[str], str | None] = shutil.which,
    known_paths: Sequence[str] = KNOWN_DOCKER_PATHS,
) -> str:
    """Return the Docker CLI to run.

    Candidates, in order: ``preferred`` (for example a configured path), the
    first ``docker`` on ``PATH``, then ``known_paths``. The first executable
    file wins. Raises ``DockerNotFoundError`` listing every location tried.
    """

    tried: list[str] = []
    if preferred:
        if _is_executable_file(preferred):
            return preferred
        tried.append(preferred)
    found = which("docker")
    if found and _is_executable_file(found):
        return found
    for candidate in known_paths:
        if _is_executable_file(candidate):
            return candidate
        tried.append(candidate)
    raise DockerNotFoundError(
        "no executable docker CLI found; tried "
        f"{', '.join(tried) or 'no fixed locations'} and PATH. "
        "Install Docker or set docker_path in config/projects.yaml."
    )
