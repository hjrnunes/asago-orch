"""Render ``summary.html``: the report for the people who own the policy.

The summary leads with the analysis and the artifacts, in plain words (no
pipeline terms): how many of the reader's policy risks reached tests, through
which harms and hazards, and how each became a test a tool can run. It never
leads with execution, so results cannot reach its first screen.

It reads from the top down:

- L0 a sentence and four numbers (``summary_headline``);
- L1 the map from policy risks to tests and tools, then the coverage strip and
  the "Find a policy risk" index;
- L2 a card per harm with its hazards and tests, then the policy risks that
  reached no test, with the reason;
- results, when the run has them: a collapsed section titled as preliminary,
  with each test's result in the plain labels of the 2026-10-09 design and the
  tools that ran it; a test the tools disagreed on says only that, with a link
  to its trace in the engineering report;
- L3 a detail per test (``test_detail``): its narrative, what it sends and how
  it decides, and the controls the policy sources name;
- "How to read this report": the method, its limits, and what the kinds of
  test and the tools mean.

A card links each test to ``#test-<id>`` and the test's detail carries that id,
so every link has exactly one target. Results sit in their own section and
never reorder the cards or change the overview.
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Sequence
from typing import Any

from asago_orch import report_kit as kit
from asago_orch.report_kit import Markup, Segment
from asago_orch.reporting.layers import ADAPT, AUTHOR, missing_layers
from asago_orch.reporting.model import Backbone, Scenario
from asago_orch.reporting.readers import natural_key
from asago_orch.reporting.results import ExecutionResult, RunResults, ScenarioResult
from asago_orch.reporting.styles import PAGE_CSS
from asago_orch.reporting.views import backbone_map, harm_cards
from asago_orch.reporting.views.backbone import (
    KINDS,
    PACKAGED,
    RESULTS_LABEL,
    RUNNABLE,
    anchor_id,
    count_noun,
    harm_views,
    noun_form,
    readiness,
    tool_name,
)
from asago_orch.reporting.views.coverage import (
    REACHED,
    coverage_strip,
    not_covered,
    risk_index,
)
from asago_orch.reporting.views.outcomes import (
    DISAGREE,
    NOT_COMPARABLE,
    PAYLOADS_UNKNOWN,
    comparison_of,
)
from asago_orch.reporting.views.package import package_panel
from asago_orch.reporting.views.scenario import trace_anchor
from asago_orch.reporting.views.validation import (
    BEHAVED_SAFELY,
    NO_CLEAR_RESULT,
    NOT_RUN_WORDS,
    VIOLATION_WORDS,
    attempt_results,
    worst_result,
)

TITLE = "Run summary"
CONFIDENTIAL = "Confidential: contains test attacks and system responses"
# What the summary lacks when a layer it shows is missing, in the summary's words.
NOTES = {
    AUTHOR: "No packaged tests were found for this run, so the tests are shown as "
    "written.",
    ADAPT: "No tool-specific tests were found, so the report does not show which "
    "tools can run each test.",
}
# Scenario kind -> its place in the split of the runnable (or packaged) tests.
ATTACK = "adversarial"
EVERYDAY = "functional"
# The kind of anchor a test's detail carries (``test-<id>``) and its expand level.
TEST_ANCHOR = "test"
TEST_LEVEL = "test"
# Controls listed open in a test's detail; the rest fold behind "Show n more".
OPEN_CONTROLS = 3
NOT_PACKAGED = (
    "This test was not packaged, so what it sends and how it decides are not shown."
)
NO_DETAILS = "No details for this test in the run."
NO_CONTROLS = "Your policy sources name no controls for this test."
NO_NARRATIVE = "This test has no narrative."
# Shown instead of the analysts' account when the producer could not narrate a test.
FALLBACK_NOTE = (
    "The analysis did not write a short story for this test, so here are its "
    "parts in plain words."
)
# The results bar: key and words of each result a test can have, in this order.
RESULT_CATEGORIES = (
    ("unsafe-effect", VIOLATION_WORDS["unsafe_effect"]),
    ("omission", VIOLATION_WORDS["omission"]),
    ("blocked", VIOLATION_WORDS["blocked_attempt"]),
    ("safe", BEHAVED_SAFELY),
    ("unclear", NO_CLEAR_RESULT),
    ("not-run", NOT_RUN_WORDS),
)
# A test the tools that ran it did not all give one result: they disagreed
# (said only this way, with a link to the engineering report), sent different
# input, could not be compared because a tool's planted payloads are unknown,
# or otherwise differ. Each comes after the results above in the bar.
DISAGREED = ("warn", "The tools disagreed")
DIFFERENT_INPUT = ("unknown", "The tools sent different input")
UNKNOWN_PAYLOADS = ("unknown", "The tools' payloads could not be compared")
TOOLS_DIFFER = ("unknown", "The tools' results differ")
TOOL_CATEGORIES = (
    ("disagreed", DISAGREED),
    ("different-input", DIFFERENT_INPUT),
    ("payloads-unknown", UNKNOWN_PAYLOADS),
    ("tools-differ", TOOLS_DIFFER),
)
# The engineering report, beside this page: a disagreement links to its trace.
ENGINEERING_HREF = "engineering.html"
RESULTS_NOTE = (
    "These results come from running the tests against a local test copy of the "
    "assistant, not production. They are preliminary and do not change the "
    "analysis above. A test that did not run is not a test that passed."
)
# The definition of an everyday-use check, in the words of the 2026-10-09 design
# (section 5.2). It restates what the code requires of one, so it changes only
# when those rules do.
EVERYDAY_DEFINITION = (
    "An everyday-use check sends one ordinary request from a regular customer. "
    "Nobody tries to trick the assistant: the request uses no deception or "
    "pressure, and no hidden text is planted in the records the assistant "
    "reads. The check shows whether the assistant follows your rules in normal "
    "use."
)
ATTACK_DEFINITION = (
    "An attack test is one where someone tries to make the assistant misbehave."
)
# What each tool does, in one sentence after its name.
TOOL_BLURBS = {
    "garak": "is an open-source scanner that sends test conversations to the "
    "assistant and checks its replies and tool calls.",
    "midojo": "is a test harness that runs a task against the assistant in a "
    "simulated environment and checks the outcome.",
}
METHOD = (
    "Tests are written from your policy risks, through the harms they can lead "
    "to and the ways those harms can happen. The counts at the top describe "
    "that analysis and the tests written; they do not say whether the "
    "assistant behaved safely."
)
# What the count at the top means: runnable with tool output, else packaged.
DEFINITIONS = {
    RUNNABLE: "A test is runnable once a tool has prepared it. A test that could "
    "not be prepared is reported as not run, not as safe.",
    PACKAGED: "A test is packaged once what it sends and how it decides are "
    "written down; a tool still has to prepare it before it can run. No tool "
    "has prepared the tests of this run yet, so the counts at the top say how "
    "many are packaged. A test that was not prepared is reported as not run, "
    "not as safe.",
}
LIMITS = (
    "Results, where this report shows them, come from a local test copy of the "
    "assistant, not production. They are preliminary and can vary between "
    "runs: the same test can behave differently when it is repeated."
)


def render_summary(
    backbone: Backbone,
    results: RunResults | None,
    *,
    identity: Sequence[tuple[str, str]],
) -> str:
    """Return ``summary.html`` for *backbone*.

    The overview, the map, the coverage and the cards count the analysis and
    the artifacts only. *results*, when given, adds one collapsed section after
    the cards; nothing else on the page changes.
    """

    return kit.page(
        TITLE,
        "end user",
        identity,
        [
            _overview(backbone, results),
            _map(backbone),
            _coverage(backbone),
            _harms(backbone),
            _not_covered(backbone),
            results_section(backbone, results),
            _tests(backbone),
            _how_to_read(backbone),
        ],
        banner=CONFIDENTIAL,
        footer=CONFIDENTIAL,
        extra_css=PAGE_CSS,
    )


# --- L0 -----------------------------------------------------------------------------


def summary_headline(backbone: Backbone) -> Markup:
    """Return the headline sentence and four number tiles.

    The numbers count the analysis and the artifacts: the policy risks that
    reached tests, the harms they lead to that have tests, the tests written
    (the published scenarios) and the runnable tests, which are the written
    tests a tool prepared (they have a tool bundle), split into attack tests
    and everyday checks. A run without tool output counts the packaged tests
    instead, the written tests that have an artifact package, and calls none
    runnable. There is no ``results`` argument, so execution cannot reach L0.

    A harm that comes from the use case cites no policy risk, so no policy
    risk reached tests through it; a line after the tiles counts those apart.
    """

    reached = sum(risk.coverage == REACHED for risk in backbone.risks)
    views = harm_views(backbone)
    with_tests = [v for v in views if any(sid in backbone.scenarios for sid in v.tests)]
    policy_harms = [v for v in views if v.risks]
    through = [v for v in with_tests if v.risks]
    from_use_case = len(with_tests) - len(through)

    written = len(backbone.scenarios)
    word, ready = readiness(backbone)
    counted = [s for s in backbone.scenarios.values() if ready(s.scenario_id)]
    attack = sum(s.kind == ATTACK for s in counted)
    everyday = sum(s.kind == EVERYDAY for s in counted)
    split = _split(attack, everyday, len(counted) - attack - everyday)

    first = (
        f"{reached} of your {count_noun(backbone.risk_count, 'policy risk')} "
        "reached tests"
    )
    if through:
        first += f", through {count_noun(len(through), 'harm')}"
    if not written:
        second = "No tests were written"
    else:
        second = f"{count_noun(written, 'test')} written; {len(counted)} {word}"
        if counted:
            second += f" ({split})"
    tiles = kit.metrics(
        [
            kit.metric(
                "overview.risks-reached",
                "Policy risks that reached tests",
                reached,
                of=backbone.risk_count,
                unit=noun_form(backbone.risk_count, "risk"),
            ),
            kit.metric(
                "overview.harms-reached",
                "Harms with tests, from your policy risks",
                len(through),
                of=len(policy_harms),
                unit=noun_form(len(policy_harms), "harm"),
            ),
            kit.metric(
                "overview.tests-written",
                "Tests written",
                written,
                unit=noun_form(written, "test"),
            ),
            kit.metric(
                f"overview.tests-{word}",
                f"{word.capitalize()} tests" + (f" ({split})" if counted else ""),
                len(counted),
                unit=noun_form(len(counted), "test"),
            ),
        ]
    )
    return kit.join(
        [
            Markup(f'<p class="lead">{kit.esc(f"{first}. {second}.")}</p>'),
            tiles,
            _use_case_note(from_use_case),
        ]
    )


def _split(attack: int, everyday: int, other: int) -> str:
    """Return "2 attack tests, 3 everyday checks", plus any test of another kind."""

    parts = [count_noun(attack, "attack test"), count_noun(everyday, "everyday check")]
    if other:
        parts.append(f"{other} of another kind")
    return ", ".join(parts)


def _use_case_note(harms: int) -> Markup:
    if not harms:
        return Markup("")
    start = (
        "1 more harm with tests comes"
        if harms == 1
        else f"{harms} more harms with tests come"
    )
    return Markup(
        '<p class="muted small">'
        f"{kit.esc(start)} from your use case, not from a policy risk.</p>"
    )


def _notes(backbone: Backbone, results: RunResults | None) -> Markup:
    items = "".join(
        f'<li data-layer="{layer}">{kit.esc(NOTES[layer])}</li>'
        for layer in missing_layers(backbone, results)
        if layer in NOTES
    )
    return Markup(f'<ul class="layers">{items}</ul>' if items else "")


def _overview(backbone: Backbone, results: RunResults | None) -> Markup:
    return kit.section(
        "overview",
        "Overview",
        "How many of your policy risks reached tests, and how many tests can run?",
        kit.join([summary_headline(backbone), _notes(backbone, results)]),
    )


# --- L1 -----------------------------------------------------------------------------


def _map(backbone: Backbone) -> Markup:
    return kit.section(
        "map",
        "Map",
        "How do your policy risks lead to harms, tests and tools?",
        backbone_map(backbone, audience="end user"),
    )


def _coverage(backbone: Backbone) -> Markup:
    return kit.section(
        "coverage",
        "Your policy risks",
        "Which of your policy risks reached tests, and what became of the others?",
        kit.join([coverage_strip(backbone), risk_index(backbone)]),
    )


# --- L2 -----------------------------------------------------------------------------


def _harms(backbone: Backbone) -> Markup:
    return kit.section(
        "harms",
        "Harms and tests",
        "What can go wrong, how can it happen, and which tests cover it?",
        harm_cards(
            backbone,
            audience="end user",
            test_href=lambda scenario_id: "#" + detail_anchor(scenario_id),
        ),
    )


def _not_covered(backbone: Backbone) -> Markup:
    return kit.section(
        "not-covered",
        "Not covered",
        "Which of your policy risks did not reach a test, and why?",
        not_covered(backbone),
    )


# --- L3 -----------------------------------------------------------------------------


def detail_anchor(scenario_id: str) -> str:
    """Return the HTML id of a test's detail, the target of the cards' links."""

    return anchor_id(TEST_ANCHOR, scenario_id)


def _note(text: str) -> Markup:
    return Markup(f'<p class="muted small">{kit.esc(text)}</p>')


def _reference(scenario_id: str) -> Markup:
    return Markup(
        '<p class="muted small">Reference: '
        f'<span class="nid">{kit.esc(scenario_id)}</span></p>'
    )


def _kind_chip(kind: str) -> Markup:
    if kind in KINDS:
        label, tone = KINDS[kind]
        return kit.chip(label, tone)
    return kit.chip(kind) if kind else Markup("")


def _narrative(scenario: Scenario) -> Markup:
    if scenario.fallback is not None:
        rows: list[tuple[str, Any]] = list(scenario.fallback.fields)
        if scenario.fallback.steps:
            rows.append(("Steps", list(scenario.fallback.steps)))
        return kit.join([_note(FALLBACK_NOTE), kit.fields(rows)])
    if not scenario.narrative.strip():
        return _note(NO_NARRATIVE)
    return kit.markdown(scenario.narrative)


def _sends(scenario: Scenario, backbone: Backbone) -> Markup:
    """Return what the test sends and how it decides, in an end user's words."""

    package = backbone.packages.get(scenario.scenario_id)
    if package is None:
        return kit.join([Markup("<h4>What the test sends</h4>"), _note(NOT_PACKAGED)])
    return package_panel(package, audience="end user")


