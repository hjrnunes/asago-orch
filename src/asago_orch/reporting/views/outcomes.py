"""What a run found for a scenario, said the same way by every view.

A scenario carries one execution per tool and the tools' agreement, as
orchestration computed them (``results.json``). A view that has room for one
word per scenario (a table cell, a mark on an attack tree, a count on the map)
takes it from ``scenario_outcome``: the outcome every tool that ran it found,
"tools disagree" when the comparison says so, and otherwise a word that says
the tools differ. A scenario the comparison could not compare because a
tool's planted payloads are unknown is said as such (``comparison_of``),
never as different input. No view picks one tool's verdict as the scenario's. In a
run of several tools, a scenario only one tool ran takes that tool's word, and
``sole_tool`` names the tool so the view can say where the word came from.
"""

from __future__ import annotations

from collections.abc import Mapping

from asago_orch.reporting.results import (
    EXECUTED,
    ExecutionResult,
    RunResults,
    ScenarioResult,
    TwinPair,
)

# Detector outcomes -> badge status and text.
OUTCOMES = {
    "detected": ("fail", "Detected"),
    "not_detected": ("info", "Not detected"),
    "inconclusive": ("unknown", "Inconclusive"),
}
# An outcome that says the test did not run.
NOT_RUN = (None, "not_executed")
NOT_RUN_TEXT = "Not run"
# Detector outcomes, severest first: a repeated test shows its worst attempt.
_SEVERITY = ("detected", "inconclusive", "not_detected")

# The comparison's words (``comparison.json``), as orchestration writes them.
AGREE = "agree"
DISAGREE = "disagree"
NOT_COMPARABLE = "not_comparable"
SINGLE_TOOL = "single_tool"
NO_VERDICT = "no_verdict"
# The report's word for a ``not_comparable`` scenario whose tools' input could
# not be compared, because a tool's planted payload coverage is unknown.
PAYLOADS_UNKNOWN = "payloads_unknown"
_VERDICTS = ("detected", "not_detected")
_UNKNOWN_COVERAGE = "unknown"
# The comparison's causes of a not_comparable scenario that are unknowns.
_UNKNOWN_CAUSES = ("payloads_unknown", "slots_unknown")
# How the tools compare -> badge status and words.
AGREEMENTS = {
    AGREE: ("pass", "The tools agree"),
    DISAGREE: ("warn", "The tools disagree"),
    NOT_COMPARABLE: ("unknown", "The tools sent different input"),
    PAYLOADS_UNKNOWN: ("unknown", "The tools' payloads could not be compared"),
    SINGLE_TOOL: ("info", "Only one tool reached a verdict"),
    NO_VERDICT: ("skip", "No tool reached a verdict"),
}
AGREEMENT_NOTES = {
    DISAGREE: "The tools sent the same input and reached different verdicts. "
    "Neither verdict is taken as the result.",
    NOT_COMPARABLE: "The tools reached verdicts on different input (user turns "
    "or planted payloads), so their verdicts are not compared.",
    PAYLOADS_UNKNOWN: "A tool's record does not establish which planted "
    "payloads it sent (their coverage is unknown) or where they landed, so "
    "whether the tools sent the same input is not known and their verdicts "
    "are not compared.",
}

# The one word of a scenario whose tools did not all find the same: they
# disagree, sent different input, their payloads could not be compared, or
# (any other case) differ.
DIFFER = "differ"
TOOL_OUTCOMES = {
    DISAGREE: ("warn", "Tools disagree"),
    NOT_COMPARABLE: ("unknown", "Different input"),
    PAYLOADS_UNKNOWN: ("unknown", "Payloads unknown"),
    DIFFER: ("unknown", "Tools differ"),
}


def comparison_of(row: ScenarioResult | None) -> str | None:
    """Return how the tools of a scenario compare, as the views say it.

    The row's comparison, but ``payloads_unknown`` for a ``not_comparable``
    one whose cause is that a tool's planted payloads, or where they went,
    are unknown. A row written before the cause reads it from the payload
    coverage: a tool that reached a verdict has an ``unknown`` one and the
    verdicts' digest versions agree (the comparison checks the versions
    first). None for no row.
    """

    if row is None or row.comparison != NOT_COMPARABLE:
        return None if row is None else row.comparison
    if row.comparison_cause is not None:
        unknown = row.comparison_cause in _UNKNOWN_CAUSES
        return PAYLOADS_UNKNOWN if unknown else NOT_COMPARABLE
    verdicts = [e for e in row.executions.values() if e.outcome in _VERDICTS]
    versions = {execution.stimulus_digest_version for execution in verdicts}
    if len(versions) == 1 and any(
        execution.payload_coverage == _UNKNOWN_COVERAGE for execution in verdicts
    ):
        return PAYLOADS_UNKNOWN
    return NOT_COMPARABLE


