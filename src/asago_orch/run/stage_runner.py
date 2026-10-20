"""The contract between the run loop and an in-process stage.

A stage runner reports how it ended by returning a ``StageResult`` or raising
a ``StageFailure`` that carries one. The run loop reads nothing back from the
run record and probes no optional hooks: every stage declares each hook, or
inherits the ``StageDefaults`` that declare nothing.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING, Any, Protocol, runtime_checkable

from asago_orch.config import ConfigError, Stage
from asago_orch.run.interrupt import StageInterrupted

if TYPE_CHECKING:
    from asago_orch.run.record import ObservationSet, RunRecord


@dataclass(frozen=True)
class Failure:
    """A typed stage failure.

    ``fields`` are added to the recorded failure; ``signature`` is the
    loop-guard signature, or ``None`` to let the run loop derive one.
    """

    kind: str
    detail: str
    fields: Mapping[str, Any] = field(default_factory=dict)
    signature: Mapping[str, Any] | None = None


@dataclass(frozen=True)
class StageResult:
    """What a stage run leaves in its record.

    ``observations``, when set, replaces the run's observation set.
    ``warnings`` names problems that do not fail the stage.
    """

    items: tuple[Mapping[str, Any], ...] = ()
    subprocesses: tuple[Mapping[str, Any], ...] = ()
    failure: Failure | None = None
    observations: ObservationSet | None = None
    warnings: tuple[str, ...] = ()


class StageFailure(Exception):
    """A stage run that ended without succeeding, with what it had recorded.

    Raise it with a ``Failure`` for a typed failure, or with ``interrupted``
    when a signal stopped the stage; the run loop records the result, then
    re-raises the interruption.
    """

    def __init__(
        self,
        result: StageResult,
        *,
        interrupted: StageInterrupted | None = None,
    ) -> None:
        if result.failure is None and interrupted is None:
            raise ValueError("a stage failure needs a failure or an interruption")
        detail = (
            result.failure.detail
            if result.failure is not None
            else f"interrupted by {interrupted.signal_name}"  # type: ignore[union-attr]
        )
        super().__init__(detail)
        self.result = result
        self.interrupted = interrupted


def failure_from_exception(error: Exception) -> Failure:
    """Return the failure the run loop records for an unexpected exception."""

    if isinstance(error, ConfigError):
        return Failure("config", str(error))
    return Failure("exception", f"{type(error).__name__}: {error}")


@runtime_checkable
class StageRunner(Protocol):
    """An in-process stage the run loop plans, fingerprints, and runs."""

    # Repositories whose code the stage runs, besides its owner.
    fingerprint_repositories: tuple[str, ...]
    # A line the plan prints under the stage.
    plan_note: str

    def plan(self, stage: Stage, ledger: RunRecord) -> tuple[str, ...] | None:
        """Return the resolved commands, or ``None`` for the configured argv."""

    def fingerprint_inputs(self, stage: Stage) -> Mapping[str, Any] | None:
        """Return files read outside the run, or ``None`` for none."""

    def fingerprint_profiles(self, stage: Stage) -> Mapping[str, tuple[str, Path]]:
        """Return the model profiles resolved, by role, as (name, file)."""

    def reuse_output(self, stage: Stage) -> tuple[str, str] | None:
        """Return the (directory, glob) reused from a source run, or ``None``."""

    def run(self, stage: Stage, ledger: RunRecord) -> StageResult:
        """Run the stage; raise ``StageFailure`` when it does not succeed."""


class StageDefaults:
    """Declare no repositories, note, plan, inputs, profiles, or reuse."""

    fingerprint_repositories: tuple[str, ...] = ()
    plan_note: str = ""

    def plan(self, stage: Stage, ledger: RunRecord) -> tuple[str, ...] | None:
        return None

    def fingerprint_inputs(self, stage: Stage) -> Mapping[str, Any] | None:
        return None

    def fingerprint_profiles(self, stage: Stage) -> Mapping[str, tuple[str, Path]]:
        return {}

    def reuse_output(self, stage: Stage) -> tuple[str, str] | None:
        return None

    def reads_target(self, stage: Stage) -> bool:
        """Return whether the stage's output depends on the use case's target.

        ``--reuse`` copies such a stage only from a run of the same target.
        """

        return False


__all__ = [
    "Failure",
    "StageDefaults",
    "StageFailure",
    "StageResult",
    "StageRunner",
    "failure_from_exception",
]