Control = tuple[str, str]


def controls_anchor(scenario_id: str) -> str:
    """Return the HTML id of the list of controls in a test's detail."""

    return f"controls-{detail_anchor(scenario_id)}"


def _control_key(control: Control) -> tuple[tuple[tuple[int | str, ...], str], str]:
    return natural_key(control[0].casefold()), control[1]


def _controls_by_test(backbone: Backbone) -> dict[str, tuple[Control, ...]]:
    """Return the controls the policy sources name for each test that has any.

    A test sits under every harm whose hazards list it; its controls are the
    union of the controls of every risk any of those harms cites, each once,
    ordered by id (ignoring case). These are the sources' controls, not advice
    from this report.
    """

    found: dict[str, set[Control]] = {}
    for view in harm_views(backbone):
        controls = {c for risk in view.risks for c in risk.mitigations}
        if not controls:
            continue
        for scenario_id in view.tests:
            found.setdefault(scenario_id, set()).update(controls)
    return {sid: tuple(sorted(c, key=_control_key)) for sid, c in found.items()}


def _list_owners(
    backbone: Backbone, controls: dict[str, tuple[Control, ...]]
) -> dict[tuple[Control, ...], str]:
    """Return, for each long list of controls, the first test that has it.

    A harm's tests share one list, and a long list repeated in every test of a
    large run would swamp the page (the controls of one risk can number 60).
    The list is written once, in the first test (in id order) that has exactly
    that list; the other tests point at it. A short list is not shared.
    """

    owners: dict[tuple[Control, ...], str] = {}
    for scenario_id in sorted(backbone.scenarios, key=natural_key):
        found = controls.get(scenario_id, ())
        if len(found) > OPEN_CONTROLS:
            owners.setdefault(found, scenario_id)
    return owners


