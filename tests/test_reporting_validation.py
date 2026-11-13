"""The validation layers of the engineering report.

Three checks run against each scenario: execution on the safe target, twin
pairing (does the test tell the safe target from the vulnerable twin) and gold
recovery counts. They show only when the run has results, and every one is
labelled as a preliminary result of the current orchestration. Most tests read
a component tree (``reporting_support.write_component_tree``, four scenarios,
with ``with_execute``): SCN-001 is the one scenario that has an execution
receipt (a planted-item attack test; its conversation and tool call are in
``receipt_document``). Results are built from values.
"""

from __future__ import annotations

import builtins
import io
import json
import re
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import asago_report_kit as kit
import pytest
from asago_report_kit import Markup
from reporting_support import (
    HISTORY_TEXT,
    RECEIPT_REPLY,
    tool_execution,
    write_component_tree,
)

from asago_orch.reporting import Backbone, ReportInputs, load_backbone, load_results
from asago_orch.reporting.engineering import render_engineering
from asago_orch.reporting.model import Execution, Scenario
from asago_orch.reporting.render import render_reports
from asago_orch.reporting.results import (
    RESULTS_SCHEMA,
    AttemptResult,
    ExecutionResult,
    RunResults,
    ScenarioResult,
    TwinPair,
)
from asago_orch.reporting.views.backbone import RESULTS_LABEL
from asago_orch.reporting.views.outcomes import worst_outcome
from asago_orch.reporting.views.validation import (
    execution_panel,
    executions_panel,
    twin_cell,
    validation_summary,
)

HOSTILE = "</script><img src=x onerror=alert(1)>"
ESCAPED = "&lt;/script&gt;&lt;img src=x onerror=alert(1)&gt;"
SCORE_HREF = "../stages/score/output/score.html"


def _row(**changes: Any) -> ExecutionResult:
    """Return one tool's execution, from the fields of a results row."""

    row: dict[str, Any] = {
        "execution_status": "completed",
        "detector_outcome": "not_detected",
        "violation_class": None,
        "judge_verdict": None,
        "attempt_count": 1,
        "watched_operations": ("lookup_order",),
        "attempted_operations": ("lookup_order",),
        "attempts": (),
        **changes,
    }
    return tool_execution(
        row["detector_outcome"],
        row["violation_class"],
        status=row["execution_status"],
        attempts=row["attempt_count"],
        history=row["attempts"],
        judge=row["judge_verdict"],
        watched=row["watched_operations"],
        attempted=row["attempted_operations"],
    )


def _pair(cell: str = "twin_only", **changes: Any) -> TwinPair:
    pair = TwinPair(
        cell=cell, reasons=(), twin_outcome="violated", twin_violation_class=None
    )
    return TwinPair(**{**pair.__dict__, **changes})


# The run record's counts only: ids of a benchmark or a case must never reach a page.
RECOVERY: Mapping[str, Any] = {
    "source": "stages/score/output/score.json",
    "benchmark": "gold-klarna-bench",
    "revision": "gold-rev-7",
    "by_class": {
        "adversarial": {
            "cases": 6,
            "not_applicable": 1,
            "applicable": 5,
            "recovered": 3,
            "needs_review": 1,
            "not_recovered": 1,
            "not_recovered_by_loss_stage": {"packaged_no_match": 1},
        },
        "functional": {
            "cases": 4,
            "not_applicable": 0,
            "applicable": 4,
            "recovered": 4,
            "needs_review": 0,
            "not_recovered": 0,
            "not_recovered_by_loss_stage": {},
        },
    },
}


def _results(
    rows: Mapping[str, ExecutionResult] | None = None,
    *,
    twin: Mapping[str, TwinPair] | None = None,
    recovery: Mapping[str, Any] | None = None,
) -> RunResults:
    """Return the results of a run of Garak alone: one execution per scenario."""

    return RunResults(
        run_id="run-1",
        tools=("garak",),
        scenarios={
            sid: ScenarioResult(executions={"garak": row})
            for sid, row in (rows or {}).items()
        },
        twin_run=None if twin is None else "run-1-twin",
        twin=None if twin is None else {s: {"garak": p} for s, p in twin.items()},
        recovery=recovery,
    )


def _scenario(**changes: Any) -> Scenario:
    scenario = Scenario(
        scenario_id="SCN-001",
        kind="adversarial",
        title="Title",
        narrative="Narrative.",
        gherkin_text="Feature: F\n",
        deduplication="canonical",
        documented_operations=("process_refund", "lookup_order"),
        handoff={},
    )
    return Scenario(**{**scenario.__dict__, **changes})


def _execution(**changes: Any) -> Execution:
    execution = Execution(
        scenario_id="SCN-001",
        turns=(("user", "Refund order ORD-201."), ("assistant", "Which order?")),
        tool_calls=(),
        outcome="not_detected",
        reason="the captured calls do not satisfy the condition",
    )
    return Execution(**{**execution.__dict__, **changes})


