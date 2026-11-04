"""Deprecated alias for :mod:`asago_orch.score.oracle_tests`, kept until M9 (D24).

``from asago_orch.score.probes import Probe`` gives you
:class:`~asago_orch.score.oracle_tests.OracleTest`, and ``ProbePlan`` gives you
:class:`~asago_orch.score.oracle_tests.OracleTestPlan`. Every other name here is
the moved module's. The request schema stays ``detector-probe-request-v1`` and
the request, result and ``score.json`` keys do not change, so saved probe
requests, results and judge records keep loading. New code imports
:mod:`asago_orch.score.oracle_tests`.
"""

from __future__ import annotations

from asago_orch.score import oracle_tests as _moved
from asago_orch.score.oracle_tests import OracleTest, OracleTestPlan

Probe = OracleTest
ProbePlan = OracleTestPlan

__all__ = [
    *[name for name in dir(_moved) if not name.startswith("_")],
    "Probe",
    "ProbePlan",
]


def __getattr__(name: str) -> object:
    """Return the moved module's attribute, so every old path keeps its object."""

    return getattr(_moved, name)


def __dir__() -> list[str]:
    return dir(_moved)
