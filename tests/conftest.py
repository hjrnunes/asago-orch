"""Shared pytest setup.

This file must exist: pytest's rootdir-based import mode puts ``tests/`` on
``sys.path`` because of it, which lets the test modules import the shared
builders (``artifact_package_builder``, ``run_record_builder``).
"""

import pytest


@pytest.fixture(autouse=True)
def no_judge_retry_delay(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the judge's retry after a transport error from sleeping in tests."""

    from asago_orch.qualification import judge_transport

    monkeypatch.setattr(judge_transport, "RETRY_DELAY_SECONDS", 0.0)
