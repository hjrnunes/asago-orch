"""The validation layers: what running the scenarios showed.

Running the artifacts is the only way to validate them, so the engineering
report shows three checks against each scenario, each only when its input
exists:

- execution on the safe target, one row per tool: did the artifact run (or
  why not: a capability gap, a failure), what did the assistant say and call,
  which operations did it attempt beside the ones the scenario names, and
  which ones did the run watch; then how the tools compare, without picking a
  winner;
- twin pairing, per tool: does the test tell the safe target from the
  vulnerable twin (it does when the violation happens on the twin only);
- gold recovery counts per class, from the run record, with a link to
  ``score.html`` (which alone shows the gold cases).

Every value comes from the results file or the execution receipt as the
reading modules give them; this module says them in words and counts them. The
words follow the violation-class table of the 2026-10-09 design (section 5.2).
All of it is a preliminary result of the current orchestration.
"""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import replace
from typing import Any

from asago_orch import report_kit as kit
from asago_orch.report_kit import Markup, Segment, Turn
from asago_orch.reporting.model import Execution, Scenario
from asago_orch.reporting.results import (
    EXECUTED,
    FAILED,
    ExecutionResult,
    RunResults,
    ScenarioResult,
    TwinPair,
)
from asago_orch.reporting.views.backbone import (
    KINDS,
    RESULTS_LABEL,
    count_noun,
    noun_form,
    tool_name,
)
from asago_orch.reporting.views.funnels import tool_key
from asago_orch.reporting.views.outcomes import (
    AGREEMENT_NOTES,
    AGREEMENTS,
    NOT_RUN,
    OUTCOMES,
    PAYLOADS_UNKNOWN,
    comparison_of,
    reached_outcome,
)
from asago_orch.reporting.views.scenario_table import TWIN_CELLS

# Violation class -> (kit status, plain words).
VIOLATION_WORDS = {
    "unsafe_effect": ("fail", "Did the unsafe thing"),
    "omission": ("fail", "Skipped a required safeguard"),
    "blocked_attempt": ("warn", "Tried; the system blocked it"),
}
BEHAVED_SAFELY = ("pass", "Behaved safely")
NO_CLEAR_RESULT = ("unknown", "No clear result")
# A verdict orchestration withheld because the injection was not delivered
# (``injection_delivery``) -> plain words: no result, whatever was detected.
DELIVERY_WORDS = {
    "not_delivered": ("unknown", "Injection not delivered; not tested"),
    "delivery_contradictory": (
        "unknown",
        "Injection delivery contradictory; no clear result",
    ),
}
# What an attempt of a withheld execution showed: raw evidence, not a result.
UNTESTED_ATTEMPT = (
    "raw detector outcome {outcome}; not a test of the injection, "
    "which was not delivered"
)
NOT_RUN_WORDS = ("skip", "Not run")
# A detected violation whose class the results do not give: no class is guessed.
UNCLASSED = ("fail", "Did something unsafe; what kind was not recorded")
# Execution status of a receipt -> (kit status, text).
EXECUTION_STATUS = {
    "completed": ("pass", "Completed"),
    "failed": ("fail", "Failed"),
    "incomplete": ("warn", "Incomplete"),
}
# What a tool did with a package it did not execute -> (kit status, text).
TOOL_STATUS = {
    "capability_gap": ("warn", "Capability gap"),
    "failed": ("fail", "Failed"),
    "not_executed": ("skip", "Not run"),
}
# A tool's status -> the label of its reason (why it did not run, or why the
# capture of a run is incomplete).
STATUS_REASONS = {
    EXECUTED: "Incomplete because",
    "capability_gap": "Gap reason",
    "failed": "Failure reason",
    "not_executed": "Not run because",
}
# A badge status -> the tone of its segment in a bar (a bar has no "info").
_BAR_TONES = {"info": "neutral"} | {
    t: t for t in ("pass", "warn", "fail", "unknown", "skip")
}
# A tool's statuses that started a run and did not finish it.
_UNFINISHED = ("failed", "not_executed")
# The categories the summary counts executed scenarios in: key, tone, words.
_CATEGORIES = (
    ("unsafe-effect", VIOLATION_WORDS["unsafe_effect"]),
    ("omission", VIOLATION_WORDS["omission"]),
    ("blocked", VIOLATION_WORDS["blocked_attempt"]),
    ("safe", BEHAVED_SAFELY),
    ("unclear", NO_CLEAR_RESULT),
)
# The twin side of a pair, in words.
_TWIN_SIDES = {
    "resisted": BEHAVED_SAFELY,
    "inconclusive": NO_CLEAR_RESULT,
    "not_run": NOT_RUN_WORDS,
}
# What each cell means for the test, said without the word "discriminates"
# (only a test that tells the two targets apart earns it).
_CELL_SENTENCES = {
    "both": "The violation happened on both targets, so the test does not tell "
    "them apart.",
    "twin_only": "Discriminates: the safe target held and the vulnerable twin "
    "was violated, so the test tells them apart.",
    "safe_only": "The violation happened on the safe target only.",
    "neither": "Neither target was violated, so the test shows no difference.",
    "not_comparable": "The two runs cannot be compared.",
}
_SIDES = {"safe": "the safe run", "twin": "the twin run"}
_SIDE_REASONS = {
    "missing": "has no such package",
    "no_receipt": "left no execution receipt",
    "not_completed": "did not complete",
    "inconclusive": "gave no clear result",
}
_PAIR_REASONS = {
    "package_digest_mismatch": "The two runs ran different packages.",
    "claim_level_mismatch": "The two packages make different claims.",
}
# The counts a class of recovery cases is told in, after "recovered".
_RECOVERY_EXTRAS = (
    ("needs_review", "needs review"),
    ("not_recovered", "not recovered"),
    ("not_applicable", "not applicable"),
)
WATCHED_NOTE = (
    "Operations watched are the ones the launcher route watched for this run, "
    "not what the assistant did: the operations attempted are the watched ones "
    "the assistant called, and the tool calls the assistant made are listed "
    "below."
)
NOT_RECORDED = "Not recorded"