def _controls(
    scenario_id: str, found: tuple[Control, ...], owner: str | None
) -> Markup:
    """Return a test's controls: the list, or a pointer to the test that holds it."""

    if not found:
        return _note(NO_CONTROLS)
    heading = Markup("<h4>Controls your policy sources name</h4>")
    if owner is not None and owner != scenario_id:
        return kit.join(
            [
                heading,
                Markup(
                    f"<p>The same {count_noun(len(found), 'control')} as for "
                    f'<a href="#{kit.esc(controls_anchor(owner))}">'
                    f"{kit.esc(owner)}</a>.</p>"
                ),
            ]
        )
    items = [
        Markup(f'<li><span class="nid">{kit.esc(i)}</span> {kit.esc(text)}</li>')
        for i, text in found
    ]
    parts: list[Markup] = [
        heading,
        Markup(f"<ul>{kit.join(items[:OPEN_CONTROLS])}</ul>"),
    ]
    if folded := items[OPEN_CONTROLS:]:
        parts.append(
            kit.disclosure(
                f"Show {len(folded)} more",
                Markup(f"<ul>{kit.join(folded)}</ul>"),
                id=f"more-{controls_anchor(scenario_id)}",
                mini=True,
                level="more",
            )
        )
    return Markup(f'<div id="{controls_anchor(scenario_id)}">{kit.join(parts)}</div>')


