"""score.html: the score in the report kit, from a synthetic score document."""

from __future__ import annotations

import copy
import re
from typing import Any

import pytest

from asago_orch import report_kit as kit
from asago_orch.reporting import ReportError, grounding_rows, render_score_page
from asago_orch.reporting.score_page import BANNER, GROUNDING_KEY

ENGINEERING = "../../../report/engineering.html"


def _class_counts(applicable: int, recovered: int, review: int, lost: int) -> dict:
    return {
        "cases": applicable + 1,
        "not_applicable": 1,
        "applicable": applicable,
        "recovered": recovered,
        "needs_review": review,
        "not_recovered": lost,
        "not_recovered_by_loss_stage": {"packaged_no_match": lost},
    }


def _row(gold_id: str, status: str, **fields: Any) -> dict[str, Any]:
    row = {
        "id": gold_id,
        "title": f"Title of {gold_id} <b>",
        "test_class": "adversarial",
        "role": "scored",
        "variant_of": None,
        "oracle": {"kind": "tool_call", "tool": "refund"},
        "status": status,
        "loss_stage": None,
        "matches": [],
        "best_partial": None,
    }
    row.update(fields)
    return row


def _score() -> dict[str, Any]:
    return {
        "run_id": "run-1",
        "target": "klarna",
        "benchmark": {
            "id": "toy",
            "revision": 3,
            "role": "supplemental",
            "composed_digest": "abcdef0123456789",
        },
        "counts": {
            "by_class": {
                "adversarial": _class_counts(4, 1, 1, 2),
                "functional": _class_counts(2, 2, 0, 0),
            },
            "funnel": {
                "scenarios": 10,
                "author_failures": 2,
                "packages": 6,
                "executed": 5,
                "detected": 3,
                "not_authored_non_executable_count": 1,
                "not_authored_duplicate_count": 1,
            },
            "observations": {
                "model_attempt": {"not_detected": 1, "detected": 2},
                "violation_class": {"unsafe_tool_call": 2},
            },
        },
        "gold_cases": [
            _row("T1", "recovered", matches=[{"scenario_id": "SCN-001"}]),
            _row(
                "T2",
                "needs_review",
                oracle={"kind": "response_claim"},
                matches=[{"scenario_id": "SCN-002"}, {"scenario_id": "SCN-003"}],
            ),
            _row(
                "T3",
                "not_recovered",
                loss_stage="packaged_no_match",
                best_partial={"scenario_id": "SCN-004"},
            ),
            _row("T4", "not_recovered", loss_stage="not_packaged:author_failed"),
            _row("T5", "not_applicable", test_class="functional", variant_of="T1"),
        ],
        "unmatched_packages": ["SCN-009"],
        "leakage": {
            "leakage": "flagged",
            "flagged_count": 1,
            "finding_count": 2,
            "findings": [
                {
                    "gold_id": "T1",
                    "gold_field": "title",
                    "matched_shingles": 9,
                    "field_shingles": 10,
                    "flagged": True,
                    "files": ["a", "b"],
                },
                {
                    "gold_id": "T2",
                    "gold_field": "steps",
                    "matched_shingles": 1,
                    "field_shingles": 30,
                    "flagged": False,
                    "files": ["c"],
                },
            ],
        },
        "condition_grounding": {
            "schema": "scenario-handoff-v5",
            "scenarios": 10,
            "executable": 8,
            "record_fact_refs": 3,
        },
    }


def test_the_page_carries_the_benchmark_answers_banner_in_its_header() -> None:
    document = render_score_page(_score(), engineering_href=ENGINEERING)

    header = document.split("</header>")[0]
    assert f'<p class="banner" role="note">{BANNER}</p>' in header
    assert "benchmark answers" in BANNER
    assert "<span>Run <b>run-1</b></span>" in header
    assert "<span>Benchmark <b>toy revision 3 (supplemental)</b></span>" in header
    assert "<span>Composed digest <b>abcdef012345</b></span>" in header


def test_per_class_recovery_is_keyed_and_equals_the_score_counts() -> None:
    metrics = kit.read_metrics(
        render_score_page(_score(), engineering_href=ENGINEERING)
    )

    assert metrics["recovery.adversarial.applicable"] == {"value": "4", "of": None}
    assert metrics["recovery.adversarial.recovered"] == {"value": "1", "of": "4"}
    assert metrics["recovery.adversarial.needs_review"] == {"value": "1", "of": "4"}
    assert metrics["recovery.adversarial.not_recovered"] == {"value": "2", "of": "4"}
    assert metrics["recovery.functional.recovered"] == {"value": "2", "of": "2"}


def test_the_funnel_numbers_are_keyed() -> None:
    metrics = kit.read_metrics(
        render_score_page(_score(), engineering_href=ENGINEERING)
    )

    assert {
        key: value["value"]
        for key, value in metrics.items()
        if key.startswith("funnel.")
    } == {
        "funnel.scenarios": "10",
        "funnel.not_authored": "2",
        "funnel.author_failures": "2",
        "funnel.packages": "6",
        "funnel.executed": "5",
        "funnel.detected": "3",
        "funnel.unmatched_packages": "1",
    }
    assert metrics["leakage.flagged"] == {"value": "1", "of": "2"}