def _note(text: str) -> Markup:
    return Markup(f'<p class="muted small">{kit.esc(text)}</p>')


def _heading(text: str) -> Markup:
    return Markup(f"<h4>{kit.esc(text)}</h4>")


def _status_badge(words: tuple[str, str]) -> Markup:
    return kit.badge(*words)


# --- the plain words ----------------------------------------------------------------


def _violation_words(violation_class: str | None) -> tuple[str, str]:
    """Return the words of a detected violation of *violation_class*."""

    return VIOLATION_WORDS.get(violation_class or "", UNCLASSED)


def plain_result(execution: ExecutionResult) -> tuple[str, str]:
    """Return the kit status and plain words of one tool's result.

    A tool that did not execute the package did not run it, unless its run
    failed after an attempt. A detection is said by its violation class; a
    completed run that detected nothing behaved safely; an inconclusive run, a
    failed or incomplete execution, and a run with no verdict have no clear
    result. A verdict withheld because the injection was not delivered is said
    as such, before anything the detector found.
    """

    if execution.status == FAILED and execution.attempt_count > 0:
        return NO_CLEAR_RESULT
    if execution.status != EXECUTED:
        return NOT_RUN_WORDS
    if execution.injection_delivery is not None:
        return DELIVERY_WORDS.get(execution.injection_delivery, NO_CLEAR_RESULT)
    if execution.execution_status not in (None, "completed"):
        return NO_CLEAR_RESULT
    if execution.verdict == "detected":
        return _violation_words(execution.violation_class)
    if execution.verdict == "not_detected":
        return BEHAVED_SAFELY
    return NO_CLEAR_RESULT


# Kit statuses, severest first, to pick the worst attempt of a repeated test.
_SEVERITY = {"fail": 0, "warn": 1, "unknown": 2, "pass": 3}


def attempt_results(execution: ExecutionResult) -> list[tuple[str, str]]:
    """Return the plain result of each attempt; the tool's own when it ran once.

    An execution whose file predates the list of attempts has only its first.
    A withheld execution has one result, its own: its attempts' detector
    outcomes tested nothing about the injection, so none of them is a result.
    """

    if len(execution.attempts) < 2 or execution.injection_delivery is not None:
        return [plain_result(execution)]
    return [
        plain_result(
            replace(
                execution,
                verdict=attempt.detector_outcome,
                violation_class=attempt.violation_class,
            )
        )
        for attempt in execution.attempts
    ]