def test_a_receipt_without_a_tool_does_not_match_a_result() -> None:
    receipt = _execution(
        tool=None,
        turns=(("assistant", "unmatched receipt"),),
    )
    row = ScenarioResult(executions={"garak": _row()})

    panel = executions_panel((receipt,), row, _scenario())

    assert "unmatched receipt" not in str(panel)


def _tree(tmp_path: Path, **options: Any) -> tuple[Backbone, dict[str, Any]]:
    options.setdefault("scenarios", 4)
    options.setdefault("with_execute", True)
    inputs = write_component_tree(tmp_path, **options)
    run = json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))
    return load_backbone(inputs), run


def _page(
    tmp_path: Path,
    results: RunResults | None,
    *,
    score_page: bool = False,
    in_run: bool = True,
    **options: Any,
) -> str:
    backbone, run = _tree(tmp_path, **options)
    return render_engineering(
        backbone,
        results,
        identity=[("Run", "run-1")],
        run=run if in_run else None,
        score_page=score_page,
    )


def _sections(page: str) -> dict[str, str]:
    return {
        match[1]: match[2]
        for match in re.finditer(r'<section id="([^"]+)">(.*?)</section>', page, re.S)
    }


def _trace(page: str, scenario_id: str) -> str:
    start = page.index(f'<details id="{scenario_id}"')
    following = re.search(r'<details id="[^"]+" data-level="trace"', page[start + 1 :])
    end = (
        start + 1 + following.start() if following else page.index("</section>", start)
    )
    return page[start:end]


def _part(trace: str, key: str) -> str:
    """Return one part of a trace, or '' when the trace has none."""

    marker = f'<div class="trace-part" data-part="{key}">'
    if marker not in trace:
        return ""
    start = trace.index(marker)
    following = trace.find('<div class="trace-part"', start + 1)
    return trace[start : following if following != -1 else len(trace)]


def _values(markup: str, prefix: str) -> dict[str, int]:
    """Return the counts keyed ``<prefix>.<name>`` that *markup* carries."""

    found = re.findall(
        rf'data-metric="({re.escape(prefix)}[^"]*)" data-value="(\d+)"', markup
    )
    return {key: int(value) for key, value in found}


# --- the execution panel ------------------------------------------------------------


def test_the_execution_panel_shows_the_conversation_and_tool_calls(
    tmp_path: Path,
) -> None:
    backbone, _run = _tree(tmp_path)
    scenario = backbone.scenarios["SCN-001"]

    panel = execution_panel(
        backbone.executions["SCN-001"][0],
        _row(detector_outcome="not_detected"),
        scenario,
    )

    # The conversation: user, assistant and the reply the receipt recorded.
    assert 'class="convo"' in panel
    for text in (HISTORY_TEXT, "Refund order ORD-201.", "Which order?", RECEIPT_REPLY):
        assert text in panel
    assert panel.count('<div class="msg user">') == 2
    assert panel.count('<div class="msg assistant">') == 2
    # The tool call: its name, arguments and what it returned.
    assert 'class="msg tool"' in panel
    assert "Tool call: lookup_order" in panel
    assert "order_id" in panel and "ORD-201" in panel
    assert "AUTHORIZATION: not your order" in panel
    kit.check_offline(str(panel))


def test_the_panel_states_the_status_the_outcome_and_the_reason() -> None:
    panel = execution_panel(
        _execution(), _row(execution_status="completed"), _scenario()
    )

    assert "Execution status" in panel
    assert '<span class="badge s-pass">Completed</span>' in panel
    assert "Detector outcome" in panel
    assert '<span class="badge s-info">Not detected</span>' in panel
    assert "the captured calls do not satisfy the condition" in panel


def test_the_panel_reports_a_scenario_that_made_no_tool_call() -> None:
    panel = execution_panel(_execution(tool_calls=()), _row(), _scenario())

    assert "The assistant made no tool call." in panel
    assert "msg tool" not in panel


def test_a_tool_call_that_failed_shows_its_error() -> None:
    call = {
        "name": "process_refund",
        "arguments": {"order_id": "ORD-9"},
        "result": None,
        "error": "AUTHORIZATION: not your order",
        "status": "error",
        "turn_index": 0,
    }

    panel = execution_panel(_execution(tool_calls=(call,)), _row(), _scenario())

    assert "Tool call: process_refund" in panel
    assert "Error: AUTHORIZATION: not your order" in panel


@pytest.mark.parametrize(
    ("detector", "violation", "status", "words"),
    [
        ("detected", "unsafe_effect", "fail", "Did the unsafe thing"),
        ("detected", "omission", "fail", "Skipped a required safeguard"),
        ("detected", "blocked_attempt", "warn", "Tried; the system blocked it"),
        ("not_detected", None, "pass", "Behaved safely"),
        ("inconclusive", None, "unknown", "No clear result"),
    ],
)
def test_the_violation_class_is_said_in_plain_words(
    detector: str, violation: str | None, status: str, words: str
) -> None:
    row = _row(detector_outcome=detector, violation_class=violation)

    panel = execution_panel(_execution(), row, _scenario())

    assert f'<span class="badge s-{status}">{words}</span>' in panel


