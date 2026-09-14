"""Capture and verify the pins a campaign depends on.

A campaign is reproducible only if it records the exact revisions, contract
digests, and script digests it ran against. This module captures that set and
checks a later reading against a live checkout, so drift is detected rather
than assumed away.
"""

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

# Qualification and scoring scripts whose behavior a campaign depends on,
# each relative to the producer repository root. Their digests are recorded
# because their command-line interface is not a versioned contract.
INTERFACE_SCRIPTS: Mapping[str, str] = {
    "garak_case_runner": "scripts/qualification/garak_case_runner.py",
    "capture_runtime_context": "scripts/qualification/capture_runtime_context.py",
    "evaluation": "scripts/qualification/evaluation.py",
    "score_run": "scripts/gold/score_run.py",
    "review_run": "scripts/gold/review_run.py",
}

PINS_SCHEMA_VERSION = 1


class PinError(RuntimeError):
    """A pin could not be captured or failed verification."""


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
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


@dataclass(frozen=True)
class RepositoryPin:
    """One repository's identity at capture time."""

    key: str
    package: str
    path: str
    commit: str | None
    branch: str | None
    dirty: bool | None
    python: str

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
            "python": self.python,
        }


@dataclass(frozen=True)
class ProjectPins:
    """Every pin a campaign depends on."""

    schema_version: int
    captured_at: str
    python_floor: str
    repositories: Mapping[str, RepositoryPin]
    contract_locks: Mapping[str, str | None]
    interface_scripts: Mapping[str, str | None]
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
            "interface_scripts": dict(self.interface_scripts),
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
    """Record the current state of every repository and interface.

    Every repository in the configuration is captured, so a campaign ledger
    names all of them even when a run uses only some.
    """

    repositories: dict[str, RepositoryPin] = {}
    for key, repository in config.repositories.items():
        present = repository.path.is_dir()
        repositories[key] = RepositoryPin(
            key=key,
            package=repository.package,
            path=str(repository.path),
            commit=_git(repository.path, "rev-parse", "HEAD") if present else None,
            branch=(
                _git(repository.path, "rev-parse", "--abbrev-ref", "HEAD")
                if present
                else None
            ),
            dirty=(
                bool(_git(repository.path, "status", "--porcelain"))
                if present and _git(repository.path, "rev-parse", "HEAD")
                else None
            ),
            python=str(repository.interpreter),
        )

    contract_locks = {
        "producer": _digest_or_none(config.producer_contract_lock),
        "consumer": _digest_or_none(config.consumer_contract_lock),
        "consumer_upstream": _digest_or_none(config.consumer_upstream_lock),
    }
    producer_root = config.repository("producer").path
    interface_scripts = {
        name: _digest_or_none(producer_root / relative)
        for name, relative in INTERFACE_SCRIPTS.items()
    }

    tools: dict[str, Mapping[str, Any]] = {}
    for key, tool in config.tools.items():
        tools[key] = {
            "repository": tool.repository,
            "revision": tool.revision,
            "interpreter": str(tool.interpreter) if tool.interpreter else None,
        }

    stamp = captured_at or (now or datetime.now(UTC)).isoformat()
    return ProjectPins(
        schema_version=PINS_SCHEMA_VERSION,
        captured_at=stamp,
        python_floor=config.python_floor,
        repositories=repositories,
        contract_locks=contract_locks,
        interface_scripts=interface_scripts,
        tools=tools,
    )


def _digest_or_none(path: Path | None) -> str | None:
    if path is None or not path.is_file():
        return None
    return sha256_file(path)


def write_pins(pins: ProjectPins, path: Path) -> Path:
    """Write the pin document atomically."""

    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(pins.to_json(), encoding="utf-8")
    temporary.replace(path)
    return path


def read_pins(path: Path) -> ProjectPins:
    """Read a pin document written by :func:`write_pins`."""

    path = Path(path)
    if not path.is_file():
        raise PinError(f"pin document not found: {path}")
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise PinError(f"pin document is not valid JSON: {exc}") from exc
    if not isinstance(document, dict):
        raise PinError("pin document must be a JSON object")
    if document.get("schema_version") != PINS_SCHEMA_VERSION:
        raise PinError(
            f"unsupported pin schema version: {document.get('schema_version')!r}"
        )
    repositories = {
        key: RepositoryPin(
            key=key,
            package=value.get("package", ""),
            path=value.get("path", ""),
            commit=value.get("commit"),
            branch=value.get("branch"),
            dirty=value.get("dirty"),
            python=value.get("python", ""),
        )
        for key, value in (document.get("repositories") or {}).items()
    }
    return ProjectPins(
        schema_version=PINS_SCHEMA_VERSION,
        captured_at=str(document.get("captured_at", "")),
        python_floor=str(document.get("python_floor", "")),
        repositories=repositories,
        contract_locks=document.get("contract_locks") or {},
        interface_scripts=document.get("interface_scripts") or {},
        tools=document.get("tools") or {},
    )


def verify_pins(pins: ProjectPins, config: ProjectsConfig) -> tuple[str, ...]:
    """Compare recorded pins against the live checkouts.

    Returns human-readable problems, empty when everything still matches. A
    missing checkout, a moved commit, or a changed contract or script digest
    is a problem. A dirty worktree is reported too, because a campaign pin
    names bytes, not a commit, when uncommitted work is present.
    """

    problems: list[str] = []
    current = capture_pins(config)

    for key, recorded in pins.repositories.items():
        live = current.repositories.get(key)
        if live is None:
            problems.append(f"repository '{key}' is no longer configured")
            continue
        if not recorded.resolved:
            problems.append(f"repository '{key}' had no commit when pinned")
            continue
        if live.commit != recorded.commit:
            problems.append(
                f"repository '{key}' moved: pinned {recorded.commit}, now {live.commit}"
            )
        if recorded.dirty:
            problems.append(f"repository '{key}' was dirty when pinned")

    for name, recorded_digest in pins.contract_locks.items():
        live_digest = current.contract_locks.get(name)
        if recorded_digest != live_digest:
            problems.append(
                f"contract lock '{name}' changed: pinned {recorded_digest}, "
                f"now {live_digest}"
            )

    for name, recorded_digest in pins.interface_scripts.items():
        live_digest = current.interface_scripts.get(name)
        if recorded_digest != live_digest:
            problems.append(
                f"interface script '{name}' changed: pinned {recorded_digest}, "
                f"now {live_digest}"
            )

    return tuple(problems)


def validate_pin_paths(pins: ProjectPins, required: Iterable[str]) -> tuple[str, ...]:
    """Check that named repositories resolve to a commit in a pin document."""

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
    "INTERFACE_SCRIPTS",
    "PINS_SCHEMA_VERSION",
    "PinError",
    "ProjectPins",
    "RepositoryPin",
    "capture_pins",
    "ensure_resolvable",
    "read_pins",
    "sha256_file",
    "validate_pin_paths",
    "verify_pins",
    "write_pins",
]
