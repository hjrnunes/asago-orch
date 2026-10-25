"""Which saved runs a run may reuse."""

from __future__ import annotations

import pytest

from asago_orch.config import ConfigError
from asago_orch.run.reuse_policy import check_reuse_twin_record

STAGES = ("discover", "generate", "author", "adapt", "execute", "score")


# --- runs recorded in the retired twin mode -------------------------------


def _legacy(source: dict[str, str], from_stage: str | None) -> None:
    check_reuse_twin_record(
        STAGES, source=source, source_id="twin-1", from_stage=from_stage
    )


def test_a_run_may_not_reuse_the_execute_output_of_a_twin_mode_run() -> None:
    with pytest.raises(
        ConfigError,
        match="cannot reuse run 'twin-1': it is a twin-mode run, whose execute "
        "output ran against another target than its record names",
    ):
        _legacy({"target_mode": "twin"}, "score")


@pytest.mark.parametrize(
    "from_stage", ["discover", "generate", "author", "adapt", "execute"]
)
def test_a_run_may_reuse_stages_before_execute_of_a_twin_mode_run(
    from_stage: str,
) -> None:
    _legacy({"target_mode": "twin"}, from_stage)


@pytest.mark.parametrize("source", [{}, {"target_mode": "safe"}])
def test_a_run_may_reuse_the_execute_output_of_any_other_run(
    source: dict[str, str],
) -> None:
    _legacy(source, "score")


def test_no_reuse_has_no_source_to_check() -> None:
    check_reuse_twin_record(
        STAGES, source={"target_mode": "twin"}, source_id=None, from_stage=None
    )
