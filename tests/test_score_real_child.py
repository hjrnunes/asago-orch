"""Run score's real probe child in the consumer's interpreter, with no Garak.

No fakes: the child is the real ``asago_orch.qualification.oracle_test_detector``
started the way score starts it (the consumer's interpreter, ``PYTHONPATH`` at
orch's ``src``). The preflight names both evaluators the child imports.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from asago_orch.config import ConfigError, load_config
from asago_orch.score.consumer_preflight import EVALUATORS, preflight

ORCH = Path(__file__).resolve().parents[1]


@pytest.fixture
def consumer_python() -> Path:
    """Return the consumer interpreter; skip only when the checkout is absent.

    A checkout that exists but cannot import the evaluators fails the test.
    """

    try:
        consumer = load_config().repository("consumer")
    except ConfigError as exc:
        pytest.skip(f"the consumer checkout is not configured: {exc}")
    if not consumer.exists():
        pytest.skip(f"no consumer checkout or interpreter: {consumer.interpreter}")
    try:
        preflight(consumer.interpreter, ORCH)
    except ConfigError as exc:
        pytest.fail(f"the consumer interpreter cannot import the evaluators: {exc}")
    return consumer.interpreter


def test_the_consumer_interpreter_names_both_evaluators(consumer_python: Path) -> None:
    assert set(preflight(consumer_python, ORCH)) == set(EVALUATORS)
