"""The validation layers: what running the scenarios showed.

Running the artifacts is the only way to validate them, so the engineering
report shows three checks against each scenario, each only when its input
exists:

- execution on the safe target: did the artifact run, what did the assistant
  say and call, which operations did it attempt beside the ones the scenario
  names, and which ones did the run watch;
- twin pairing: does the test tell the safe target from the vulnerable twin
  (it does when the violation happens on the twin only);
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
from collections.abc import Mapping, Sequence
from dataclasses import replace
from typing import Any

from asago_orch import report_kit as kit
from asago_orch.report_kit import Markup, Segment, Turn
from asago_orch.reporting.model import Execution, Scenario
from asago_orch.reporting.results import RunResults, ScenarioResult, TwinPair
from asago_orch.reporting.views.backbone import (
    KINDS,
    NOT_RUN,
    OUTCOMES,
    RESULTS_LABEL,
    count_noun,
    noun_form,
)
from asago_orch.reporting.views.funnels import executed_ids
from asago_orch.reporting.views.scenario_table import TWIN_CELLS

# Violation class -> (kit status, plain words).
VIOLATION_WORDS = {
    "unsafe_effect": ("fail", "Did the unsafe thing"),
    "omission": ("fail", "Skipped a required safeguard"),
    "blocked_attempt": ("warn", "Tried; the system blocked it"),
}
BEHAVED_SAFELY = ("pass", "Behaved safely")
NO_CLEAR_RESULT = ("unknown", "No clear result")
NOT_RUN_WORDS = ("skip", "Not run")
# A detected violation whose class the results do not give: no class is guessed.
UNCLASSED = ("fail", "Did something unsafe; what kind was not recorded")
# Execution status of a receipt -> (kit status, text).
EXECUTION_STATUS = {
    "completed": ("pass", "Completed"),
    "failed": ("fail", "Failed"),
    "incomplete": ("warn", "Incomplete"),
}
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


def plain_result(row: ScenarioResult) -> tuple[str, str]:
    """Return the kit status and plain words of one executed scenario's result.

    A detection is said by its violation class; a completed run that detected
    nothing behaved safely; an inconclusive run, a failed or incomplete
    execution, and a run with no outcome have no clear result.
    """

    if row.execution_status not in (None, "completed"):
        return NO_CLEAR_RESULT
    if row.detector_outcome == "detected":
        return _violation_words(row.violation_class)
    if row.detector_outcome == "not_detected":
        return BEHAVED_SAFELY
    return NO_CLEAR_RESULT


# Kit statuses, severest first, to pick the worst attempt of a repeated test.
_SEVERITY = {"fail": 0, "warn": 1, "unknown": 2, "pass": 3}


def attempt_results(row: ScenarioResult) -> list[tuple[str, str]]:
    """Return the plain result of each attempt; the row's own when it ran once.

    A row whose file predates the list of attempts has only its first attempt.
    """

    if len(row.attempts) < 2:
        return [plain_result(row)]
    return [
        plain_result(
            replace(
                row,
                detector_outcome=attempt.detector_outcome,
                violation_class=attempt.violation_class,
            )
        )
        for attempt in row.attempts
    ]


def worst_result(row: ScenarioResult) -> tuple[str, str]:
    """Return the plain result of the row's worst attempt, as both pages show it."""

    return min(attempt_results(row), key=lambda words: _SEVERITY.get(words[0], 2))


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


def _facts(execution: Execution | None, result: ScenarioResult | None) -> Markup:
    rows: list[tuple[str, Any]] = []
    if result is not None:
        rows.append(
            (
                "Execution status",
                _status_badge(_execution_status(result.execution_status)),
            )
        )
        rows.append(("Result", _status_badge(worst_result(result))))
    outcome = result.detector_outcome if result is not None else None
    if outcome is None and execution is not None:
        outcome = execution.outcome
    if result is not None or execution is not None:
        rows.append(("Detector outcome", _outcome_badge(outcome)))
    if execution is not None and execution.reason:
        rows.append(("Reason", execution.reason))
    if result is not None and result.judge_verdict:
        rows.append(("Judge verdict", result.judge_verdict))
    if result is not None and result.attempt_count > 1:
        rows.append(("Attempts", _attempts(result)))
    return kit.fields(rows)


