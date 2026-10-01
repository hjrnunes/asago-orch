"""Capture the repository, contract, and tool pins for a run."""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from asago_orch.config import ConfigError, ProjectsConfig

PINS_SCHEMA_VERSION = 1


class PinError(RuntimeError):
    """A pin could not be captured."""


def sha256_file(path: Path) -> str:
    """Return the SHA-256 digest of a file."""

    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for block in iter(lambda: handle.read(65536), b""):
            digest.update(block)
    return digest.hexdigest()


def _git(repository: Path, *args: str) -> str | None:
    """Run a read-only git command, or return None when unavailable."""

    try:
        completed = subprocess.run(
            ["git", "-C", str(repository), *args],
            capture_output=True,
            text=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    return completed.stdout.strip()


def git_diff_sha256(repository: Path) -> str | None:
    """Hash the tracked worktree diff used by a dirty repository."""

    try:
        completed = subprocess.run(
            ["git", "-C", str(repository), "diff", "HEAD"],
            capture_output=True,
            timeout=30,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if completed.returncode != 0:
        return None
    return hashlib.sha256(completed.stdout).hexdigest()


def repository_state(repository: Path) -> dict[str, Any]:
    """Return a checkout's commit, dirty flag, and dirty-diff digest."""

    commit = _git(repository, "rev-parse", "HEAD") if repository.is_dir() else None
    dirty = bool(_git(repository, "status", "--porcelain")) if commit else None
    return {
        "commit": commit,
        "dirty": dirty,
        "dirty_diff_sha256": git_diff_sha256(repository) if dirty else None,
    }


@dataclass(frozen=True)
class RepositoryPin:
    """One repository's identity at capture time."""

    key: str
    package: str
    path: str
    commit: str | None
    branch: str | None
    dirty: bool | None

    @property
    def resolved(self) -> bool:
        return self.commit is not None

    def to_document(self) -> dict[str, Any]:
        return {
            "package": self.package,
            "path": self.path,
            "commit": self.commit,
            "branch": self.branch,
            "dirty": self.dirty,
        }


@dataclass(frozen=True)
class ProjectPins:
    """Every pin captured at the start of a run."""

    schema_version: int
    captured_at: str
    python_floor: str
    repositories: Mapping[str, RepositoryPin]
    contract_locks: Mapping[str, str | None]
    tools: Mapping[str, Mapping[str, Any]]

    def to_document(self) -> dict[str, Any]:
        return {
            "schema_version": self.schema_version,
            "captured_at": self.captured_at,
            "python_floor": self.python_floor,
            "repositories": {
                key: pin.to_document() for key, pin in self.repositories.items()
            },
            "contract_locks": dict(self.contract_locks),
            "tools": {key: dict(value) for key, value in self.tools.items()},
        }

    def to_json(self) -> str:
        return json.dumps(self.to_document(), indent=2, sort_keys=True) + "\n"

    def commit_of(self, key: str) -> str | None:
        pin = self.repositories.get(key)
        return pin.commit if pin is not None else None


def capture_pins(
    config: ProjectsConfig,
    *,
    captured_at: str | None = None,
    now: datetime | None = None,
) -> ProjectPins:
    """Capture every configured repository, contract lock, and tool revision."""

    repositories: dict[str, RepositoryPin] = {}
    for key, repository in config.repositories.items():
        present = repository.path.is_dir()
        commit = _git(repository.path, "rev-parse", "HEAD") if present else None
        repositories[key] = RepositoryPin(
            key=key,
            package=repository.package,
            path=str(repository.path),
            commit=commit,
            branch=(
                _git(repository.path, "rev-parse", "--abbrev-ref", "HEAD")
                if present
                else None
            ),
            dirty=(
                bool(_git(repository.path, "status", "--porcelain"))
                if present and commit
                else None
            ),
        )

    contract_locks = {}
    for contract in config.contracts:
        contract_locks[f"{contract.id}:authority"] = _digest_or_none(
            contract.authority.lock
        )
        contract_locks[f"{contract.id}:mirror"] = _digest_or_none(contract.mirror.lock)
    tools: dict[str, Mapping[str, Any]] = {}
    for key, tool in config.tools.items():
        tools[key] = {
            "repository": tool.repository,
            "revision": tool.revision,
            "interpreter": str(tool.interpreter) if tool.interpreter else None,
            "checkout": str(tool.checkout) if tool.checkout else None,
            "checkout_commit": (
                _git(tool.checkout, "rev-parse", "HEAD")
                if tool.checkout is not None and tool.checkout.is_dir()
                else None
            ),
        }

    stamp = captured_at or (now or datetime.now(UTC)).isoformat()
    return ProjectPins(
        schema_version=PINS_SCHEMA_VERSION,
        captured_at=stamp,
        python_floor=config.python_floor,
        repositories=repositories,
        contract_locks=contract_locks,
        tools=tools,
    )


def _digest_or_none(path: Path | None) -> str | None:
    if path is None or not path.is_file():
        return None
    return sha256_file(path)


def validate_pin_paths(pins: ProjectPins, required: Iterable[str]) -> tuple[str, ...]:
    """Check that named repositories resolve to a commit."""

    problems = []
    for key in required:
        pin = pins.repositories.get(key)
        if pin is None:
            problems.append(f"pin document does not name repository '{key}'")
        elif not pin.resolved:
            problems.append(f"pin for repository '{key}' has no commit")
    return tuple(problems)


def ensure_resolvable(config: ProjectsConfig, keys: Sequence[str]) -> None:
    """Raise when a required repository is absent or has no interpreter."""

    try:
        config.require_repositories(keys)
    except ConfigError as exc:
        raise PinError(str(exc)) from exc


__all__ = [
    "PINS_SCHEMA_VERSION",
    "PinError",
    "ProjectPins",
    "RepositoryPin",
    "capture_pins",
    "ensure_resolvable",
    "sha256_file",
    "validate_pin_paths",
]