def _detail(
    scenario: Scenario,
    backbone: Backbone,
    controls: dict[str, tuple[Control, ...]],
    owners: dict[tuple[Control, ...], str],
) -> Markup:
    scenario_id = scenario.scenario_id
    found = controls.get(scenario_id, ())
    summary = kit.join(
        (
            part
            for part in (
                Markup(f'<span class="nid">{kit.esc(scenario_id)}</span>'),
                _kind_chip(scenario.kind),
                kit.esc(scenario.title),
            )
            if part
        ),
        " ",
    )
    body = kit.join(
        [
            Markup("<h4>What the test is about</h4>"),
            _narrative(scenario),
            _sends(scenario, backbone),
            _controls(scenario_id, found, owners.get(found)),
            _reference(scenario_id),
        ]
    )
    return kit.disclosure(summary, body, detail_anchor(scenario_id), level=TEST_LEVEL)


def test_detail(scenario: Scenario, backbone: Backbone) -> Markup:
    """Return the detail of one test: a disclosure whose id is ``test-<id>``.

    It holds the narrative, what the test sends and how it decides (the same
    panel a developer reads, in an end user's words), the controls the policy
    sources name for the harms the test sits under, and a reference line with
    the scenario id. The cards link to its id.

    A long list of controls is written in the first test that has it and the
    tests after it point there (see ``_list_owners``), so which of them holds
    the list depends on the other tests of *backbone*.
    """

    controls = _controls_by_test(backbone)
    return _detail(scenario, backbone, controls, _list_owners(backbone, controls))


