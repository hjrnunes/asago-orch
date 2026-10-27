"""Capture the repository, contract, and tool pins for a run."""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from asago_orch.config import ProjectsConfig, Repository, SharedContract, Tool

PINS_SCHEMA_VERSION = 1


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


def git_revision(repository: Path) -> str | None:
    """Return the checked-out commit of one repository, or None."""

    try:
        result = subprocess.run(
            ["git", "-C", str(repository), "rev-parse", "HEAD"],
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            text=True,
            timeout=5,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return None
    return result.stdout.strip() if result.returncode == 0 else None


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


def worktree_dirty(repository: Path) -> bool | None:
    """Return whether a checkout's working tree has changes, or None without git.

    Untracked files count whatever the checkout's ``status.showUntrackedFiles``
    says. The repository pins keep their own, configurable, flag: it feeds the
    stage fingerprints.
    """

    status = _git(repository, "status", "--porcelain", "--untracked-files=normal")
    return None if status is None else bool(status)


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


def capture_pins(
    config: ProjectsConfig,
    *,
    captured_at: str | None = None,
    now: datetime | None = None,
) -> ProjectPins:
    """Capture every configured repository, contract lock, and tool revision."""

    repositories = {
        key: _repository_pin(key, repository)
        for key, repository in config.repositories.items()
    }
    contract_locks = {
        key: _digest_or_none(lock)
        for contract in config.contracts
        for key, lock in _contract_lock_paths(contract)
    }
    tools = {key: _tool_pin(tool) for key, tool in config.tools.items()}

    stamp = captured_at or (now or datetime.now(UTC)).isoformat()
    return ProjectPins(
        schema_version=PINS_SCHEMA_VERSION,
        captured_at=stamp,
        python_floor=config.python_floor,
        repositories=repositories,
        contract_locks=contract_locks,
        tools=tools,
    )


def _repository_pin(key: str, repository: Repository) -> RepositoryPin:
    present = repository.path.is_dir()
    commit = _git(repository.path, "rev-parse", "HEAD") if present else None
    return RepositoryPin(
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


def _tool_pin(tool: Tool) -> dict[str, Any]:
    return {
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


def _contract_lock_paths(
    contract: SharedContract,
) -> list[tuple[str, Path | None]]:
    """Name each lock of a contract; a lone mirror keeps the earlier ``:mirror`` key."""

    locks: list[tuple[str, Path | None]] = [
        (f"{contract.id}:authority", contract.authority.lock)
    ]
    if len(contract.mirrors) == 1:
        return [*locks, (f"{contract.id}:mirror", contract.mirrors[0].lock)]
    return locks + [
        (f"{contract.id}:mirror:{mirror.repository}", mirror.lock)
        for mirror in contract.mirrors
    ]


def _digest_or_none(path: Path | None) -> str | None:
    if path is None or not path.is_file():
        return None
    return sha256_file(path)


__all__ = [
    "PINS_SCHEMA_VERSION",
    "ProjectPins",
    "RepositoryPin",
    "capture_pins",
    "sha256_file",
]