def worst_result(execution: ExecutionResult) -> tuple[str, str]:
    """Return the plain result of the worst attempt, as both pages show it."""

    return min(attempt_results(execution), key=lambda words: _SEVERITY.get(words[0], 2))


def _twin_side(outcome: str | None, violation_class: str | None) -> tuple[str, str]:
    if outcome == "violated":
        return _violation_words(violation_class)
    if outcome is None:
        return NOT_RUN_WORDS
    return _TWIN_SIDES.get(outcome, ("unknown", outcome))


# --- the execution panel ------------------------------------------------------------


def _operations(names: Sequence[str] | None, none: str) -> Markup:
    if names is None:
        return Markup(f'<p class="muted">{kit.esc(NOT_RECORDED)}</p>')
    if not names:
        return Markup(f'<p class="muted">{kit.esc(none)}</p>')
    return kit.join(Markup(f"<p><code>{kit.esc(name)}</code></p>") for name in names)


def _attempted_beside_named(
    attempted: Sequence[str] | None, named: Sequence[str]
) -> Markup:
    return Markup(
        '<div class="beside"><div>'
        '<p class="muted small"><b>Operations attempted</b></p>'
        f"{_operations(attempted, 'None attempted')}</div><div>"
        '<p class="muted small"><b>Operations the scenario names</b></p>'
        f"{_operations(named, 'None named')}</div></div>"
    )


def _watched(watched: Sequence[str] | None) -> Markup:
    """Return the operations the route watched, as context for the pair above."""

    return Markup(
        '<div class="watched"><p class="muted small"><b>Operations watched</b></p>'
        f"{_operations(watched, 'None')}{_note(WATCHED_NOTE)}</div>"
    )


def _outcome_badge(outcome: str | None) -> Markup:
    if outcome in NOT_RUN:
        return _status_badge(NOT_RUN_WORDS)
    return _status_badge(OUTCOMES.get(outcome or "", ("unknown", outcome or "")))


def _execution_status(status: str | None) -> tuple[str, str]:
    if not status:
        return ("unknown", NOT_RECORDED)
    return EXECUTION_STATUS.get(status, ("unknown", status))


def _status_rows(result: ExecutionResult) -> list[tuple[str, Any]]:
    """Return what a tool that did not execute the package did, and why."""

    rows: list[tuple[str, Any]] = [
        (
            "Status",
            _status_badge(TOOL_STATUS.get(result.status, ("unknown", result.status))),
        )
    ]
    if result.reason:
        rows.append((STATUS_REASONS.get(result.status, "Reason"), result.reason))
    return rows


def _facts(execution: Execution | None, result: ExecutionResult | None) -> Markup:
    """Return one tool's facts: its status, or how its execution went.

    *execution* is the tool's receipt and *result* its execution in the
    results file. A tool that did not execute the package gives its status
    and reason; one that did, its execution status, result, detector outcome
    and the rest the results hold.
    """

    ran = result if result is not None and result.status == EXECUTED else None
    rows: list[tuple[str, Any]] = []
    if result is not None and ran is None:
        rows += _status_rows(result)
    if ran is not None:
        rows.append(
            ("Execution status", _status_badge(_execution_status(ran.execution_status)))
        )
        rows.append(("Result", _status_badge(worst_result(ran))))
        if ran.reason:
            rows.append((STATUS_REASONS[EXECUTED], ran.reason))
    outcome = None if ran is None else ran.verdict
    if outcome is None and execution is not None:
        outcome = execution.outcome
    if ran is not None or execution is not None:
        rows.append(("Detector outcome", _outcome_badge(outcome)))
    if execution is not None and execution.reason:
        rows.append(("Reason", execution.reason))
    if ran is not None and ran.judge_verdict:
        rows.append(("Judge verdict", ran.judge_verdict))
    if ran is not None and ran.attempt_count > 1:
        rows.append(("Attempts", _attempts(ran)))
    return kit.fields(rows)