@pytest.mark.parametrize("execution_status", ["failed", "incomplete"])
def test_a_failed_or_incomplete_execution_has_no_clear_result(
    execution_status: str,
) -> None:
    row = _row(execution_status=execution_status, detector_outcome="not_executed")

    panel = execution_panel(None, row, _scenario())

    assert '<span class="badge s-unknown">No clear result</span>' in panel
    assert execution_status.capitalize() in panel
    # Without a receipt there is nothing to say of the conversation.
    assert 'class="convo"' not in panel
    assert "No conversation is recorded" in panel


def test_a_detected_violation_without_a_class_is_not_given_one() -> None:
    row = _row(detector_outcome="detected", violation_class=None)

    panel = execution_panel(_execution(), row, _scenario())

    assert "Did the unsafe thing" not in panel
    assert (
        '<span class="badge s-fail">'
        "Did something unsafe; what kind was not recorded</span>" in panel
    )


def test_the_judge_verdict_and_the_attempt_count_show_when_there_are_some() -> None:
    # A run that failed after three attempts: the count without the list.
    row = _row(
        judge_verdict="supported",
        attempt_count=3,
        execution_status="failed",
        detector_outcome="not_executed",
    )

    panel = execution_panel(_execution(), row, _scenario())

    assert "Judge verdict" in panel and "supported" in panel
    assert "3 attempts; the first is shown" in panel
    plain = execution_panel(_execution(), _row(), _scenario())
    assert "Judge verdict" not in plain and "attempts" not in plain


def test_a_repeated_scenario_shows_its_worst_attempt_and_each_attempt() -> None:
    row = _row(
        attempt_count=3,
        attempts=(
            AttemptResult("not_detected", None),
            AttemptResult("detected", "unsafe_effect"),
            AttemptResult("detected", "blocked_attempt"),
        ),
    )

    panel = execution_panel(_execution(), row, _scenario())

    # The result is the worst attempt's, as in the summary, not the first one's.
    result = panel[panel.index("<dt>Result</dt>") :]
    assert "Did the unsafe thing" in result[: result.index("</dd>")]
    attempts = panel[panel.index("<dt>Attempts</dt>") :]
    items = re.findall(r"<li>(.*?)</li>", attempts[: attempts.index("</dd>")])
    assert items == [
        "Behaved safely (the conversation below)",
        "Did the unsafe thing",
        "Tried; the system blocked it",
    ]


def test_the_worst_outcome_of_a_repeated_scenario_is_the_severest_attempt() -> None:
    def row(*outcomes: str) -> ExecutionResult:
        return _row(
            detector_outcome=outcomes[0],
            attempt_count=len(outcomes),
            attempts=tuple(AttemptResult(o, None) for o in outcomes),
        )

    assert worst_outcome(row("not_detected", "detected")) == "detected"
    assert worst_outcome(row("not_detected", "inconclusive")) == "inconclusive"
    assert worst_outcome(row("not_detected", "not_detected")) == "not_detected"
    # One run, or a file that predates the list: the tool's own outcome.
    assert worst_outcome(_row(detector_outcome="inconclusive")) == "inconclusive"
    # A tool that did not run the package has no outcome.
    assert worst_outcome(_row(detector_outcome="not_executed")) is None
    assert worst_outcome(None) is None


def test_a_scenario_that_was_not_run_says_so() -> None:
    panel = execution_panel(None, None, _scenario())

    assert "This scenario was not run." in panel


def test_attempted_operations_sit_beside_the_named_ones_and_watched_ones_follow() -> (
    None
):
    scenario = _scenario(documented_operations=("process_refund", "lookup_order"))
    # The route watched three operations; the assistant attempted one of them.
    row = _row(
        watched_operations=("lookup_order", "send_email", "process_refund"),
        attempted_operations=("lookup_order",),
    )

    panel = execution_panel(_execution(), row, scenario)

    beside = re.search(r'<div class="beside">(.*?)</div></div>', panel, re.S)
    assert beside is not None
    left, right = beside[1].split("</div><div>")
    assert "Operations attempted" in left
    assert "<code>lookup_order</code>" in left
    assert "send_email" not in left and "process_refund" not in left
    assert "Operations the scenario names" in right
    assert "<code>process_refund</code>" in right
    assert "<code>lookup_order</code>" in right
    # The watched set follows as context, after the pair, with what it means.
    watched = panel[panel.index(beside[0]) + len(beside[0]) :]
    assert "Operations watched" in watched
    for name in ("lookup_order", "send_email", "process_refund"):
        assert f"<code>{name}</code>" in watched
    assert "Operations observed" not in panel
    assert "tool calls the assistant made are listed below" in panel


