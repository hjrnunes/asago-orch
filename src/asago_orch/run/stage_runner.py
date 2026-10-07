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
    from asago_orch.run.record import RunRecord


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
    """What a stage run leaves in its record."""

    items: tuple[Mapping[str, Any], ...] = ()
    subprocesses: tuple[Mapping[str, Any], ...] = ()
    failure: Failure | None = None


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


class LegacyStage:
    """Run a stage that still reports through the run record and probed hooks.

    Each stage that moves onto the protocol drops out of this adapter; it
    goes away with the last one.
    """

    def __init__(self, function: Any) -> None:
        self.function = function

    @property
    def fingerprint_repositories(self) -> tuple[str, ...]:
        return getattr(self.function, "fingerprint_repositories", ())

    @property
    def plan_note(self) -> str:
        return getattr(self.function, "plan_note", None) or ""

    def plan(self, stage: Stage, ledger: RunRecord) -> tuple[str, ...] | None:
        planner = getattr(self.function, "plan_argv", None)
        return None if planner is None else tuple(planner(stage, ledger))

    def fingerprint_inputs(self, stage: Stage) -> Mapping[str, Any] | None:
        declared = getattr(self.function, "fingerprint_inputs", None)
        return declared(stage) if callable(declared) else None

    def fingerprint_profiles(self, stage: Stage) -> Mapping[str, tuple[str, Path]]:
        declared = getattr(self.function, "fingerprint_profiles", None)
        return declared(stage) if callable(declared) else {}

    def reuse_output(self, stage: Stage) -> tuple[str, str] | None:
        declared = getattr(self.function, "reuse_output", None)
        return declared(stage) if callable(declared) else None

    def run(self, stage: Stage, ledger: RunRecord) -> StageResult:
        from asago_orch.run.discover import DiscoveryError
        from asago_orch.run.execute import ExecuteError

        def recorded() -> Any:
            return ledger.stage(stage.id)

        try:
            self.function(stage, ledger)
        except StageInterrupted as exc:
            items = getattr(exc, "items", None) or recorded().items
            raise StageFailure(
                StageResult(
                    items=tuple(items), subprocesses=tuple(recorded().subprocesses)
                ),
                interrupted=exc,
            ) from exc
        except DiscoveryError as exc:
            subprocesses = list(recorded().subprocesses) or list(exc.subprocesses)
            raise StageFailure(
                StageResult(
                    subprocesses=tuple(subprocesses),
                    failure=Failure(exc.kind, str(exc)),
                )
            ) from exc
        except ExecuteError as exc:
            raise StageFailure(
                StageResult(
                    items=tuple(recorded().items),
                    failure=Failure(
                        exc.kind,
                        str(exc),
                        fields=exc.failure_fields(),
                        signature=exc.failure_signature(),
                    ),
                )
            ) from exc
        except Exception as exc:  # noqa: BLE001 - stage boundary
            raise StageFailure(
                StageResult(
                    subprocesses=tuple(recorded().subprocesses),
                    failure=failure_from_exception(exc),
                )
            ) from exc
        return StageResult(
            items=tuple(recorded().items),
            subprocesses=tuple(recorded().subprocesses),
        )


def as_stage_runner(entry: Any) -> StageRunner:
    """Return ``entry`` if it is a stage runner, else adapt a legacy function."""

    return entry if isinstance(entry, StageRunner) else LegacyStage(entry)


__all__ = [
    "Failure",
    "LegacyStage",
    "as_stage_runner",
    "StageDefaults",
    "StageFailure",
    "StageResult",
    "StageRunner",
    "failure_from_exception",
]