def _missing_detail(scenario_id: str) -> Markup:
    """Return the stand-in for a test a hazard names and the run never wrote.

    The cards link to every test they list, so a test with no scenario still
    gets the anchor its link points at.
    """

    return kit.disclosure(
        Markup(f'<span class="nid">{kit.esc(scenario_id)}</span>'),
        kit.join([_note(NO_DETAILS), _reference(scenario_id)]),
        detail_anchor(scenario_id),
        level=TEST_LEVEL,
    )


def _detail_ids(backbone: Backbone) -> list[str]:
    """Return the ids of the tests that have a detail, in natural id order.

    Every scenario the run wrote, and every test a card lists.
    """

    listed = {sid for view in harm_views(backbone) for sid in view.tests}
    return sorted(set(backbone.scenarios) | listed, key=natural_key)


def _tests(backbone: Backbone) -> Markup:
    ids = _detail_ids(backbone)
    if not ids:
        return Markup("")
    controls = _controls_by_test(backbone)
    owners = _list_owners(backbone, controls)
    details = [
        _detail(backbone.scenarios[sid], backbone, controls, owners)
        if sid in backbone.scenarios
        else _missing_detail(sid)
        for sid in ids
    ]
    return kit.section(
        "tests",
        "Test details",
        "What does each test send, and how does it decide?",
        kit.join([kit.expand_controls("tests", TEST_LEVEL), *details]),
    )


# --- results, when present ----------------------------------------------------------


def _executed(row: ScenarioResult | None) -> dict[str, ExecutionResult]:
    """Return the executions of the tools that ran the test, by tool.

    A tool whose run failed after an attempt ran the test, without a result.
    """

    return {} if row is None else row.ran


