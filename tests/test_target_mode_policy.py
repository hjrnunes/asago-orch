"""Which runs may use the twin mode, and which saved runs a run may reuse."""

from __future__ import annotations

import pytest

from asago_orch.config import ConfigError
from asago_orch.run.target_mode_policy import (
    check_reuse_source,
    check_twin_range,
)

STAGES = ("discover", "generate", "author", "adapt", "execute", "score")


def _range(**options):
    values = {"from_stage": "adapt", "to_stage": None, "reuse": "src"}
    values.update(options)
    return check_twin_range(STAGES, **values)


# --- the range of a twin run ----------------------------------------------


def test_a_twin_run_may_start_at_adapt_and_stops_at_execute_by_default() -> None:
    assert _range() == "execute"


def test_a_twin_run_may_start_at_execute() -> None:
    assert _range(from_stage="execute") == "execute"


@pytest.mark.parametrize("to_stage", ["adapt", "execute"])
def test_a_twin_run_may_name_a_last_stage_up_to_execute(to_stage: str) -> None:
    assert _range(to_stage=to_stage) == to_stage


def test_a_twin_run_needs_a_first_stage() -> None:
    with pytest.raises(
        ConfigError,
        match=r"--target-mode twin requires --from adapt or --from execute",
    ):
        _range(from_stage=None)


@pytest.mark.parametrize("from_stage", ["discover", "generate", "author"])
def test_a_twin_run_may_not_start_before_adapt(from_stage: str) -> None:
    with pytest.raises(
        ConfigError,
        match=rf"--target-mode twin cannot start at '{from_stage}'; "
        r"start at adapt or execute",
    ):
        _range(from_stage=from_stage)


def test_a_twin_run_may_not_start_after_execute() -> None:
    with pytest.raises(ConfigError, match="cannot start at 'score'"):
        _range(from_stage="score")


@pytest.mark.parametrize("reuse", [None, ""])
def test_a_twin_run_needs_a_saved_run_to_reuse(reuse: str | None) -> None:
    with pytest.raises(
        ConfigError,
        match="--target-mode twin requires --reuse: it runs the packages of a saved",
    ):
        _range(reuse=reuse)


def test_a_twin_run_may_not_go_past_execute() -> None:
    with pytest.raises(
        ConfigError,
        match="--target-mode twin stops at execute; --to score is refused",
    ):
        _range(to_stage="score")


def test_a_configuration_without_an_adapt_stage_starts_at_execute() -> None:
    stages = ("discover", "generate", "author", "execute", "score")

    assert check_twin_range(stages, "execute", None, "src") == "execute"
    with pytest.raises(ConfigError, match="cannot start at 'author'; start at execute"):
        check_twin_range(stages, "author", None, "src")


def test_a_configuration_without_an_execute_stage_has_no_twin_run() -> None:
    with pytest.raises(ConfigError, match="needs the execute stage"):
        check_twin_range(("probe",), "probe", None, "src")


# --- which saved run a run may reuse --------------------------------------


def _source(run_mode: str, source_mode: str, from_stage: str | None):
    return check_reuse_source(
        STAGES,
        run_mode=run_mode,
        source_mode=source_mode,
        source_id="twin-1",
        from_stage=from_stage,
    )


def test_a_safe_run_may_not_reuse_the_execute_output_of_a_twin_run() -> None:
    with pytest.raises(
        ConfigError,
        match="cannot reuse run 'twin-1': its target mode is 'twin' and this run's is "
        "'safe'; its execute output is not input to a safe run",
    ):
        _source("safe", "twin", "score")


def test_a_twin_run_may_not_reuse_the_execute_output_of_a_safe_run() -> None:
    with pytest.raises(ConfigError, match="its target mode is 'safe'"):
        _source("twin", "safe", "score")


@pytest.mark.parametrize(
    "from_stage", ["discover", "generate", "author", "adapt", "execute"]
)
def test_a_run_may_reuse_stages_before_execute_whatever_the_source_mode(
    from_stage: str,
) -> None:
    _source("safe", "twin", from_stage)
    _source("twin", "safe", from_stage)


@pytest.mark.parametrize("mode", ["safe", "twin"])
def test_a_run_may_reuse_a_source_of_its_own_mode(mode: str) -> None:
    _source(mode, mode, "score")


def test_no_reuse_has_no_source_to_check() -> None:
    check_reuse_source(
        STAGES,
        run_mode="safe",
        source_mode="twin",
        source_id=None,
        from_stage=None,
    )