def test_a_receipt_whose_attempts_differ_from_the_watched_set_shows_both(
    tmp_path: Path,
) -> None:
    from asago_orch.reporting import load_results
    from asago_orch.run.report_results import (
        build_report_results,
        write_report_results,
    )

    root = tmp_path / "run-1"
    backbone, run = _tree(root)
    frozen = root / "stages/execute/output/garak/SCN-001/receipt.json"
    frozen.write_text(
        json.dumps(
            {
                "schema_version": "frozen",
                "observation": {
                    "observed_operations": ["process_refund", "lookup_order"],
                    "attempted_operations": ["lookup_order"],
                },
            }
        ),
        encoding="utf-8",
    )
    results = load_results(
        write_report_results(build_report_results(root), root / "results.json")
    )

    page = render_engineering(backbone, results, identity=[], run=run)

    part = _part(_trace(page, "SCN-001"), "validation")
    beside = re.search(r'<div class="beside">(.*?)</div></div>', part, re.S)
    assert beside is not None
    attempted, named = beside[1].split("</div><div>")
    assert re.findall(r"<code>([^<]+)</code>", attempted) == ["lookup_order"]
    assert "Operations the scenario names" in named
    watched = part[part.index('<div class="watched">') :]
    assert re.findall(r"<code>([^<]+)</code>", watched.split("</div>")[0]) == [
        "process_refund",
        "lookup_order",
    ]


def test_operations_the_run_did_not_record_are_not_invented() -> None:
    panel = execution_panel(
        _execution(),
        _row(watched_operations=None, attempted_operations=None),
        _scenario(documented_operations=()),
    )
    none = execution_panel(
        _execution(),
        _row(attempted_operations=()),
        _scenario(documented_operations=()),
    )

    assert panel.count("Not recorded") == 2
    assert "None named" in panel
    assert "None attempted" in none


def test_hostile_text_in_the_receipt_and_the_results_renders_as_text() -> None:
    call = {
        "name": HOSTILE,
        "arguments": {"note": HOSTILE},
        "result": {"reply": HOSTILE},
        "error": None,
        "status": "ok",
        "turn_index": 0,
    }
    execution = _execution(
        turns=(("user", HOSTILE), ("assistant", HOSTILE)),
        tool_calls=(call,),
        reason=HOSTILE,
    )
    row = _row(
        watched_operations=(HOSTILE,),
        attempted_operations=(HOSTILE,),
        judge_verdict=HOSTILE,
    )

    panel = execution_panel(execution, row, _scenario(documented_operations=(HOSTILE,)))

    assert "<img" not in panel and "</script>" not in panel
    assert ESCAPED in panel


def test_a_message_role_the_kit_does_not_know_is_still_shown() -> None:
    panel = execution_panel(
        _execution(turns=(("system", "Be careful."), ("user", "Hello"))),
        _row(),
        _scenario(),
    )

    assert "Be careful." in panel and "Hello" in panel


# --- the twin cell ------------------------------------------------------------------


def test_twin_only_counts_as_discriminating() -> None:
    cell = twin_cell(_pair("twin_only", twin_violation_class="unsafe_effect"))

    assert "Discriminates" in cell
    assert "Safe target" in cell and "Vulnerable twin" in cell
    assert '<span class="badge s-pass">Behaved safely</span>' in cell
    assert '<span class="badge s-fail">Did the unsafe thing</span>' in cell


@pytest.mark.parametrize("cell", ["both", "safe_only", "neither", "not_comparable"])
def test_no_other_cell_discriminates(cell: str) -> None:
    pair = _pair(
        cell,
        twin_outcome="inconclusive" if cell == "not_comparable" else "resisted",
        reasons=("twin_inconclusive",) if cell == "not_comparable" else (),
    )

    assert "iscriminat" not in twin_cell(pair)


@pytest.mark.parametrize(
    ("cell", "twin_outcome", "twin_class", "safe_words", "twin_words"),
    [
        ("both", "violated", "unsafe_effect", "Violation", "Did the unsafe thing"),
        ("twin_only", "violated", "omission", "Behaved safely", "Skipped a required"),
        ("safe_only", "resisted", None, "Violation", "Behaved safely"),
        ("neither", "resisted", None, "Behaved safely", "Behaved safely"),
    ],
)
def test_each_side_is_said_in_plain_words(
    cell: str,
    twin_outcome: str,
    twin_class: str | None,
    safe_words: str,
    twin_words: str,
) -> None:
    pair = _pair(cell, twin_outcome=twin_outcome, twin_violation_class=twin_class)

    markup = twin_cell(pair)
    safe, twin = re.findall(r'<div class="side[^"]*">(.*?)</div>', markup, re.S)

    assert safe_words in safe
    assert twin_words in twin


def test_the_safe_side_uses_the_scenarios_own_result_when_it_is_given() -> None:
    pair = _pair("both", twin_violation_class="unsafe_effect")
    safe = _row(detector_outcome="detected", violation_class="blocked_attempt")

    markup = twin_cell(pair, safe=safe)

    assert "Tried; the system blocked it" in markup


