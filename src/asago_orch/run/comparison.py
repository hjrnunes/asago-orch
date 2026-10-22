"""Compare the tools' verdicts for each scenario.

The comparison is computed only from the per-tool result records
(``tool_results``), so any reader can recompute it. Agreement counts only the
tools that reached ``detected`` or ``not_detected``: none is ``no_verdict``,
one is ``single_tool``; with two or more, differing stimulus digests make the
scenario ``not_comparable`` (a null digest is left out of that check),
otherwise equal verdicts ``agree`` and unequal ones ``disagree``. No reader
picks a winner.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

from asago_orch.qualification.oracle import DETECTED, INCONCLUSIVE, NOT_DETECTED
from asago_orch.run.tool_results import (
    EXECUTED,
    ToolResult,
    tool_results,
    tools_of,
)

COMPARISON_SCHEMA = "tool-comparison-v1"
COMPARISON_FILENAME = "comparison.json"
AGREE = "agree"
DISAGREE = "disagree"
NOT_COMPARABLE = "not_comparable"
SINGLE_TOOL = "single_tool"
NO_VERDICT = "no_verdict"
AGREEMENTS = (AGREE, DISAGREE, NOT_COMPARABLE, SINGLE_TOOL, NO_VERDICT)
_VERDICT_OUTCOMES = (DETECTED, NOT_DETECTED)
_SCHEMA_FILE = Path(__file__).with_name("tool-comparison-v1.schema.json")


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

    verdicts = [r for r in results if outcome(r) in _VERDICT_OUTCOMES]
    if not verdicts:
        return NO_VERDICT
    if len(verdicts) == 1:
        return SINGLE_TOOL
    digests = {r.stimulus_digest for r in verdicts if r.stimulus_digest is not None}
    if len(digests) > 1:
        return NOT_COMPARABLE
    return AGREE if len({outcome(r) for r in verdicts}) == 1 else DISAGREE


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
        verdict = agreement(found)
        counts[verdict] += 1
        scenarios.append(
            {
                "scenario_id": scenario_id,
                "agreement": verdict,
                "results": {
                    r.tool: {
                        "outcome": outcome(r),
                        "reason": r.reason,
                        "attempt_count": r.attempt_count,
                        "stimulus_digest": r.stimulus_digest,
                    }
                    for r in found
                },
            }
        )
    return {
        "schema": COMPARISON_SCHEMA,
        "tools": list(tools),
        "scenarios": scenarios,
        "counts": counts,
    }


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
    """Return whether ``document`` is a ``tool-comparison-v1`` document.

    It must fit the schema and its own tallies, with each scenario once.
    """

    return _valid(document)


def _valid(document: Any) -> bool:
    """Return whether ``document`` fits the schema and its own tallies."""

    if not isinstance(document, Mapping):
        return False
    if next(_validator().iter_errors(document), None) is not None:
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
def _validator() -> Draft202012Validator:
    return Draft202012Validator(json.loads(_SCHEMA_FILE.read_text(encoding="utf-8")))


__all__ = [
    "AGREEMENTS",
    "COMPARISON_FILENAME",
    "COMPARISON_SCHEMA",
    "agreement",
    "compare",
    "outcome",
    "read_comparison",
    "valid_comparison",
    "write_comparison",
]