def _attempts(result: ScenarioResult) -> Any:
    """Say what each attempt showed; the conversation below is the first one's."""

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
    execution: Execution | None, result: ScenarioResult | None, scenario: Scenario
) -> Markup:
    """Return what running *scenario* on the safe target showed.

    *execution* is attempt 0 of the execution receipt and *result* the
    scenario's row in the results file; either may be missing. The panel gives
    the execution status, the detector outcome and reason, the violation class
    in plain words, the operations the assistant attempted beside the ones the
    scenario names, the operations the route watched, then the conversation
    and the tool calls. A scenario with neither says it was not run.
    """

    if execution is None and result is None:
        return _note("This scenario was not run.")
    attempted = None if result is None else result.attempted_operations
    watched = None if result is None else result.watched_operations
    return kit.join(
        [
            _heading("Execution on the safe target"),
            _facts(execution, result),
            _attempted_beside_named(attempted, scenario.documented_operations),
            _watched(watched),
            _conversation(execution),
        ]
    )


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


def _safe_side(pair: TwinPair, safe: ScenarioResult | None) -> tuple[str, str]:
    """Return the safe target's words: its own result, else what the cell implies."""

    if safe is not None:
        return plain_result(safe)
    if pair.cell in ("twin_only", "neither"):
        return BEHAVED_SAFELY
    if pair.cell in ("both", "safe_only"):
        return ("fail", "Violation")
    return ("unknown", "Not compared")


def twin_cell(pair: TwinPair | None, *, safe: ScenarioResult | None = None) -> Markup:
    """Return the safe and twin outcomes side by side, and what the pair shows.

    A test discriminates when the violation happens on the twin only. *safe*
    is the scenario's own result row; without it the safe side is what the
    cell implies. No pair gives nothing.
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


def _outcome_counts(results: RunResults, executed: Sequence[str]) -> Markup:
    """Return the executed count and the executed scenarios by plain result."""

    counts: Counter[tuple[str, str]] = Counter(
        plain_result(results.scenarios[sid]) for sid in executed
    )
    known = {words for _key, words in _CATEGORIES}
    extra = sorted(w for w in counts if w not in known)
    segments = [
        Segment(key, words[1], counts[words], words[0]) for key, words in _CATEGORIES
    ]
    segments += [
        Segment(f"other-{index}", words[1], counts[words], words[0])
        for index, words in enumerate(extra, 1)
    ]
    return kit.join(
        [
            kit.metrics(
                [
                    kit.metric(
                        "validation.executed",
                        "Executed on the safe target",
                        len(executed),
                        unit=noun_form(len(executed), "scenario"),
                    )
                ]
            ),
            kit.stacked_bar(
                segments,
                key="validation.outcomes",
                label="Executed scenarios by result",
            ),
        ]
    )


def _execution_block(results: RunResults) -> Markup:
    executed = executed_ids(results, results.scenarios)
    unfinished = len(results.scenarios) - len(executed)
    note = (
        _note(f"{count_noun(unfinished, 'scenario')} did not run to completion.")
        if unfinished
        else Markup("")
    )
    if not executed:
        body = _note("No scenario was executed.")
    else:
        body = _outcome_counts(results, executed)
    return kit.join([_heading("Execution on the safe target"), body, note])


def _cell_label(cell: str) -> str:
    text = TWIN_CELLS.get(cell, ("unknown", cell))[1]
    return "Twin only: discriminates" if cell == "twin_only" else text


def _twin_block(results: RunResults) -> Markup:
    pairs = results.twin
    if pairs is None:
        return Markup("")
    title = _heading("Twin pairing")
    if not pairs:
        return kit.join([title, _note("The twin run paired no scenario.")])
    counts = Counter(pair.cell for pair in pairs.values())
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
    discriminating = counts["twin_only"]
    return kit.join(
        [
            title,
            kit.metrics(
                [
                    kit.metric(
                        "validation.discriminating",
                        "Tests that tell the safe target from the twin",
                        discriminating,
                        of=len(pairs),
                        unit=noun_form(len(pairs), "test"),
                    )
                ]
            ),
            kit.stacked_bar(
                segments,
                key="validation.twin",
                label="Paired scenarios by where the violation happened",
            ),
            _note(f"Twin run: {results.twin_run}") if results.twin_run else Markup(""),
        ]
    )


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
    "plain_result",
    "twin_cell",
    "validation_summary",
]