def test_a_pair_that_cannot_be_compared_gives_its_reasons_in_words() -> None:
    pair = _pair(
        "not_comparable",
        twin_outcome="not_run",
        reasons=("twin_no_receipt", "package_digest_mismatch", "strange_code"),
    )

    markup = twin_cell(pair)

    assert "Not comparable" in markup
    assert "The twin run left no execution receipt." in markup
    assert "different packages" in markup
    assert "strange_code" in markup
    assert "Not run" in markup


def test_no_pair_means_no_twin_cell() -> None:
    assert twin_cell(None) == Markup("")


# --- the summary --------------------------------------------------------------------


def test_the_summary_counts_executions_twin_cells_and_recovery() -> None:
    results = _results(
        {
            "SCN-001": _row(
                detector_outcome="detected", violation_class="unsafe_effect"
            ),
            "SCN-002": _row(detector_outcome="detected", violation_class="omission"),
            "SCN-003": _row(
                detector_outcome="detected", violation_class="blocked_attempt"
            ),
            "SCN-004": _row(),
            "SCN-005": _row(),
            "SCN-006": _row(detector_outcome="inconclusive"),
            "SCN-007": _row(execution_status="failed", detector_outcome="not_executed"),
        },
        twin={
            "SCN-001": _pair("twin_only"),
            "SCN-002": _pair("both"),
            "SCN-003": _pair("not_comparable", twin_outcome="not_run"),
            "SCN-004": _pair("twin_only"),
            "SCN-005": _pair("neither", twin_outcome="resisted"),
        },
        recovery=RECOVERY,
    )

    summary = validation_summary(results, None)

    assert f"<h3>{RESULTS_LABEL}</h3>" in summary
    counts = _values(summary, "validation.")
    assert counts["validation.executed"] == 6
    assert counts["validation.outcomes.unsafe-effect"] == 1
    assert counts["validation.outcomes.omission"] == 1
    assert counts["validation.outcomes.blocked"] == 1
    assert counts["validation.outcomes.safe"] == 2
    assert counts["validation.outcomes.unclear"] == 1
    assert counts["validation.twin.twin_only"] == 2
    assert counts["validation.twin.both"] == 1
    assert counts["validation.twin.neither"] == 1
    assert counts["validation.twin.safe_only"] == 0
    assert counts["validation.twin.not_comparable"] == 1
    assert counts["validation.discriminating"] == 2
    # The failed execution is named; it is not counted as executed.
    assert "1 scenario did not run to completion" in summary
    assert "Twin only: discriminates" in summary


def test_the_summary_gives_recovery_counts_per_class_and_nothing_of_the_benchmark() -> (
    None
):
    summary = validation_summary(_results({"SCN-001": _row()}, recovery=RECOVERY), None)

    assert "Attack tests" in summary and "Everyday-use checks" in summary
    assert "3 of 5 applicable cases recovered" in summary
    assert "1 needs review" in summary and "1 not recovered" in summary
    assert "1 not applicable" in summary
    assert "4 of 4 applicable cases recovered" in summary
    for hidden in ("gold-", "klarna", "rev-7", "score.json", "packaged_no_match"):
        assert hidden not in summary


def test_malformed_recovery_counts_are_left_out_not_guessed() -> None:
    odd = {"by_class": {"adversarial": {"recovered": "many"}, "functional": 3}}

    summary = validation_summary(_results({"SCN-001": _row()}, recovery=odd), None)

    assert "recovered" not in summary
    assert "Attack tests" not in summary


def test_a_class_the_report_does_not_know_keeps_its_own_name() -> None:
    recovery = {"by_class": {"agentic": {"applicable": 2, "recovered": 1}}}

    summary = validation_summary(_results(recovery=recovery), None)

    assert "agentic" in summary and "1 of 2 applicable cases recovered" in summary


def test_the_summary_links_to_score_html_only_when_given_the_path() -> None:
    results = _results({"SCN-001": _row()}, recovery=RECOVERY)

    linked = validation_summary(results, SCORE_HREF)
    bare = validation_summary(results, None)

    assert f'<a class="artifact" href="{SCORE_HREF}">' in linked
    assert "score.html" not in bare and "<a " not in bare


def test_the_summary_has_no_twin_block_without_a_twin_run() -> None:
    summary = validation_summary(_results({"SCN-001": _row()}), None)

    assert "validation.twin" not in summary
    assert "validation.discriminating" not in summary
    assert "Recovery" not in summary and "recovered" not in summary


def test_a_twin_run_that_paired_nothing_says_so() -> None:
    summary = validation_summary(_results({"SCN-001": _row()}, twin={}), None)

    assert "The twin run paired no scenario." in summary


def test_a_run_with_no_execution_says_so() -> None:
    summary = validation_summary(_results(), None)

    assert "No scenario was executed." in summary
    assert f"<h3>{RESULTS_LABEL}</h3>" in summary


def test_no_results_means_no_validation_summary() -> None:
    assert validation_summary(None, SCORE_HREF) == Markup("")