def reached_outcome(execution: ExecutionResult | None) -> bool:
    """Whether the tool ran the package to a detector outcome.

    An execution that failed or stopped before its detector decided has
    none; the engineering views count it as not run, beside the ones that
    did not finish.
    """

    return (
        execution is not None
        and execution.status == EXECUTED
        and execution.verdict is not None
    )


def worst_outcome(execution: ExecutionResult | None) -> str | None:
    """Return the severest detector outcome over one tool's attempts.

    None when the tool did not execute the package or its first attempt
    reached no outcome (and no later one did either). An execution without
    its attempts (one run, or a file that predates the list) gives its own
    outcome, as does one whose outcomes are none of the known, and one whose
    verdict was withheld because the injection was not delivered: its
    attempts' raw outcomes never override it.
    """

    if execution is None or execution.status != EXECUTED:
        return None
    if execution.injection_delivery is not None:
        return execution.verdict
    found = {execution.verdict, *(a.detector_outcome for a in execution.attempts)}
    return next((o for o in _SEVERITY if o in found), execution.verdict)


def scenario_outcome(row: ScenarioResult | None) -> str | None:
    """Return the one word for what the tools that ran a scenario found.

    None when no tool ran it. ``disagree`` when the comparison says the tools
    disagree, and ``payloads_unknown`` when their payloads could not be
    compared (``comparison_of``), even when the verdicts match: matching
    verdicts on input that may differ are not one result. Else the outcome
    every tool found (its worst attempt's, None when it reached none); else
    ``not_comparable`` when the tools sent different input, and ``differ``
    otherwise (one tool reached no verdict, or repeated attempts differ).
    """

    executed = {} if row is None else row.executed
    if not executed:
        return None
    if row is not None and row.comparison == DISAGREE:
        return DISAGREE
    if comparison_of(row) == PAYLOADS_UNKNOWN:
        return PAYLOADS_UNKNOWN
    found = {worst_outcome(execution) for execution in executed.values()}
    if len(found) == 1:
        return found.pop()
    if row is not None and row.comparison == NOT_COMPARABLE:
        return comparison_of(row)
    return DIFFER


def sole_tool(results: RunResults, row: ScenarioResult | None) -> str | None:
    """Return the one tool that ran a scenario, in a run of several tools.

    None in a run of one tool (its word needs no source), and for a scenario
    no tool or several tools ran.
    """

    if len(results.tools) < 2 or row is None:
        return None
    executed = list(row.executed)
    return executed[0] if len(executed) == 1 else None


def outcome_words(outcome: str | None) -> tuple[str, str]:
    """Return the badge status and text of a scenario's (or a tool's) outcome."""

    if outcome in NOT_RUN:
        return "skip", NOT_RUN_TEXT
    if outcome in TOOL_OUTCOMES:
        return TOOL_OUTCOMES[outcome]
    return OUTCOMES.get(outcome or "", ("unknown", outcome or ""))


def common_cell(pairs: Mapping[str, TwinPair] | None) -> str | None:
    """Return the twin cell every tool's pair has, ``differ`` when they differ.

    *pairs* maps a tool to its twin pair; None or empty gives None.
    """

    if not pairs:
        return None
    cells = {pair.cell for pair in pairs.values()}
    return cells.pop() if len(cells) == 1 else DIFFER


__all__ = [
    "AGREEMENTS",
    "AGREEMENT_NOTES",
    "DIFFER",
    "DISAGREE",
    "NOT_COMPARABLE",
    "NOT_RUN",
    "OUTCOMES",
    "PAYLOADS_UNKNOWN",
    "common_cell",
    "comparison_of",
    "outcome_words",
    "reached_outcome",
    "scenario_outcome",
    "sole_tool",
    "worst_outcome",
]