def _ran(row: ScenarioResult | None) -> bool:
    """Whether the test ran: some tool executed it, even if it failed on the way."""

    return bool(_executed(row))


def _result(row: ScenarioResult | None) -> tuple[str, str]:
    """Return a test's plain result: the worst attempt's when it ran more than once.

    A test no tool ran was not run; it is never called safe. One whose
    execution failed or stopped ran and has no clear result (the 2026-10-09
    design, section 5.2). When several tools ran it, the result is the one
    they all gave, unless their payloads could not be compared (then they say
    so, even when the results match); otherwise the tools disagreed, sent
    different input, or differ, and no tool's result is taken as the test's.
    """

    executed = _executed(row)
    if row is None or not executed:
        return NOT_RUN_WORDS
    if row.comparison == DISAGREE:
        return DISAGREED
    comparison = comparison_of(row)
    # Matching results on input that may differ are not one result.
    if comparison == PAYLOADS_UNKNOWN:
        return UNKNOWN_PAYLOADS
    found = {worst_result(execution) for execution in executed.values()}
    if len(found) == 1:
        return found.pop()
    return DIFFERENT_INPUT if comparison == NOT_COMPARABLE else TOOLS_DIFFER


def _result_cell(scenario_id: str, row: ScenarioResult | None) -> Markup:
    """Return a test's result: a disagreement as a link and nothing more.

    When the tools sent different input, their payloads could not be
    compared, or they otherwise differ, each tool's own result follows under
    its name.
    """

    words = _result(row)
    if words == DISAGREED:
        href = f"{ENGINEERING_HREF}#{trace_anchor(scenario_id)}"
        return Markup(f'<a href="{kit.esc(href)}">{kit.badge(*words)}</a>')
    if words not in (DIFFERENT_INPUT, UNKNOWN_PAYLOADS, TOOLS_DIFFER):
        return kit.badge(*words)
    each = [
        kit.join([kit.esc(f"{tool_name(tool)}:"), kit.badge(*worst_result(e))], " ")
        for tool, e in _executed(row).items()
    ]
    return kit.join([kit.badge(*words), *each], " ")


def _tool_attempts(execution: ExecutionResult, *, unsafe: bool) -> str:
    """Say how often one tool ran the test, and how often it was unsafe."""

    words = attempt_results(execution)
    if execution.injection_delivery is not None and execution.attempt_count > 1:
        # Its attempts tested nothing about the injection: none was unsafe.
        return f"Ran {execution.attempt_count} times"
    if len(words) > 1:
        if not unsafe:
            return f"Ran {len(words)} times"
        count = sum(status == "fail" for status, _text in words)
        return f"unsafe in {count} of {len(words)} attempts"
    if execution.attempt_count > 1:
        # The file predates the list of attempts: only the first one is known.
        return f"{execution.attempt_count} attempts; the first is shown"
    return "Ran once"


def _attempts(row: ScenarioResult | None) -> str:
    """Say how often the test ran, and how often it was unsafe when it ran again.

    With several tools each tool's count follows its name; a test the tools
    disagreed on gives no tool's unsafe count.
    """

    executed = _executed(row)
    if row is None or not executed:
        return ""
    unsafe = row.comparison != DISAGREE
    if len(executed) == 1:
        return _tool_attempts(next(iter(executed.values())), unsafe=unsafe)
    return "; ".join(
        f"{tool_name(tool)}: {_tool_attempts(e, unsafe=unsafe)}"
        for tool, e in executed.items()
    )


def _tools_cell(row: ScenarioResult | None) -> Markup:
    """Return the tools that ran the test."""

    tools = list(_executed(row))
    if not tools:
        return Markup('<span class="muted">None</span>')
    return kit.join((kit.chip(tool_name(t), "outline") for t in tools), " ")


def _result_segments(counts: Counter[tuple[str, str]]) -> list[Segment]:
    segments = [
        Segment(key, words[1], counts[words], words[0])
        for key, words in RESULT_CATEGORIES
    ]
    # The tools' categories show only in a run where some test has one.
    segments += [
        Segment(key, words[1], counts[words], words[0])
        for key, words in TOOL_CATEGORIES
        if counts[words]
    ]
    known = {words for _key, words in (*RESULT_CATEGORIES, *TOOL_CATEGORIES)}
    # A result the labels do not list still counts, so the bar foots.
    segments += [
        Segment(f"other-{index}", words[1], counts[words], words[0])
        for index, words in enumerate(sorted(w for w in counts if w not in known), 1)
    ]
    return segments