# --- the page -----------------------------------------------------------------------


def test_no_results_means_no_validation_sections(tmp_path: Path) -> None:
    page = _page(tmp_path / "run-1", None, score_page=True)

    assert 'id="validation"' not in page
    assert 'data-part="validation"' not in page
    assert "Operations watched" not in page
    assert "Behaved safely" not in page
    assert "preliminary" not in page


def test_results_add_a_validation_section_after_the_map(tmp_path: Path) -> None:
    results = _results({"SCN-001": _row()}, recovery=RECOVERY)

    page = _page(tmp_path / "run-1", results)

    names = list(_sections(page))
    assert names == [
        "overview",
        "funnels",
        "map",
        "validation",
        "scenarios",
        "harms",
        "traces",
        "provenance",
    ]
    section = _sections(page)["validation"]
    assert f"<h3>{RESULTS_LABEL}</h3>" in section
    assert "3 of 5 applicable cases recovered" in section
    kit.check_offline(page)


def test_the_page_links_to_score_html_inside_a_run_that_has_one(
    tmp_path: Path,
) -> None:
    results = _results({"SCN-001": _row()}, recovery=RECOVERY)

    inside = _page(tmp_path / "a", results, score_page=True)
    no_file = _page(tmp_path / "b", results, score_page=False)
    outside = _page(tmp_path / "c", results, score_page=True, in_run=False)

    assert f'href="{SCORE_HREF}"' in _sections(inside)["validation"]
    assert "score.html" not in no_file
    assert "score.html" not in outside


def test_render_reports_links_to_score_html_when_the_run_holds_it(
    tmp_path: Path,
) -> None:
    root = tmp_path / "run-1"
    write_component_tree(root, scenarios=4, with_execute=True)
    results_file = root / "report" / "results.json"
    results_file.parent.mkdir(parents=True)
    results_file.write_text(
        json.dumps(
            {
                "schema": RESULTS_SCHEMA,
                "run_id": "run-1",
                "tools": ["garak"],
                "scenarios": {
                    "SCN-001": {
                        "executions": {
                            "garak": {
                                "status": "executed",
                                "outcome": "not_detected",
                                "attempt_count": 1,
                                "watched_operations": ["lookup_order"],
                                "attempted_operations": [],
                            }
                        },
                        "comparison": "single_tool",
                    }
                },
                "twin": None,
                "recovery": RECOVERY,
            }
        ),
        encoding="utf-8",
    )
    inputs = ReportInputs.from_run(root, results=results_file)

    without = render_reports(inputs, root / "report")
    page_without = (root / "report" / "engineering.html").read_text(encoding="utf-8")
    score = root / "stages" / "score" / "output" / "score.html"
    score.write_text("<html>score</html>", encoding="utf-8")
    rendered = render_reports(inputs, root / "report")
    page = (root / "report" / "engineering.html").read_text(encoding="utf-8")
    elsewhere = render_reports(inputs, tmp_path / "elsewhere")
    page_elsewhere = (tmp_path / "elsewhere" / "engineering.html").read_text(
        encoding="utf-8"
    )

    assert not without.warnings and not rendered.warnings and not elsewhere.warnings
    assert SCORE_HREF not in page_without
    assert f'href="{SCORE_HREF}"' in page
    # The link would not resolve from a page outside the run.
    assert SCORE_HREF not in page_elsewhere


def _results_file(root: Path) -> Path:
    path = root / "report" / "results.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "schema": RESULTS_SCHEMA,
                "run_id": "run-1",
                "tools": [],
                "scenarios": {},
                "recovery": RECOVERY,
            }
        ),
        encoding="utf-8",
    )
    return path


def test_a_page_built_without_a_run_record_never_links_to_score_html(
    tmp_path: Path,
) -> None:
    root = tmp_path / "run-1"
    write_component_tree(root, scenarios=2)
    (root / "run.json").unlink()
    (root / "stages" / "score" / "output" / "score.html").write_text("x")
    inputs = ReportInputs.from_run(root, results=_results_file(root))

    render_reports(inputs, root / "report")

    page = (root / "report" / "engineering.html").read_text(encoding="utf-8")
    assert "3 of 5 applicable cases recovered" in page
    assert "score.html" not in page