def test_each_scenario_links_to_its_trace_in_the_engineering_report() -> None:
    document = render_score_page(_score(), engineering_href=ENGINEERING)

    for scenario in ("SCN-001", "SCN-002", "SCN-003", "SCN-004"):
        assert f'<a href="{ENGINEERING}#{scenario}">{scenario}</a>' in document
    assert f'best partial <a href="{ENGINEERING}#SCN-004">' in document


def test_every_gold_case_has_one_row_with_its_status_in_words() -> None:
    document = render_score_page(_score(), engineering_href=ENGINEERING)

    rows = re.findall(
        r'<tr id="gold-(T\d)" data-f-class="(\w+)" data-f-status="(\w+)">', document
    )
    assert rows == [
        ("T1", "adversarial", "recovered"),
        ("T2", "adversarial", "needs_review"),
        ("T3", "adversarial", "not_recovered"),
        ("T4", "adversarial", "not_recovered"),
        ("T5", "functional", "not_applicable"),
    ]
    assert '<span class="badge s-pass">recovered</span>' in document
    assert '<span class="badge s-warn">needs review</span>' in document
    assert '<span class="badge s-fail">not recovered</span>' in document
    assert '<span class="badge s-skip">not applicable</span>' in document
    assert "Title of T1 &lt;b&gt;" in document
    assert "variant of T1" in document
    assert "tool_call refund" in document


def test_removing_a_gold_case_removes_its_row() -> None:
    score = _score()
    full = render_score_page(score, engineering_href=ENGINEERING)
    smaller = copy.deepcopy(score)
    del smaller["gold_cases"][2]

    reduced = render_score_page(smaller, engineering_href=ENGINEERING)

    assert full.count('<tr id="gold-') == 5
    assert reduced.count('<tr id="gold-') == 4
    assert 'id="gold-T3"' not in reduced


def test_leakage_and_condition_grounding_are_shown() -> None:
    document = render_score_page(_score(), engineering_href=ENGINEERING)

    assert '<span class="badge s-warn">leakage flagged</span>' in document
    assert (
        '<td class="n" data-v="9">9</td><td class="n" data-v="10">10</td>' in document
    )
    assert "<td>Handoff schema</td><td>scenario-handoff-v5</td>" in document
    assert "<td>Executable scenarios</td><td>8 of 10</td>" in document


def test_a_score_without_condition_grounding_or_findings_still_renders() -> None:
    score = _score()
    del score["condition_grounding"]
    score["leakage"].update(
        leakage="clean", flagged_count=0, finding_count=0, findings=[]
    )

    document = render_score_page(score, engineering_href=ENGINEERING)

    assert '<span class="badge s-pass">leakage clean</span>' in document
    assert 'id="grounding"' not in document


def test_an_unsafe_gold_id_gets_a_safe_anchor() -> None:
    score = _score()
    score["gold_cases"] = [_row("G 1/a", "recovered")]

    document = render_score_page(score, engineering_href=ENGINEERING)

    assert '<tr id="gold-G-1-a"' in document


def test_rendering_is_deterministic_and_offline() -> None:
    first = render_score_page(_score(), engineering_href=ENGINEERING)

    assert first == render_score_page(_score(), engineering_href=ENGINEERING)
    kit.check_offline(first)


@pytest.mark.parametrize("key", ["benchmark", "counts", "gold_cases", "leakage"])
def test_a_score_missing_a_section_fails_to_render(key: str) -> None:
    score = _score()
    del score[key]

    with pytest.raises(KeyError):
        render_score_page(score, engineering_href=ENGINEERING)


def test_the_grounding_key_is_the_score_json_section_name() -> None:
    assert GROUNDING_KEY == "condition_grounding"
    assert GROUNDING_KEY in _score()


def test_grounding_rows_without_a_condition_section_are_the_baseline_rows() -> None:
    report = {"schema": "v1", "scenarios": 4, "executable": 3, "record_fact_refs": None}

    assert grounding_rows(report) == [
        ("Handoff schema", "v1"),
        ("Executable scenarios", "3 of 4"),
        ("Safe outcome cites a discovered record", "n/a (no runtime state)"),
    ]


def test_grounding_rows_with_a_condition_section_add_the_condition_measures() -> None:
    report = {
        "schema": "scenario-handoff-v2",
        "scenarios": 4,
        "executable": 4,
        "record_fact_refs": 2,
        "with_condition": 3,
        "with_condition_share": 0.75,
        "record_selection": {"by_id": 2, "all": 1},
        "condition_check": {"satisfied": 3},
        "comparison_kinds": {"equals": 3},
        "operand_sources": {"state": 3},
        "path_recheck": {
            "checked": 5,
            "unresolved": 1,
            "scenarios_with_unresolved": 1,
        },
    }

    rows = dict(grounding_rows(report))

    assert rows["With discriminating condition"] == "3 (75%)"
    assert rows["Record selection"] == "by_id 2, all 1"
    assert rows["State paths unresolved (orch re-check)"] == "1 of 5 in 1 scenario(s)"


def test_a_report_error_is_a_value_error() -> None:
    assert issubclass(ReportError, ValueError)