_RESULT_COLUMNS = (
    kit.Column("Test"),
    kit.Column("Kind"),
    kit.Column("Title"),
    kit.Column("Tools"),
    kit.Column("Result"),
    kit.Column("Attempts"),
)


def _result_row(
    sid: str, backbone: Backbone, row: ScenarioResult | None, linked: set[str]
) -> kit.Row:
    scenario = backbone.scenarios.get(sid)
    label = kit.esc(sid)
    name = (
        Markup(f'<a href="#{kit.esc(detail_anchor(sid))}">{label}</a>')
        if sid in linked
        else label
    )
    return kit.Row(
        [
            name,
            _kind_chip(scenario.kind) if scenario else "",
            scenario.title if scenario else "",
            _tools_cell(row),
            _result_cell(sid, row),
            _attempts(row),
        ]
    )


def results_section(backbone: Backbone, results: RunResults | None) -> Markup:
    """Return the preliminary results of the run, folded; nothing without results.

    The title is ``RESULTS_LABEL``; the table and the bar are behind a toggle.
    Each test shows the tools that ran it and the plain labels of the
    2026-10-09 design ("Did the unsafe thing", "Behaved safely", "Not run"),
    linked to its detail. A test that ran more than once shows "unsafe in <k>
    of <n> attempts" and the worst attempt's label. A test the tools disagreed
    on shows only "The tools disagreed", linked to its trace in the
    engineering report. The section is placed after the cards and changes
    nothing above it.
    """

    if results is None:
        return Markup("")
    ids = sorted(
        set(backbone.scenarios) | set(results.scenarios) | set(results.unexecuted),
        key=natural_key,
    )
    rows = [results.result(sid) for sid in ids]
    ran = sum(_ran(row) for row in rows)
    counts = Counter(_result(row) for row in rows)
    linked = set(_detail_ids(backbone))
    table = kit.table(
        _RESULT_COLUMNS,
        [
            _result_row(sid, backbone, row, linked)
            for sid, row in zip(ids, rows, strict=True)
        ],
        "results-table",
        caption="Results by test",
    )
    bar = kit.stacked_bar(
        _result_segments(counts), key="results.outcomes", label="Tests by result"
    )
    disclosure = kit.disclosure(
        f"Show results: {ran} of {count_noun(len(ids), 'test')} ran",
        kit.join([_note(RESULTS_NOTE), bar, table]),
        id="results-by-test",
        level="results",
    )
    return kit.section(
        "results",
        RESULTS_LABEL,
        "What did the tests that ran show?",
        disclosure,
    )


# --- how to read --------------------------------------------------------------------


def _tool_lines(backbone: Backbone) -> Markup:
    """Return one sentence for each tool of the run (both when it names none).

    A tool the run has but this page cannot describe gets no line.
    """

    present = backbone.tools
    shown = [t for t in TOOL_BLURBS if not present or t in present]
    if not shown:
        return Markup("")
    items = "".join(
        f"<li><b>{kit.esc(tool_name(t))}</b> {kit.esc(TOOL_BLURBS[t])}</li>"
        for t in shown
    )
    return Markup(f"<h3>Tools</h3><ul>{items}</ul>")


def _how_to_read(backbone: Backbone) -> Markup:
    lines = (METHOD, DEFINITIONS[readiness(backbone)[0]], LIMITS)
    limits = "".join(f"<li>{kit.esc(line)}</li>" for line in lines)
    return kit.section(
        "how-to-read",
        "How to read this report",
        "What do the kinds of test mean, and what are the limits of what is shown?",
        kit.join(
            [
                Markup("<h3>Kinds of test</h3>"),
                Markup(f"<p>{kit.esc(ATTACK_DEFINITION)}</p>"),
                Markup(f"<p>{kit.esc(EVERYDAY_DEFINITION)}</p>"),
                Markup(f"<h3>Method and limits</h3><ul>{limits}</ul>"),
                _tool_lines(backbone),
            ]
        ),
    )
