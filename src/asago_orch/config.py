"""Typed loader for ``config/projects.yaml``.

The configuration records locations and command lines. This module resolves
them and refuses to guess: a missing repository, a missing interpreter, or an
unknown stage is a hard error, because a run that cannot resolve its
inputs must not start.
"""

from __future__ import annotations

import os
import re
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

CONFIG_FILENAME = "projects.yaml"
LOCAL_CONFIG_FILENAME = "projects.local.yaml"

STAGE_MODES = frozenset({"in_process", "subprocess"})

_PLACEHOLDER = re.compile(r"\{([a-z_]+)(?::([A-Za-z0-9_.-]+))?\}")


class ConfigError(ValueError):
    """A configuration document is missing, malformed, or unresolvable."""


@dataclass(frozen=True)
class Repository:
    """One orchestrated project and the interpreter that runs its commands."""

    key: str
    package: str
    path: Path
    interpreter: Path
    extras: tuple[str, ...] = ()

    @property
    def python(self) -> str:
        return str(self.interpreter)

    def exists(self) -> bool:
        return self.path.is_dir() and self.interpreter.is_file()

    def require(self) -> Repository:
        """Return self, or raise if the checkout or interpreter is absent."""

        problems = []
        if not self.path.is_dir():
            problems.append(f"path does not exist: {self.path}")
        if not self.interpreter.is_file():
            problems.append(
                f"interpreter does not exist: {self.interpreter} "
                f"(run 'uv sync' in {self.path})"
            )
        if problems:
            raise ConfigError(f"repository '{self.key}': " + "; ".join(problems))
        return self


@dataclass(frozen=True)
class Tool:
    """A dependency that is not one of the orchestrated repositories."""

    key: str
    repository: str
    revision: str
    interpreter: Path | None = None
    note: str = ""
    interpreter_env: str | None = None

    def require(self) -> Path:
        if self.interpreter is None or not self.interpreter.is_file():
            hint = (
                f"set {self.interpreter_env}"
                if self.interpreter_env
                else "declare interpreter_env in the configuration"
            )
            raise ConfigError(f"tool '{self.key}': interpreter not configured ({hint})")
        return self.interpreter


@dataclass(frozen=True)
class Stage:
    """One step in the run pipeline."""

    id: str
    owner: str
    mode: str
    argv: tuple[str, ...]
    reads: tuple[str, ...] = ()
    summary: str = ""
    interpreter: str | None = None

    def resolve_argv(
        self,
        config: ProjectsConfig,
        output_dir: Path | str | None = None,
        input_dirs: Mapping[str, Path | str] | None = None,
    ) -> tuple[str, ...]:
        """Substitute configured interpreter, repository, and output paths.

        Rendering fails loudly on an unknown placeholder, so a typo in the
        configuration cannot silently produce a command that runs the wrong
        interpreter or an empty path.
        """

        return tuple(
            self.resolve_value(
                part,
                config,
                output_dir=output_dir,
                input_dirs=input_dirs,
            )
            for part in self.argv
        )

    def resolve_value(
        self,
        value: str,
        config: ProjectsConfig,
        *,
        output_dir: Path | str | None = None,
        input_dirs: Mapping[str, Path | str] | None = None,
    ) -> str:
        """Resolve placeholders in one configured or caller-supplied argument."""

        def replace(match: re.Match[str]) -> str:
            kind, key = match.group(1), match.group(2)
            if kind == "output_dir" and key is None:
                if output_dir is None:
                    raise ConfigError(
                        f"stage '{self.id}': output_dir placeholder requires a run"
                    )
                return str(Path(output_dir).resolve())
            if kind == "input":
                if key is None:
                    raise ConfigError(
                        f"stage '{self.id}': placeholder '{match.group(0)}' "
                        "requires a stage id"
                    )
                if key not in self.reads:
                    raise ConfigError(
                        f"stage '{self.id}': input '{key}' is not listed in reads"
                    )
                if input_dirs is None or key not in input_dirs:
                    raise ConfigError(
                        f"stage '{self.id}': input '{key}' requires a run"
                    )
                return str(Path(input_dirs[key]).resolve())
            if kind == "gold":
                if self.id != "score":
                    raise ConfigError(
                        f"stage '{self.id}': gold placeholder is only allowed "
                        "on the score stage"
                    )
                return str(config.gold_dir)
            if kind == "python":
                if key is None:
                    raise ConfigError(
                        f"stage '{self.id}': placeholder '{match.group(0)}' "
                        "requires a key"
                    )
                return config.interpreter_for(key)
            if kind == "repo":
                if key is None:
                    raise ConfigError(
                        f"stage '{self.id}': placeholder '{match.group(0)}' "
                        "requires a key"
                    )
                return str(config.repository(key).path)
            if kind == "bin":
                if key is None:
                    raise ConfigError(
                        f"stage '{self.id}': placeholder '{match.group(0)}' "
                        "requires a repository key"
                    )
                return str(config.repository(key).interpreter.parent.resolve())
            raise ConfigError(
                f"stage '{self.id}': unknown placeholder {match.group(0)!r}"
            )

        return _PLACEHOLDER.sub(replace, value)