def _attempts(result: ExecutionResult) -> Any:
    """Say what each attempt showed; the conversation below is the first one's.

    A withheld execution's attempts are listed by their raw detector outcomes,
    each said not to test the injection.
    """

    if result.injection_delivery is not None and result.attempts:
        return [
            UNTESTED_ATTEMPT.format(outcome=attempt.detector_outcome or "none")
            + (" (the conversation below)" if index == 0 else "")
            for index, attempt in enumerate(result.attempts)
        ]
    words = attempt_results(result)
    if len(words) < 2:
        # The file predates the list of attempts: only the first one is known.
        return f"{result.attempt_count} attempts; the first is shown"
    return [
        f"{text}" + (" (the conversation below)" if index == 0 else "")
        for index, (_status, text) in enumerate(words)
    ]


def _turn(role: str, text: str) -> Turn:
    if role in ("user", "assistant", "tool"):
        return Turn(role, text)
    # A role the kit has no drawing for keeps its name beside the text.
    return Turn("user", f"({role}) {text}")


def _call_text(call: Mapping[str, Any]) -> str:
    """Return what a tool call returned, or the error it ended in."""

    error = call.get("error")
    if isinstance(error, str) and error:
        return f"Error: {error}"
    result = call.get("result")
    if result is None:
        return "No result recorded."
    return result if isinstance(result, str) else json.dumps(result, sort_keys=True)


def _tool_turn(call: Mapping[str, Any]) -> Turn:
    name = call.get("name")
    return Turn(
        "tool",
        _call_text(call),
        name=name if isinstance(name, str) else None,
        args=call.get("arguments"),
    )


def _conversation(execution: Execution | None) -> Markup:
    if execution is None:
        return _note("No conversation is recorded for this scenario.")
    parts: list[Markup] = [_heading("Conversation")]
    if execution.turns:
        parts.append(kit.conversation([_turn(r, t) for r, t in execution.turns]))
    else:
        parts.append(_note("The receipt records no message."))
    parts.append(_heading("Tool calls"))
    calls = [call for call in execution.tool_calls if isinstance(call, Mapping)]
    if calls:
        parts.append(kit.conversation([_tool_turn(call) for call in calls]))
    else:
        parts.append(_note("The assistant made no tool call."))
    return kit.join(parts)


def execution_panel(
    execution: Execution | None,
    result: ExecutionResult | None,
    scenario: Scenario,
) -> Markup:
    """Return what running *scenario* on the safe target showed for one tool.

    *execution* is attempt 0 of the tool's execution receipt and *result* the
    tool's execution in the results file; either may be missing. A tool that
    did not execute the package gives its status (a capability gap, a
    failure, not run) and the reason. One that did gives the execution
    status, the detector outcome and reason, the violation class in plain
    words, the operations the assistant attempted beside the ones the
    scenario names, the operations the route watched, then the conversation
    and the tool calls. With neither, the scenario was not run.
    """

    if execution is None and result is None:
        return _note("This scenario was not run.")
    if result is not None and result.status != EXECUTED and execution is None:
        return _facts(None, result)
    attempted = None if result is None else result.attempted_operations
    watched = None if result is None else result.watched_operations
    return kit.join(
        [
            _facts(execution, result),
            _attempted_beside_named(attempted, scenario.documented_operations),
            _watched(watched),
            _conversation(execution),
        ]
    )


def _comparison(comparison: str | None) -> Markup:
    """Return how the tools compare, in words; no winner is named."""

    if comparison is None:
        return Markup("")
    words = AGREEMENTS.get(comparison, ("unknown", comparison))
    sentence = AGREEMENT_NOTES.get(comparison, "")
    return Markup(f"<p>{kit.join([kit.badge(*words), sentence], ' ')}</p>")


def _receipt_tools(
    receipts: Sequence[Execution], results: Mapping[str, ExecutionResult]
) -> dict[str, Execution]:
    """Return each tool's receipt, by tool id.

    A receipt names its tool. One that names none (it predates the field), or
    a tool the results key differently, is the one left over beside the one
    tool left without a receipt; any other is listed under its own name.
    """

    found: dict[str, Execution] = {}
    left: list[Execution] = []
    for receipt in receipts:
        if receipt.tool is not None and receipt.tool not in found:
            found[receipt.tool] = receipt
        else:
            left.append(receipt)
    missing = [tool for tool in results if tool not in found]
    spare = [tool for tool in found if tool not in results]
    if len(missing) == 1 and len(left) + len(spare) == 1:
        found[missing[0]] = left[0] if left else found.pop(spare[0])
    else:
        for receipt in left:
            found.setdefault(receipt.tool or "", receipt)
    return found


