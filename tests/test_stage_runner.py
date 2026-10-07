"""Tests for the value types an in-process stage uses to report its ending."""

from __future__ import annotations

import dataclasses
import signal

import pytest

from asago_orch.config import ConfigError
from asago_orch.run.interrupt import StageInterrupted
from asago_orch.run.stage_runner import (
    Failure,
    StageDefaults,
    StageFailure,
    StageResult,
    StageRunner,
    failure_from_exception,
)


def test_a_stage_result_defaults_to_nothing_recorded() -> None:
    result = StageResult()

    assert result.items == ()
    assert result.subprocesses == ()
    assert result.failure is None


def test_a_stage_result_cannot_be_changed_after_it_is_made() -> None:
    result = StageResult(items=({"id": "A"},))

    with pytest.raises(dataclasses.FrozenInstanceError):
        result.items = ()  # type: ignore[misc]


def test_a_failure_defaults_to_no_extra_fields_and_no_signature() -> None:
    failure = Failure("capture", "capture exited with code 4")

    assert failure.fields == {}
    assert failure.signature is None


def test_a_stage_failure_carries_the_result_and_names_the_failure() -> None:
    result = StageResult(
        items=({"id": "A"},), failure=Failure("item_failures", "item A failed")
    )

    error = StageFailure(result)

    assert error.result is result
    assert error.interrupted is None
    assert str(error) == "item A failed"


def test_a_stage_failure_can_carry_an_interruption() -> None:
    interrupted = StageInterrupted(signal.SIGTERM)

    error = StageFailure(StageResult(items=({"id": "A"},)), interrupted=interrupted)

    assert error.interrupted is interrupted
    assert error.result.failure is None
    assert str(error) == "interrupted by SIGTERM"


def test_a_stage_failure_needs_a_failure_or_an_interruption() -> None:
    with pytest.raises(ValueError, match="failure or an interruption"):
        StageFailure(StageResult(items=({"id": "A"},)))


class _Quiet(StageDefaults):
    def run(self, stage, ledger) -> StageResult:
        return StageResult()


def test_a_stage_that_only_runs_satisfies_the_protocol_through_the_defaults() -> None:
    quiet = _Quiet()

    assert isinstance(quiet, StageRunner)
    assert quiet.fingerprint_repositories == ()
    assert quiet.plan_note == ""
    assert quiet.plan(None, None) is None
    assert quiet.fingerprint_inputs(None) is None
    assert quiet.fingerprint_profiles(None) == {}
    assert quiet.reuse_output(None) is None


def test_an_object_without_the_hooks_does_not_satisfy_the_protocol() -> None:
    assert not isinstance(lambda stage, ledger: None, StageRunner)


@pytest.mark.parametrize(
    ("error", "kind", "detail"),
    [
        (ConfigError("no target"), "config", "no target"),
        (RuntimeError("boom"), "exception", "RuntimeError: boom"),
        (KeyError("k"), "exception", "KeyError: 'k'"),
    ],
)
def test_an_unexpected_exception_becomes_a_typed_failure(
    error: Exception, kind: str, detail: str
) -> None:
    assert failure_from_exception(error) == Failure(kind, detail)
