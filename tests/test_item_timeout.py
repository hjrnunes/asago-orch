"""Adapt and execute share one ``item_timeout_s`` parser."""

from __future__ import annotations

from typing import Any

import pytest

from asago_orch.config import ConfigError
from asago_orch.run import adapt, execute
from asago_orch.run.discover import _item_timeout

STAGES = [
    ("adapt", adapt.DEFAULT_ITEM_TIMEOUT_S),
    ("execute", execute.DEFAULT_ITEM_TIMEOUT_S),
]


def test_each_stage_keeps_its_own_default() -> None:
    assert adapt.DEFAULT_ITEM_TIMEOUT_S == 120.0
    assert execute.DEFAULT_ITEM_TIMEOUT_S == 1800.0


@pytest.mark.parametrize(("stage", "default"), STAGES)
def test_an_absent_setting_returns_the_stage_default(
    stage: str, default: float
) -> None:
    timeout = _item_timeout({}, stage, default)

    assert timeout == default
    assert type(timeout) is float


@pytest.mark.parametrize(("stage", "default"), STAGES)
@pytest.mark.parametrize(("value", "expected"), [(7, 7.0), (0.5, 0.5), (1800, 1800.0)])
def test_a_positive_number_returns_a_float(
    stage: str, default: float, value: Any, expected: float
) -> None:
    timeout = _item_timeout({"item_timeout_s": value}, stage, default)

    assert timeout == expected
    assert type(timeout) is float


@pytest.mark.parametrize(("stage", "default"), STAGES)
@pytest.mark.parametrize("value", [True, False, 0, 0.0, -1, -0.5, "30", None, [30]])
def test_a_non_positive_or_non_numeric_setting_names_its_stage(
    stage: str, default: float, value: Any
) -> None:
    with pytest.raises(ConfigError) as caught:
        _item_timeout({"item_timeout_s": value}, stage, default)

    assert str(caught.value) == f"{stage} item_timeout_s must be a positive number"