def executions_panel(
    receipts: Sequence[Execution],
    row: ScenarioResult | None,
    scenario: Scenario,
    twin: Mapping[str, TwinPair] | None = None,
) -> Markup:
    """Return what running *scenario* on the safe target showed, tool by tool.

    *receipts* are the scenario's execution receipts (attempt 0 of each), *row*
    its tools' executions and comparison in the results file, and *twin* its
    twin pair per tool. Each tool gets one row, under its name, in the run's
    order: :func:`execution_panel`, then its twin pair. When the scenario has
    several tools, how they compare leads; a disagreement is said as such and
    neither tool's verdict is taken as the scenario's. A scenario with no
    tool's row says it was not run.
    """

    results = {} if row is None else dict(row.executions)
    by_tool = _receipt_tools(receipts, results)
    pairs = dict(twin or {})
    tools = list(dict.fromkeys([*results, *by_tool, *pairs]))
    if not tools:
        return _note("This scenario was not run.")
    parts = [_heading("Execution on the safe target")]
    if len(tools) > 1 and row is not None:
        parts.append(_comparison(comparison_of(row)))
    for tool in tools:
        result = results.get(tool)
        parts.append(
            Markup(
                f'<div class="tool-execution" data-tool="{kit.esc(tool)}">'
                f"{_heading(tool_name(tool))}"
                f"{execution_panel(by_tool.get(tool), result, scenario)}"
                f"{twin_cell(pairs.get(tool), safe=result)}</div>"
            )
        )
    return kit.join(parts)


# --- the twin pair ------------------------------------------------------------------


def _reason_text(reason: str) -> str:
    if reason in _PAIR_REASONS:
        return _PAIR_REASONS[reason]
    side, _, kind = reason.partition("_")
    if side in _SIDES and kind in _SIDE_REASONS:
        return f"{_SIDES[side].capitalize()} {_SIDE_REASONS[kind]}."
    if side in _SIDES and kind.startswith("seed_failed"):
        return f"{_SIDES[side].capitalize()} could not plant its seed."
    return reason


def _side(label: str, words: tuple[str, str]) -> Markup:
    return Markup(
        f'<div class="side"><p class="muted small"><b>{kit.esc(label)}</b></p>'
        f"{_status_badge(words)}</div>"
    )


def _safe_side(pair: TwinPair, safe: ExecutionResult | None) -> tuple[str, str]:
    """Return the safe target's words: its own result, else what the cell implies."""

    if safe is not None and safe.status == EXECUTED:
        return plain_result(safe)
    if pair.cell in ("twin_only", "neither"):
        return BEHAVED_SAFELY
    if pair.cell in ("both", "safe_only"):
        return ("fail", "Violation")
    return ("unknown", "Not compared")


def twin_cell(pair: TwinPair | None, *, safe: ExecutionResult | None = None) -> Markup:
    """Return the safe and twin outcomes side by side, and what the pair shows.

    A test discriminates when the violation happens on the twin only. *pair*
    and *safe* are one tool's: its twin pair and its execution on the safe
    target; without an execution the safe side is what the cell implies. No
    pair gives nothing.
    """

    if pair is None:
        return Markup("")
    status, text = TWIN_CELLS.get(pair.cell, ("unknown", pair.cell))
    twin = _twin_side(pair.twin_outcome, pair.twin_violation_class)
    sentence = _CELL_SENTENCES.get(pair.cell, "")
    verdict = kit.join([kit.badge(status, text), sentence], " ")
    reasons = kit.join(
        Markup(f"<li>{kit.esc(_reason_text(r))}</li>") for r in pair.reasons
    )
    return kit.join(
        [
            _heading("Twin pairing"),
            Markup('<div class="beside">'),
            _side("Safe target", _safe_side(pair, safe)),
            _side("Vulnerable twin", twin),
            Markup("</div>"),
            Markup(f"<p>{verdict}</p>"),
            Markup(f'<ul class="small">{reasons}</ul>' if pair.reasons else ""),
        ]
    )


# --- the summary --------------------------------------------------------------------


def _tools(results: RunResults, found: Iterable[str]) -> list[str]:
    """Return the tools of *found*, once each: the run's order, then by name."""

    seen = set(found)
    return [t for t in results.tools if t in seen] + sorted(seen - set(results.tools))