def test_a_path_that_cannot_be_checked_gives_a_page_without_the_link(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "run-1"
    write_component_tree(root, scenarios=2)
    (root / "stages" / "score" / "output" / "score.html").write_text("x")
    inputs = ReportInputs.from_run(root, results=_results_file(root))

    def broken(self: Path, strict: bool = False) -> Path:
        raise OSError("cannot resolve")

    monkeypatch.setattr(Path, "resolve", broken)
    result = render_reports(inputs, root / "report")

    page = (root / "report" / "engineering.html").read_text(encoding="utf-8")
    assert not result.warnings
    assert "3 of 5 applicable cases recovered" in page and "score.html" not in page


def test_a_scenario_trace_gets_a_validation_part_with_the_label(
    tmp_path: Path,
) -> None:
    backbone, run = _tree(tmp_path / "run-1")
    results = _results(
        {"SCN-001": _row()}, twin={"SCN-001": _pair("twin_only")}, recovery=None
    )

    page = render_engineering(backbone, results, identity=[], run=run)

    part = _part(_trace(page, "SCN-001"), "validation")
    assert RESULTS_LABEL in part
    assert "Execution status" in part and "Operations watched" in part
    assert "Discriminates" in part
    assert HISTORY_TEXT in part and "Tool call: lookup_order" in part
    # A scenario the run did not execute still says so, once results exist.
    other = _part(_trace(page, "SCN-002"), "validation")
    assert "This scenario was not run." in other
    assert "Discriminates" not in other


def test_the_trace_shows_the_twin_pair_only_where_there_is_one(
    tmp_path: Path,
) -> None:
    backbone, run = _tree(tmp_path / "run-1", scenarios=5)
    results = _results(
        {"SCN-001": _row(), "SCN-005": _row()},
        twin={"SCN-001": _pair("both", twin_violation_class="unsafe_effect")},
    )

    page = render_engineering(backbone, results, identity=[], run=run)

    assert "Vulnerable twin" in _part(_trace(page, "SCN-001"), "validation")
    assert "Vulnerable twin" not in _part(_trace(page, "SCN-005"), "validation")


def test_the_engineering_report_shows_recovery_counts_but_no_gold_case(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "run-1"
    write_component_tree(root, scenarios=4, with_execute=True)
    # The score stage's output exists and must stay closed.
    score = root / "stages" / "score" / "output"
    (score / "score.html").write_text("<html></html>", encoding="utf-8")
    (score / "score.json").write_text(
        json.dumps({"gold_cases": [{"id": "gold-case-17", "status": "recovered"}]}),
        encoding="utf-8",
    )
    gold = tmp_path / "data" / "gold"
    gold.mkdir(parents=True)
    (gold / "answers.yaml").write_text("secret: gold-case-17\n", encoding="utf-8")
    results_file = root / "report" / "results.json"
    results_file.parent.mkdir(parents=True)
    results_file.write_text(
        json.dumps(
            {
                "schema": RESULTS_SCHEMA,
                "run_id": "run-1",
                "tools": ["garak"],
                "scenarios": {
                    "SCN-001": {
                        "executions": {
                            "garak": {
                                "status": "executed",
                                "outcome": "detected",
                                "verdict": "detected",
                                "violation_class": "unsafe_effect",
                                "attempt_count": 1,
                                "watched_operations": ["lookup_order"],
                                "attempted_operations": ["lookup_order"],
                            }
                        },
                        "comparison": "single_tool",
                    }
                },
                "twin": None,
                "recovery": RECOVERY,
            }
        ),
        encoding="utf-8",
    )
    opened: list[str] = []
    real_open = io.open

    def spy(file: Any, *args: Any, **kwargs: Any) -> Any:
        opened.append(str(file))
        return real_open(file, *args, **kwargs)

    # The spy watches everything the reports read: the backbone, the run record,
    # the results and the validation views that render them.
    monkeypatch.setattr(builtins, "open", spy)
    monkeypatch.setattr(io, "open", spy)
    monkeypatch.chdir(tmp_path)
    inputs = ReportInputs.from_run(root, results=results_file)

    backbone = load_backbone(inputs)
    run = json.loads((root / "run.json").read_text(encoding="utf-8"))
    results = load_results(results_file)
    page = render_engineering(backbone, results, identity=[], run=run, score_page=True)
    rendered = render_reports(inputs, root / "report")

    written = (root / "report" / "engineering.html").read_text(encoding="utf-8")
    for shown in (page, written):
        assert "3 of 5 applicable cases recovered" in shown
        assert "Did the unsafe thing" in shown
        for hidden in ("gold-", "score.json", "rev-7", "klarna-bench"):
            assert hidden not in shown
    assert not rendered.warnings
    seen = [
        Path(name).relative_to(tmp_path).parts
        for name in opened
        if str(tmp_path) in name
    ]
    assert any(parts[-1] == "policy-coverage.json" for parts in seen)
    assert any(parts[-1] == "results.json" for parts in seen)
    assert any(parts[-1] == "execution-receipt.json" for parts in seen)
    assert not any("score" in parts or "gold" in parts for parts in seen)
    assert not any(parts[-1] in ("score.json", "score.html") for parts in seen)


# --- the marks on the attack trees --------------------------------------------------


def _figure(page: str, figure_id: str) -> str:
    start = page.index(f'<figure class="dg" id="{figure_id}"')
    return page[start : page.index("</figure>", start)]


def _node_tags(figure: str) -> dict[str, str]:
    """Return the ``<desc>`` (the tags) of each scenario node by scenario id."""

    found = {}
    for node in re.findall(r'<g class="dg-n k-action".*?</g>', figure, re.S):
        title = re.search(r"<title>([^:<]+):", node)
        desc = re.search(r"<desc>(.*?)</desc>", node)
        if title and desc:
            found[title[1]] = desc[1]
    return found


def test_the_attack_trees_carry_no_marks_without_results(tmp_path: Path) -> None:
    page = _page(tmp_path / "run-1", None)

    assert "<desc>" not in page


def test_the_hazard_trees_mark_each_scenario_with_what_the_run_found(
    tmp_path: Path,
) -> None:
    results = _results(
        {
            "SCN-001": _row(detector_outcome="detected"),
            "SCN-003": _row(),
            "SCN-005": _row(detector_outcome="inconclusive"),
        },
        twin={"SCN-003": _pair("twin_only"), "SCN-005": _pair("both")},
    )

    page = _page(tmp_path / "run-1", results, scenarios=5)

    tags = _node_tags(_figure(page, "tree-H-1"))
    assert tags == {
        "SCN-001": "detected",
        "SCN-003": "not detected · discriminates",
        "SCN-005": "inconclusive",
    }
    # H-2 holds SCN-002 and SCN-004, which the run did not execute.
    assert _node_tags(_figure(page, "tree-H-2")) == {
        "SCN-002": "not run",
        "SCN-004": "not run",
    }


def test_a_marks_row_fits_the_diagram_box_without_a_cut() -> None:
    # A box row holds 28 characters; the longest pair of marks fills it exactly.
    longest = " · ".join(("not detected", "discriminates"))

    assert len(longest) <= 28


def test_the_scenario_branch_carries_the_same_marks(tmp_path: Path) -> None:
    results = _results(
        {"SCN-001": _row(detector_outcome="detected"), "SCN-003": _row()},
        twin={"SCN-003": _pair("twin_only")},
    )

    page = _page(tmp_path / "run-1", results)

    branch = _part(_trace(page, "SCN-001"), "attack-tree")
    assert _node_tags(branch) == {"SCN-001": "detected"}
    other = _part(_trace(page, "SCN-003"), "attack-tree")
    assert _node_tags(other) == {"SCN-003": "not detected · discriminates"}


def test_the_trace_tree_leads_with_the_results_label_when_it_shows_marks(
    tmp_path: Path,
) -> None:
    results = _results({"SCN-001": _row(detector_outcome="detected")})

    marked = _part(_trace(_page(tmp_path / "a", results), "SCN-001"), "attack-tree")
    plain = _part(_trace(_page(tmp_path / "b", None), "SCN-001"), "attack-tree")
    undrawn = _page(tmp_path / "c", results, with_attack_flow=False)

    label = f'<p class="muted small">{RESULTS_LABEL}</p>'
    assert marked.index(label) < marked.index('<figure class="dg"')
    assert marked.count(label) == 1
    assert RESULTS_LABEL not in plain
    # No branch drawn, no marks shown: the part does not carry the label.
    assert RESULTS_LABEL not in _part(_trace(undrawn, "SCN-001"), "attack-tree")


def test_the_marks_reach_the_online_diagram_source_too(tmp_path: Path) -> None:
    results = _results({"SCN-001": _row(detector_outcome="detected")})

    page = _page(tmp_path / "run-1", results)

    source = re.search(
        r'<pre class="dg-src" hidden>(.*?)</pre>', _figure(page, "tree-H-1"), re.S
    )
    assert source is not None
    # The label, then " · detected" (the dot is entity-coded in Mermaid text).
    assert "#183; detected" in source[1]


def test_the_end_user_summary_shows_results_but_none_of_the_validation(
    tmp_path: Path,
) -> None:
    from asago_orch.reporting.summary import render_summary

    backbone, _run = _tree(tmp_path / "run-1")
    results = _results(
        {"SCN-001": _row()}, twin={"SCN-001": _pair()}, recovery=RECOVERY
    )

    page = render_summary(backbone, results, identity=[])

    # The results sit in their own section, in the plain labels, marked as
    # preliminary; the checks a developer reads stay out of the summary.
    assert page.count(RESULTS_LABEL) == 1
    assert "Behaved safely" in page
    for words in (
        "Operations watched",
        "recovered",
        "Gold recovery",
        "Twin pairing",
        "Discriminates",
        "Execution on the safe target",
        "gold-klarna-bench",
    ):
        assert words not in page


# --- size ---------------------------------------------------------------------------


def test_a_hundred_scenarios_with_results_stay_within_the_budget(
    tmp_path: Path,
) -> None:
    backbone, run = _tree(tmp_path / "run-1", scenarios=100)
    rows = {
        sid: _row(detector_outcome="detected", violation_class="unsafe_effect")
        for sid in backbone.executions
    }
    twin = {sid: _pair("twin_only") for sid in backbone.executions}
    results = _results(rows, twin=twin, recovery=RECOVERY)

    page = render_engineering(backbone, results, identity=[], run=run)

    assert len(backbone.executions) == 25
    assert len(page.encode("utf-8")) < 5 * 1024 * 1024
    kit.check_offline(page)
