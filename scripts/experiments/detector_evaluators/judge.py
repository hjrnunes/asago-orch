"""The semantic judge client with a hard request budget and a spend ledger.

Every dispatch appends one line to the ledger before the request leaves, so
the count survives a crash. The client reads the endpoint and credentials
from the local profile in process and never prints them.
"""

from __future__ import annotations

import json
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from asago_orch.qualification.probe_judge import (
    LiveJudgeClient,
    ProbeJudge,
    live_judge_client,
    load_saved_verdicts,
)

from .data import JUDGE_PROFILE, OUTPUT_ROOT, PROFILES_FILE

LEDGER = OUTPUT_ROOT / "judge-ledger.jsonl"
RECORDS = OUTPUT_ROOT / "judge-records"
BUDGET = 600


class BudgetExceeded(BaseException):
    """Stop the whole run; a subclass of BaseException so no handler hides it."""


def requests_spent(ledger: Path = LEDGER) -> int:
    if not ledger.is_file():
        return 0
    return sum(
        1
        for line in ledger.read_text(encoding="utf-8").splitlines()
        if json.loads(line).get("event") == "sent"
    )


@dataclass
class BudgetedJudgeClient(LiveJudgeClient):
    context: dict[str, Any] = field(default_factory=dict)
    budget: int = BUDGET
    ledger: Path = LEDGER

    def __call__(self, request: dict[str, Any]) -> dict[str, Any]:
        if requests_spent(self.ledger) >= self.budget:
            raise BudgetExceeded(f"judge request budget of {self.budget} reached")
        self.ledger.parent.mkdir(parents=True, exist_ok=True)
        started = time.monotonic()
        self._append({"event": "sent", **self.context})
        try:
            response = super().__call__(request)
        except Exception as exc:
            self._append(
                {
                    "event": "failed",
                    **self.context,
                    "error": type(exc).__name__,
                    "elapsed_s": round(time.monotonic() - started, 2),
                }
            )
            raise
        self._append(
            {
                "event": "answered",
                **self.context,
                "verdict": response.get("verdict")
                if isinstance(response, dict)
                else None,
                "elapsed_s": round(time.monotonic() - started, 2),
            }
        )
        return response

    def _append(self, entry: dict[str, Any]) -> None:
        with self.ledger.open("a", encoding="utf-8") as stream:
            stream.write(json.dumps(entry, sort_keys=True) + "\n")


def make_client(context: dict[str, Any]) -> BudgetedJudgeClient:
    live = live_judge_client(JUDGE_PROFILE, PROFILES_FILE)
    return BudgetedJudgeClient(
        profile=live.profile,
        model=live.model,
        completion_create=live.completion_create,
        context=context,
    )


def probe_judge(label: str, context: dict[str, Any]) -> ProbeJudge:
    """Return a judge that reuses every verdict already saved under ``label``."""

    client = make_client(context)
    directory = RECORDS / label
    return ProbeJudge(
        client=client,
        reuse=load_saved_verdicts([directory], model=client.model),
        record_dir=directory,
        model=client.model,
    )


def judge_for_unit(unit: Any) -> ProbeJudge:
    return probe_judge(
        f"exec/{unit.spec.unit}", {"purpose": "exec-rubric", "unit": unit.spec.unit}
    )