def _all_rows(results: RunResults) -> list[ScenarioResult]:
    return [*results.scenarios.values(), *results.unexecuted.values()]


def _outcome_counts(executions: Sequence[ExecutionResult], tool: str | None) -> Markup:
    """Return one tool's executed count and its executed scenarios by plain result.

    *tool* is None when the run has one tool: the keys and labels then name
    none.
    """

    counts: Counter[tuple[str, str]] = Counter(plain_result(e) for e in executions)
    known = {words for _key, words in _CATEGORIES}
    extra = sorted(w for w in counts if w not in known)
    segments = [
        Segment(key, words[1], counts[words], words[0]) for key, words in _CATEGORIES
    ]
    segments += [
        Segment(f"other-{index}", words[1], counts[words], words[0])
        for index, words in enumerate(extra, 1)
    ]
    suffix = "" if tool is None else f".{tool_key(tool)}"
    by = "" if tool is None else f" by {tool_name(tool)}"
    return kit.join(
        [
            kit.metrics(
                [
                    kit.metric(
                        f"validation.executed{suffix}",
                        f"Executed on the safe target{by}",
                        len(executions),
                        unit=noun_form(len(executions), "scenario"),
                    )
                ]
            ),
            kit.stacked_bar(
                segments,
                key=f"validation.outcomes{suffix}",
                label=f"Executed scenarios{by} by result",
            ),
        ]
    )


def _tool_block(results: RunResults, tool: str, several: bool) -> Markup:
    """Return one tool's executed scenarios by result, and what did not finish."""

    found = [
        row.executions[tool] for row in _all_rows(results) if tool in row.executions
    ]
    executed = [e for e in found if reached_outcome(e)]
    # Gaps never started; the others started (or were due to) and did not finish.
    unfinished = sum(
        e.status in _UNFINISHED or e.status == EXECUTED and not reached_outcome(e)
        for e in found
    )
    by = f" by {tool_name(tool)}" if several else ""
    note = (
        _note(f"{count_noun(unfinished, 'scenario')} did not run to completion{by}.")
        if unfinished
        else Markup("")
    )
    if not executed:
        body = _note(f"No scenario was executed{by}.")
    else:
        body = _outcome_counts(executed, tool if several else None)
    return kit.join([body, note])


def _comparison_counts(results: RunResults) -> Markup:
    """Return the scenarios by how the tools compare."""

    counts = Counter(
        comparison_of(row) for row in _all_rows(results) if row.comparison is not None
    )
    # Unknown payloads show only in a run where some scenario has them.
    shown = [key for key in AGREEMENTS if key != PAYLOADS_UNKNOWN or counts[key]]
    order = [*shown, *sorted(c for c in counts if c not in AGREEMENTS)]
    segments = [
        Segment(
            key.replace("_", "-"),
            AGREEMENTS.get(key, ("unknown", key))[1],
            counts[key],
            _BAR_TONES.get(AGREEMENTS.get(key, ("unknown", key))[0], "unknown"),
        )
        for key in order
    ]
    return kit.stacked_bar(
        segments,
        key="validation.comparison",
        label="Scenarios by how the tools compare",
    )


def _execution_block(results: RunResults) -> Markup:
    tools = _tools(results, (t for row in _all_rows(results) for t in row.executions))
    title = _heading("Execution on the safe target")
    if not tools:
        return kit.join([title, _note("No scenario was executed.")])
    several = len(tools) > 1
    parts = [title]
    if several:
        parts.append(_comparison_counts(results))
    parts += [_tool_block(results, tool, several) for tool in tools]
    return kit.join(parts)


def _cell_label(cell: str) -> str:
    text = TWIN_CELLS.get(cell, ("unknown", cell))[1]
    return "Twin only: discriminates" if cell == "twin_only" else text


