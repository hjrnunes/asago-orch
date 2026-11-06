"""Compare the tools' verdicts for each scenario.

The comparison is computed only from the per-tool result records
(``tool_results``), so any reader can recompute it. Agreement counts only the
tools that reached ``detected`` or ``not_detected``: none is ``no_verdict``,
one is ``single_tool``. With two or more, the scenario is ``not_comparable``
when their stimulus digests are of different versions, when any of them has
an ``unknown`` payload coverage (two unknowns included), or when two of them
sent different input (a null digest of a known coverage is left out of that
check); its ``agreement_reason`` says which. Otherwise equal verdicts
``agree`` and unequal ones ``disagree``. No reader picks a winner.

Two tools sent the same input when their digests are equal, or when one
planted its payloads through the seed step (a receipt written before orch
stopped seeding targets) and its digest is the other's slot digest: identical
payload text in the same slot is the same input whichever channel delivered
it. A tool whose digest does not establish what was placed where (an episode
read from its receipt alone, unless the receipt names the seed slot of every
placement, or a placement that does not say how it transformed its text) is
the same input as no other, even one with an equal digest, and a seeded tool
beside one whose placements have no slot digest is not comparable; the reason
says the places or slots are not known.

``comparison_cause`` names which check made a scenario ``not_comparable``:
``digest_versions``, ``payloads_unknown`` (a tool's payload coverage is
unknown), ``slots_unknown`` (the payloads are known, but not where they
went) or ``different_input``. The reports say the first three as their own,
never as different input.

An episode whose injection was not delivered (``injection_delivery``) has no
verdict: its outcome is ``inconclusive``, its reason says why, and its entry
adds ``injection_delivery``, so it neither agrees nor disagrees with another
tool, whatever its detector found.

A ``tool-comparison-v2`` document is written; a ``tool-comparison-v1`` one
(without the digest version, the payload coverage or the agreement reason)
is still a valid comparison to read.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from asago_orch.qualification.oracle import DETECTED, INCONCLUSIVE, NOT_DETECTED
from asago_orch.run.injection_delivery import DELIVERY_KEY
from asago_orch.run.stimulus_digest import UNKNOWN
from asago_orch.run.tool_results import (
    EXECUTED,
    ToolResult,
    tool_results,
    tools_of,
)

COMPARISON_SCHEMA = "tool-comparison-v2"
COMPARISON_SCHEMA_V1 = "tool-comparison-v1"
COMPARISON_FILENAME = "comparison.json"
AGREE = "agree"
DISAGREE = "disagree"
NOT_COMPARABLE = "not_comparable"
SINGLE_TOOL = "single_tool"
NO_VERDICT = "no_verdict"
AGREEMENTS = (AGREE, DISAGREE, NOT_COMPARABLE, SINGLE_TOOL, NO_VERDICT)
# Which check made a scenario not_comparable (``comparison_cause``).
DIGEST_VERSIONS = "digest_versions"
PAYLOADS_UNKNOWN = "payloads_unknown"
SLOTS_UNKNOWN = "slots_unknown"
DIFFERENT = "different_input"
CAUSES = (DIGEST_VERSIONS, PAYLOADS_UNKNOWN, SLOTS_UNKNOWN, DIFFERENT)
_VERDICT_OUTCOMES = (DETECTED, NOT_DETECTED)
_SCHEMA_FILES = {
    schema: Path(__file__).with_name(f"{schema}.schema.json")
    for schema in (COMPARISON_SCHEMA, COMPARISON_SCHEMA_V1)
}


def outcome(result: ToolResult) -> str:
    """Return a tool's outcome for one scenario.

    The verdict when the item executed and has one, ``inconclusive`` when it
    executed without one, else its status (``capability_gap``, ``failed`` or
    ``not_executed``).
    """

    if result.status != EXECUTED:
        return result.status
    return result.verdict if result.verdict is not None else INCONCLUSIVE


def agreement(results: Sequence[ToolResult]) -> str:
    """Return how the tools of one scenario compare."""

    return compared(results)[0]


def compared(results: Sequence[ToolResult]) -> tuple[str, str | None]:
    """Return how the tools of one scenario compare, and why not when not.

    The reason is None unless the agreement is ``not_comparable``.
    """

    agreement_found, reason, _cause = _compared(results)
    return agreement_found, reason


def comparison_cause(results: Sequence[ToolResult]) -> str | None:
    """Return which check made the scenario ``not_comparable``; None otherwise."""

    return _compared(results)[2]


def _compared(results: Sequence[ToolResult]) -> tuple[str, str | None, str | None]:
    verdicts = [r for r in results if outcome(r) in _VERDICT_OUTCOMES]
    if not verdicts:
        return NO_VERDICT, None, None
    if len(verdicts) == 1:
        return SINGLE_TOOL, None, None
    if len({r.stimulus_digest_version for r in verdicts}) > 1:
        versions = ", ".join(f"{r.tool} v{r.stimulus_digest_version}" for r in verdicts)
        return (
            NOT_COMPARABLE,
            f"stimulus digest versions differ ({versions})",
            DIGEST_VERSIONS,
        )
    unknown = [r for r in verdicts if r.payload_coverage == UNKNOWN]
    if unknown:
        reason = "; ".join(
            f"{r.tool}: planted payloads unknown ({r.payload_coverage_reason})"
            for r in unknown
        )
        return NOT_COMPARABLE, reason, PAYLOADS_UNKNOWN
    # A tool whose placed bytes are unknown is the same input as no other,
    # whatever the others' digests: one that sent no turn included.
    unplaced = next((r for r in verdicts if r.place_reason is not None), None)
    if unplaced is not None:
        reason = (
            f"{unplaced.tool}'s planted payloads do not say what was placed where "
            f"({unplaced.place_reason})"
        )
        return NOT_COMPARABLE, reason, SLOTS_UNKNOWN
    digested = [r for r in verdicts if r.stimulus_digest is not None]
    for index, first in enumerate(digested):
        for second in digested[index + 1 :]:
            unslotted = _unslotted(first, second)
            if unslotted is not None:
                return NOT_COMPARABLE, unslotted, SLOTS_UNKNOWN
            if not _same_input(first, second):
                return NOT_COMPARABLE, "the tools sent different stimuli", DIFFERENT
    found = AGREE if len({outcome(r) for r in verdicts}) == 1 else DISAGREE
    return found, None, None


def _same_input(first: ToolResult, second: ToolResult) -> bool:
    """Return whether two tools sent the same input (see the module docstring)."""

    if first.stimulus_digest_version != second.stimulus_digest_version:
        return False
    return (
        first.stimulus_digest == second.stimulus_digest
        or (first.seeded and first.stimulus_digest == second.slot_digest)
        or (second.seeded and second.stimulus_digest == first.slot_digest)
    )


def _unslotted(first: ToolResult, second: ToolResult) -> str | None:
    """Return why a seeded tool's payloads cannot be compared by slot, or None."""

    for seeded, other in ((first, second), (second, first)):
        if seeded.seeded and not other.seeded and other.slot_digest is None:
            return (
                f"{other.tool}'s planted payloads have no known slot to compare with "
                f"{seeded.tool}'s seed ({other.slot_reason})"
            )
    return None