@dataclass(frozen=True)
class ProjectsConfig:
    """The resolved contents of a ``projects.yaml`` document."""

    version: int
    python_floor: str
    repositories: Mapping[str, Repository]
    tools: Mapping[str, Tool]
    stages: tuple[Stage, ...]
    producer_contract_lock: Path | None
    consumer_contract_lock: Path | None
    consumer_upstream_lock: Path | None
    gold_dir: Path
    source: Path

    def repository(self, key: str) -> Repository:
        try:
            return self.repositories[key]
        except KeyError:
            known = ", ".join(sorted(self.repositories))
            raise ConfigError(f"unknown repository '{key}' (known: {known})") from None

    def stage(self, stage_id: str) -> Stage:
        for stage in self.stages:
            if stage.id == stage_id:
                return stage
        known = ", ".join(stage.id for stage in self.stages)
        raise ConfigError(f"unknown stage '{stage_id}' (known: {known})")

    def has_stage(self, stage_id: str) -> bool:
        return any(stage.id == stage_id for stage in self.stages)

    def interpreter_for(self, key: str) -> str:
        """Resolve a ``{python:key}`` placeholder for a repository or a tool."""

        if key in self.repositories:
            return self.repository(key).python
        if key in self.tools:
            return str(self.tools[key].require())
        known = ", ".join(sorted({*self.repositories, *self.tools}))
        raise ConfigError(f"unknown interpreter '{key}' (known: {known})")

    def require_repositories(self, keys: Iterable[str]) -> tuple[Repository, ...]:
        return tuple(self.repository(key).require() for key in keys)


def _as_mapping(value: Any, where: str) -> dict[str, Any]:
    if not isinstance(value, dict):
        raise ConfigError(f"{where} must be a mapping")
    return value


def _resolve_path(raw: Any, base: Path, where: str) -> Path:
    if not isinstance(raw, str) or not raw:
        raise ConfigError(f"{where} must be a non-empty string")
    return (base / raw).resolve()


def load_config(path: Path | str | None = None) -> ProjectsConfig:
    """Load and resolve a projects configuration document.

    With no argument, loads ``config/projects.yaml`` beside the package's
    repository root, then applies an optional ``projects.local.yaml`` overlay
    and per-machine environment overrides.
    """

    config_path = Path(path) if path is not None else default_config_path()
    if not config_path.is_file():
        raise ConfigError(f"configuration not found: {config_path}")

    base = config_path.parent.parent.resolve()
    document = _as_mapping(
        yaml.safe_load(config_path.read_text(encoding="utf-8")),
        str(config_path),
    )

    overlay_path = config_path.parent / LOCAL_CONFIG_FILENAME
    if path is None and overlay_path.is_file():
        overlay = _as_mapping(
            yaml.safe_load(overlay_path.read_text(encoding="utf-8")) or {},
            str(overlay_path),
        )
        document = _deep_merge(document, overlay)

    version = document.get("version")
    if version != 1:
        raise ConfigError(f"unsupported configuration version: {version!r}")

    repositories = _load_repositories(
        _as_mapping(document.get("repositories"), "repositories"), base
    )
    tools = _load_tools(_as_mapping(document.get("tools", {}), "tools"), base)
    stages = _load_stages(document.get("stages"))
    gold_dir = _resolve_path(
        document.get("gold_dir", document.get("gold", "data/gold")),
        base,
        "gold_dir",
    )

    contract = _as_mapping(document.get("contract", {}), "contract")
    producer_lock = _repo_relative(
        contract.get("producer_lock"), repositories, "producer"
    )
    consumer_lock = _repo_relative(
        contract.get("consumer_lock"), repositories, "consumer"
    )
    upstream_lock = _repo_relative(
        contract.get("consumer_upstream_lock"), repositories, "consumer"
    )

    return ProjectsConfig(
        version=version,
        python_floor=str(document.get("python_floor", "")),
        repositories=repositories,
        tools=tools,
        stages=stages,
        producer_contract_lock=producer_lock,
        consumer_contract_lock=consumer_lock,
        consumer_upstream_lock=upstream_lock,
        gold_dir=gold_dir,
        source=config_path,
    )


def _repo_relative(
    raw: Any, repositories: Mapping[str, Repository], key: str
) -> Path | None:
    """Resolve a path that is relative to one repository's root."""

    if raw is None:
        return None
    if not isinstance(raw, str) or not raw:
        raise ConfigError(f"contract.{key} path must be a non-empty string")
    return repositories[key].path / raw


def default_config_path() -> Path:
    """The configuration shipped with this checkout."""

    return Path(__file__).resolve().parents[2] / "config" / CONFIG_FILENAME


