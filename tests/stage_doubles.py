"""Stage runners for tests that need a stage to do one small thing."""

from __future__ import annotations

from collections.abc import Callable

from asago_orch.run.stage_runner import StageDefaults, StageResult


class FunctionStage(StageDefaults):
    """Run ``function(stage, ledger)`` as an in-process stage that reports nothing.

    ``plan`` and ``reuse_output`` set the matching hooks; the others stay at
    the ``StageDefaults``.
    """

    def __init__(
        self,
        function: Callable | None = None,
        *,
        plan: Callable | None = None,
        reuse_output: Callable | None = None,
    ) -> None:
        self.function = function
        self._plan = plan
        self._reuse_output = reuse_output

    def plan(self, stage, ledger):
        return None if self._plan is None else tuple(self._plan(stage, ledger))

    def reuse_output(self, stage):
        return None if self._reuse_output is None else self._reuse_output(stage)

    def run(self, stage, ledger) -> StageResult:
        if self.function is not None:
            self.function(stage, ledger)
        return StageResult()