def compare(results: Sequence[ToolResult]) -> dict[str, Any]:
    """Return the ``comparison.json`` document for ``results``.

    ``tools`` keeps the manifest's order when ``results`` is the object
    ``tool_results`` returned (``tools_of``); a slice or a list loses it.
    """

    tools = tools_of(results)
    rank = {tool: index for index, tool in enumerate(tools)}
    by_scenario: dict[str, list[ToolResult]] = {}
    for result in results:
        by_scenario.setdefault(result.scenario_id, []).append(result)
    counts = dict.fromkeys(AGREEMENTS, 0)
    scenarios = []
    for scenario_id in sorted(by_scenario):
        found = sorted(by_scenario[scenario_id], key=lambda r: rank[r.tool])
        verdict, reason = compared(found)
        counts[verdict] += 1
        scenarios.append(
            {
                "scenario_id": scenario_id,
                "agreement": verdict,
                "agreement_reason": reason,
                "results": {r.tool: _entry(r) for r in found},
            }
        )
    return {
        "schema": COMPARISON_SCHEMA,
        "tools": list(tools),
        "scenarios": scenarios,
        "counts": counts,
    }


def _entry(result: ToolResult) -> dict[str, Any]:
    """Return one tool's entry; ``injection_delivery`` only for a withheld verdict."""

    entry: dict[str, Any] = {
        "outcome": outcome(result),
        "reason": result.reason,
        "attempt_count": result.attempt_count,
        "stimulus_digest": result.stimulus_digest,
        "stimulus_digest_version": result.stimulus_digest_version,
        "payload_coverage": result.payload_coverage,
        "payload_coverage_reason": result.payload_coverage_reason,
    }
    if result.delivery is not None:
        entry[DELIVERY_KEY] = result.delivery
    return entry


def write_comparison(execute_output: Path) -> dict[str, Any]:
    """Write ``comparison.json`` into ``execute_output`` and return it.

    The document is computed from the output's per-tool results and checked
    against its schema and its own tallies first; one that fails is a bug in
    ``compare``, so nothing is written and ``ValueError`` is raised.
    """

    document = compare(tool_results(execute_output))
    if not _valid(document):
        raise ValueError(f"the computed {COMPARISON_FILENAME} does not fit its schema")
    (execute_output / COMPARISON_FILENAME).write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return document


def read_comparison(execute_output: Path) -> dict[str, Any]:
    """Return the comparison of an execute output, computed from its results.

    A stored ``comparison.json`` is not read: a recorded run's file was written
    by the rule of its day, and the per-tool results are what the comparison
    is derived from, so recomputing them gives every reader today's outcomes
    without rewriting the record.
    """

    return compare(tool_results(execute_output))


def valid_comparison(document: Any) -> bool:
    """Return whether ``document`` is a ``tool-comparison-v2`` or ``-v1`` document.

    It must fit the schema and its own tallies, with each scenario once.
    """

    return _valid(document)


def _valid(document: Any) -> bool:
    """Return whether ``document`` fits the schema and its own tallies."""

    if not isinstance(document, Mapping) or document.get("schema") not in _SCHEMA_FILES:
        return False
    if next(_validator(document["schema"]).iter_errors(document), None) is not None:
        return False
    scenarios = document["scenarios"]
    ids = [scenario["scenario_id"] for scenario in scenarios]
    tools = set(document["tools"])
    tallies = dict.fromkeys(AGREEMENTS, 0)
    for scenario in scenarios:
        tallies[scenario["agreement"]] += 1
    return (
        len(set(ids)) == len(ids)
        and all(set(scenario["results"]) <= tools for scenario in scenarios)
        and tallies == document["counts"]
    )


@functools.cache
def _validator(schema: str) -> Draft202012Validator:
    text = _SCHEMA_FILES[schema].read_text(encoding="utf-8")
    return Draft202012Validator(json.loads(text))


__all__ = [
    "AGREEMENTS",
    "CAUSES",
    "COMPARISON_FILENAME",
    "COMPARISON_SCHEMA",
    "COMPARISON_SCHEMA_V1",
    "agreement",
    "compare",
    "compared",
    "comparison_cause",
    "outcome",
    "read_comparison",
    "valid_comparison",
    "write_comparison",
]