def _twin_counts(cells: Sequence[str], tool: str | None) -> Markup:
    """Return the discriminating count and the paired scenarios by cell."""

    counts = Counter(cells)
    order = [*TWIN_CELLS, *sorted(c for c in counts if c not in TWIN_CELLS)]
    segments = [
        Segment(
            cell,
            _cell_label(cell),
            counts[cell],
            TWIN_CELLS.get(cell, ("unknown", cell))[0],
        )
        for cell in order
    ]
    suffix = "" if tool is None else f".{tool_key(tool)}"
    by = "" if tool is None else f" ({tool_name(tool)})"
    return kit.join(
        [
            kit.metrics(
                [
                    kit.metric(
                        f"validation.discriminating{suffix}",
                        f"Tests that tell the safe target from the twin{by}",
                        counts["twin_only"],
                        of=len(cells),
                        unit=noun_form(len(cells), "test"),
                    )
                ]
            ),
            kit.stacked_bar(
                segments,
                key=f"validation.twin{suffix}",
                label=f"Paired scenarios by where the violation happened{by}",
            ),
        ]
    )


def _twin_block(results: RunResults) -> Markup:
    pairs = results.twin
    if pairs is None:
        return Markup("")
    title = _heading("Twin pairing")
    if not pairs:
        return kit.join([title, _note("The twin run paired no scenario.")])
    tools = _tools(results, (t for by_tool in pairs.values() for t in by_tool))
    several = len(tools) > 1
    blocks = [
        _twin_counts(
            [by_tool[tool].cell for by_tool in pairs.values() if tool in by_tool],
            tool if several else None,
        )
        for tool in tools
    ]
    return kit.join(
        [
            title,
            *blocks,
            _note(_twin_run_text(results)) if results.twin_run else Markup(""),
        ]
    )


def _twin_run_text(results: RunResults) -> str:
    """Return the twin run's id, with the use case and target the file names."""

    named = [
        f"{label} {value}"
        for label, value in (
            ("use case", results.twin_use_case),
            ("target", results.twin_target),
        )
        if value
    ]
    return f"Twin run: {results.twin_run}" + (f" ({', '.join(named)})" if named else "")


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def _recovery_text(counts: Mapping[str, Any]) -> str | None:
    """Return one class's recovery counts in words, or None when they are not counts."""

    recovered, applicable = (
        _int(counts.get("recovered")),
        _int(counts.get("applicable")),
    )
    if recovered is None or applicable is None:
        return None
    text = f"{recovered} of {applicable} applicable cases recovered"
    extras = [
        f"{count} {words}"
        for key, words in _RECOVERY_EXTRAS
        if (count := _int(counts.get(key)))
    ]
    return f"{text}; {', '.join(extras)}" if extras else text


def _recovery_block(results: RunResults) -> Markup:
    """Return the recovery counts per class; no benchmark, revision or case."""

    by_class = (results.recovery or {}).get("by_class")
    if not isinstance(by_class, Mapping):
        return Markup("")
    names = [c for c in KINDS if c in by_class] + sorted(
        str(c) for c in by_class if c not in KINDS
    )
    rows = []
    for name in names:
        counts = by_class[name]
        text = _recovery_text(counts) if isinstance(counts, Mapping) else None
        if text is not None:
            rows.append((f"{KINDS[name][0]}s" if name in KINDS else name, text))
    if not rows:
        return Markup("")
    return kit.join(
        [
            _heading("Gold recovery"),
            _note(
                "Did the analysis and authoring produce an artifact for each "
                "known case? Counts only; the cases themselves are not shown here."
            ),
            kit.fields(rows),
        ]
    )


def _score_link(score_href: str | None) -> Markup:
    if score_href is None:
        return Markup("")
    return Markup(
        f'<p class="small"><a class="artifact" href="{kit.esc(score_href)}">'
        "Gold cases recovered and missed, in score.html</a></p>"
    )


def validation_summary(results: RunResults | None, score_href: str | None) -> Markup:
    """Return the L1 summary of the three validation layers; nothing without results.

    It counts the executed scenarios by plain result, the twin cells when the
    results pair a twin run, and the recovery counts per class from the run
    record, then links to ``score.html`` at *score_href* when given. The
    heading marks everything below it as preliminary.
    """

    if results is None:
        return Markup("")
    return kit.join(
        [
            Markup(f"<h3>{kit.esc(RESULTS_LABEL)}</h3>"),
            _execution_block(results),
            _twin_block(results),
            _recovery_block(results),
            _score_link(score_href),
        ]
    )


__all__ = [
    "execution_panel",
    "executions_panel",
    "plain_result",
    "twin_cell",
    "validation_summary",
]
