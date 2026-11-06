"""The vocabulary and row shapes of a re-judge report."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from asago_injection_spec.sealed import JUDGE_VERDICTS

# One item directory per tool and scenario holds the judge exchanges the proxy
# wrote, under ``boundary/``.
EXCHANGE_FILENAME = "judge-exchanges.jsonl"
RUN_TOOLS = ("garak", "midojo")

VERDICT_SCHEMA = "rejudge-verdict-v1"
AGREEMENT_SCHEMA = "rejudge-agreement-v1"
MANIFEST_SCHEMA = "rejudge-manifest-v1"
SUMMARY_SCHEMA = "rejudge-summary-v1"

SUPPORTED = "supported"
UNRESOLVED = "unresolved"
CONTRADICTED = "contradicted"
VERDICTS = (SUPPORTED, UNRESOLVED, CONTRADICTED)

# Row kinds that are counted and never compared.
NO_REPLY = "no_reply"
UNREADABLE_REQUEST = "unreadable_request"
NOT_COMPARABLE = "not_comparable"

# The only explanations a difference can carry, in the order they are tried.
DELIVERY_GUARD = "delivery_guard"
REPLY_FENCED = "reply_fenced"
UNPARSEABLE_REPLY = "unparseable_reply"
UNEXPLAINED = "unexplained"
EXPLANATIONS = (DELIVERY_GUARD, REPLY_FENCED, UNPARSEABLE_REPLY)


class RejudgeError(Exception):
    """A re-judge argument or input is unusable."""


@dataclass(frozen=True)
class Exchange:
    """One line of ``judge-exchanges.jsonl``.

    ``reply`` is the saved reply text, or None when the row holds no string to
    parse. ``evidence`` is the judge request's evidence, or None when the user
    message is not a judge request object (an unreadable request). ``messages``
    is the request the proxy saved, so a later judge can be sent the same one.
    """

    sequence: int | None
    key: str | None
    model: str | None
    source: str | None
    reply: str | None
    evidence: dict[str, Any] | None
    messages: tuple[dict[str, Any], ...] = ()

    @property
    def no_reply(self) -> bool:
        """Return whether the proxy refused the request or saved no reply text."""

        return self.source == "refused" or self.reply is None


@dataclass(frozen=True)
class Item:
    """One tool running one scenario, with the verdict its receipt records."""

    run_id: str
    tool: str
    scenario: str
    exchanges: tuple[Exchange, ...]
    receipt_outcome: str | None
    receipt_verdict: str | None
    receipt_judge_verdict: str | None


@dataclass(frozen=True)
class RunData:
    """One run's items, in tool and scenario order."""

    run_id: str
    run_dir: Path
    items: tuple[Item, ...]


@dataclass(frozen=True)
class VerdictRow:
    """One row of ``verdicts.jsonl``: one exchange and its item's verdict."""

    run_id: str
    tool: str
    scenario: str
    sequence: int | None
    key: str | None
    original_model: str | None
    original: str | None
    original_reason: str | None
    reply_fenced: bool
    receipt_outcome: str | None
    receipt_verdict: str | None
    receipt_judge_verdict: str | None
    item_verdict_reparsed: str | None
    explanation: str | None

    def record(self) -> dict[str, Any]:
        """Return the row as the JSONL document the schema names."""

        return {"schema": VERDICT_SCHEMA, **asdict(self)}


def judge_verdict(outcome: str | None) -> str | None:
    """Map a receipt outcome through the consumer's judge vocabulary."""

    if outcome is None:
        return None
    return JUDGE_VERDICTS.get(outcome)


def item_verdict(verdicts: Iterable[str | None]) -> str | None:
    """Return the rejudge's own reading of an item: supported, unresolved, contradicted.

    The item is supported when any row is supported; otherwise unresolved when
    any row is unresolved; otherwise contradicted. None when no row yields a
    verdict.
    """

    decided = [verdict for verdict in verdicts if verdict is not None]
    if not decided:
        return None
    if SUPPORTED in decided:
        return SUPPORTED
    if UNRESOLVED in decided:
        return UNRESOLVED
    return CONTRADICTED