def _deep_merge(base: dict[str, Any], overlay: dict[str, Any]) -> dict[str, Any]:
    merged = dict(base)
    for key, value in overlay.items():
        if isinstance(value, dict) and isinstance(merged.get(key), dict):
            merged[key] = _deep_merge(merged[key], value)
        else:
            merged[key] = value
    return merged


def _load_repositories(raw: Mapping[str, Any], base: Path) -> dict[str, Repository]:
    repositories: dict[str, Repository] = {}
    for key, value in raw.items():
        entry = _as_mapping(value, f"repositories.{key}")
        where = f"repositories.{key}"
        override = entry.get("path_env")
        raw_path = entry.get("path")
        if isinstance(override, str) and os.environ.get(override):
            raw_path = os.environ[override]
        path = _resolve_path(raw_path, base, f"{where}.path")
        python = path / str(entry.get("interpreter") or ".venv/bin/python")
        extras = entry.get("extras") or ()
        if not isinstance(extras, (list, tuple)) or any(
            not isinstance(item, str) for item in extras
        ):
            raise ConfigError(f"{where}.extras must be a list of strings")
        repositories[key] = Repository(
            key=key,
            package=str(entry.get("package") or key),
            path=path,
            interpreter=python,
            extras=tuple(extras),
        )
    if "producer" not in repositories or "consumer" not in repositories:
        raise ConfigError("repositories must define 'producer' and 'consumer'")
    if "target" not in repositories:
        raise ConfigError("repositories must define 'target'")
    return repositories


def _load_tools(raw: Mapping[str, Any], base: Path) -> dict[str, Tool]:
    tools: dict[str, Tool] = {}
    for key, value in raw.items():
        entry = _as_mapping(value, f"tools.{key}")
        env_name = entry.get("interpreter_env")
        interpreter_value = (
            os.environ.get(env_name) if isinstance(env_name, str) else None
        )
        interpreter = (
            Path(interpreter_value).expanduser().resolve()
            if interpreter_value
            else None
        )
        tools[key] = Tool(
            key=key,
            repository=str(entry.get("repository", "")),
            revision=str(entry.get("revision", "")),
            interpreter=interpreter,
            note=str(entry.get("note", "")),
            interpreter_env=env_name if isinstance(env_name, str) else None,
        )
    return tools


def _load_stages(raw: Any) -> tuple[Stage, ...]:
    if not isinstance(raw, list) or not raw:
        raise ConfigError("stages must be a non-empty list")
    stages: list[Stage] = []
    seen: set[str] = set()
    for index, value in enumerate(raw):
        entry = _as_mapping(value, f"stages[{index}]")
        where = f"stages[{index}]"
        stage_id = entry.get("id")
        if not isinstance(stage_id, str) or not stage_id:
            raise ConfigError(f"{where}.id must be a non-empty string")
        if stage_id in seen:
            raise ConfigError(f"duplicate stage id: {stage_id}")
        mode = entry.get("mode")
        if mode not in STAGE_MODES:
            known = ", ".join(sorted(STAGE_MODES))
            raise ConfigError(f"{where}.mode must be one of {known}, got {mode!r}")
        argv = entry.get("argv") or []
        if not isinstance(argv, (list, tuple)) or any(
            not isinstance(item, str) for item in argv
        ):
            raise ConfigError(f"{where}.argv must be a list of strings")
        if mode == "subprocess" and not argv:
            raise ConfigError(f"{where}.argv is required for mode '{mode}'")
        raw_reads = entry.get("reads", [])
        if not isinstance(raw_reads, (list, tuple)) or any(
            not isinstance(item, str) or not item for item in raw_reads
        ):
            raise ConfigError(f"{where}.reads must be a list of stage ids")
        reads = tuple(raw_reads)
        if len(reads) != len(set(reads)):
            raise ConfigError(f"{where}.reads must not contain duplicates")
        unknown_reads = [read for read in reads if read not in seen]
        if unknown_reads:
            raise ConfigError(
                f"{where}.reads must name earlier stages; unknown or later: "
                + ", ".join(unknown_reads)
            )
        if stage_id != "score" and any("{gold}" in part for part in argv):
            raise ConfigError(
                f"{where}.gold placeholder is only allowed on the score stage"
            )
        for part in argv:
            for match in _PLACEHOLDER.finditer(part):
                if match.group(1) == "input" and match.group(2) not in reads:
                    raise ConfigError(
                        f"{where}.input placeholder must name a stage in reads"
                    )
        stages.append(
            Stage(
                id=stage_id,
                owner=str(entry.get("owner", "")),
                mode=mode,
                argv=tuple(argv),
                reads=reads,
                summary=str(entry.get("summary", "")),
                interpreter=entry.get("interpreter"),
            )
        )
        seen.add(stage_id)
    return tuple(stages)


__all__ = [
    "CONFIG_FILENAME",
    "LOCAL_CONFIG_FILENAME",
    "ConfigError",
    "ProjectsConfig",
    "Repository",
    "STAGE_MODES",
    "Stage",
    "Tool",
    "default_config_path",
    "load_config",
]
