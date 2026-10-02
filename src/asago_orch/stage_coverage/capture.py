"""Run subprocess stages under coverage.py and describe the capture.

A covered stage still runs the component's own console script. orch starts the
component's interpreter on ``worker.py``, which starts coverage and then runs
that script in the same process, so coverage measures the component's
installed package with the dependencies of its own environment.
"""

from __future__ import annotations

import json
import os
import subprocess
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from asago_orch.config import ConfigError, ProjectsConfig, Stage

COVERAGE_DIRNAME = "coverage"
TOOL_DIR_ENV = "ASAGO_ORCH_COVERAGE_TOOLS"
WORKER_PATH = Path(__file__).with_name("worker.py")
PROBE_TIMEOUT_S = 60.0


def default_tool_dir(config: ProjectsConfig) -> Path:
    """Return the directory that holds coverage.py for interpreters without it."""

    override = os.environ.get(TOOL_DIR_ENV)
    if override:
        return Path(override).expanduser()
    return config.source.parent.parent / ".runtime" / "coverage"


def eligible_stage_ids(config: ProjectsConfig, stage_ids: Iterable[str]) -> list[str]:
    """Return the selected stages that run a component's code in a subprocess."""

    return [
        stage_id
        for stage_id in stage_ids
        if config.stage(stage_id).mode == "subprocess"
        and config.stage(stage_id).owner in config.repositories
        and config.stage(stage_id).owner != "orch"
    ]


@dataclass(frozen=True)
class ComponentProbe:
    """What a component's interpreter reported about coverage and its package."""

    owner: str
    package: str
    interpreter: str
    python: str
    coverage_version: str
    c_tracer: bool
    package_dir: str


@dataclass(frozen=True)
class StageCoverage:
    """The stages orch runs under coverage, with their probed environments."""

    probes: Mapping[str, ComponentProbe]
    tool_dir: Path | None = None
    worker: Path = field(default=WORKER_PATH)

    def covers(self, stage_id: str) -> bool:
        return stage_id in self.probes

    def argv(
        self,
        stage_id: str,
        argv: Sequence[str],
        data_dir: Path,
    ) -> tuple[str, ...]:
        """Return the command that runs ``argv`` under the coverage worker.

        ``data_dir`` is resolved here because the worker runs in the
        component checkout, not in orch's working directory.
        """

        probe = self.probes[stage_id]
        return (
            probe.interpreter,
            str(self.worker),
            "measure",
            "--package",
            probe.package,
            "--data-dir",
            str(Path(data_dir).resolve()),
            "--tool-dir",
            str(self.tool_dir) if self.tool_dir is not None else "",
            "--",
            *argv,
        )

    def document(self, stage_id: str, owner_state: Mapping[str, Any]) -> dict[str, Any]:
        """Return the ``coverage`` block recorded in ``stage.json``."""

        probe = self.probes[stage_id]
        return {
            "enabled": True,
            "data_dir": COVERAGE_DIRNAME,
            "package": probe.package,
            "owner": probe.owner,
            "interpreter": probe.interpreter,
            "python": probe.python,
            "coverage_version": probe.coverage_version,
            "c_tracer": probe.c_tracer,
            "package_dir": probe.package_dir,
            "owner_state": dict(owner_state),
        }


def package_name(distribution: str) -> str:
    """Return the import name for a distribution name."""

    return distribution.replace("-", "_").replace(".", "_").lower()


def _check_entry_point(config: ProjectsConfig, stage: Stage) -> None:
    repository = config.repository(stage.owner)
    entry = Path(stage.resolve_value(stage.argv[0], config))
    if entry.parent.resolve() != repository.interpreter.parent.resolve():
        raise ConfigError(
            f"stage '{stage.id}' cannot run under coverage: its command "
            f"{entry} is not a console script of {repository.interpreter.parent}"
        )
    if not entry.is_file():
        raise ConfigError(f"stage '{stage.id}' command does not exist: {entry}")


def _probe(
    config: ProjectsConfig,
    owner: str,
    tool_dir: Path | None,
) -> ComponentProbe:
    repository = config.repository(owner).require()
    package = package_name(repository.package)
    try:
        completed = subprocess.run(
            [
                repository.python,
                str(WORKER_PATH),
                "probe",
                "--package",
                package,
                "--tool-dir",
                str(tool_dir) if tool_dir is not None else "",
            ],
            cwd=repository.path,
            capture_output=True,
            text=True,
            timeout=PROBE_TIMEOUT_S,
            check=False,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise ConfigError(f"cannot probe coverage for '{owner}': {exc}") from exc
    if completed.returncode != 0:
        reason = (completed.stderr.strip().splitlines() or ["no output"])[-1]
        raise ConfigError(f"coverage is unavailable for '{owner}': {reason}")
    try:
        document = json.loads(completed.stdout.strip().splitlines()[-1])
        return ComponentProbe(
            owner=owner,
            package=package,
            interpreter=repository.python,
            python=str(document["python"]),
            coverage_version=str(document["coverage_version"]),
            c_tracer=bool(document["c_tracer"]),
            package_dir=str(document["package_dir"]),
        )
    except (IndexError, KeyError, ValueError) as exc:
        raise ConfigError(f"coverage probe for '{owner}' was unreadable") from exc


def prepare(
    config: ProjectsConfig,
    stage_ids: Iterable[str],
    *,
    tool_dir: Path | None = None,
) -> StageCoverage:
    """Check that every selected component stage can run under coverage.

    Raises ``ConfigError`` before a run starts, so a run never silently
    proceeds without the coverage the operator asked for.
    """

    covered = eligible_stage_ids(config, stage_ids)
    if not covered:
        raise ConfigError(
            "--coverage found no component subprocess stage in the selected range"
        )
    probes: dict[str, ComponentProbe] = {}
    by_owner: dict[str, ComponentProbe] = {}
    for stage_id in covered:
        stage = config.stage(stage_id)
        _check_entry_point(config, stage)
        if stage.owner not in by_owner:
            by_owner[stage.owner] = _probe(config, stage.owner, tool_dir)
        probes[stage_id] = by_owner[stage.owner]
    return StageCoverage(probes=probes, tool_dir=tool_dir)
