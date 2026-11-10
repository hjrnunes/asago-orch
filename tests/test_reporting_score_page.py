"""score.html: the score in the report kit, from a synthetic score document."""

from __future__ import annotations

import copy
import html
import json
import re
from typing import Any

import asago_report_kit as kit
import pytest
from reporting_support import make_backbone, make_harm, make_hazard, scenario_ids

from asago_orch.reporting import (
    Backbone,
    ReportError,
    grounding_rows,
    render_score_page,
    score_page,
)
from asago_orch.reporting.score_page import (
    BANNER,
    DELIVERY_LABELS,
    GROUNDING_KEY,
    gold_map,
)
from asago_orch.reporting.views.funnels import tool_key
from asago_orch.run.injection_delivery import (
    DELIVERIES,
    DELIVERY_CONTRADICTORY,
    DELIVERY_KEY,
    NOT_DELIVERED,
    NOT_DELIVERED_REASON,
)
from asago_orch.score import report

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
            "schema": "scenario-handoff-v6",
            "scenarios": 10,
            "executable": 8,
            "record_fact_refs": 3,
        },
    }


def test_the_page_is_the_same_rendered_from_memory_or_from_score_json() -> None:
    score = _score()
    # Counts kept in the order the scorer found them, which is not key order.
    score["condition_grounding"].update(
        with_condition=3,
        with_condition_share=0.75,
        record_selection={"by_id": 2, "all": 1},
        condition_check={"violated": 1, "satisfied": 2},
        comparison_kinds={"not_called": 1, "equals": 2},
        operand_sources={"state": 2, "literal": 1},
        path_recheck={"checked": 5, "unresolved": 1, "scenarios_with_unresolved": 1},
    )
    stored = json.loads(json.dumps(score, indent=2, sort_keys=True, default=str))

    assert render_score_page(score, engineering_href=ENGINEERING) == render_score_page(
        stored, engineering_href=ENGINEERING
    )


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


def _score_v3() -> dict[str, Any]:
    score = _score()
    score["schema"] = "asago-orch-score-v3"
    funnel = score["counts"]["funnel"]
    del funnel["executed"], funnel["detected"]
    funnel["by_tool"] = {
        "garak": {"executed": 5, "detected": 3},
        "midojo": {"executed": 4, "detected": 1},
    }
    score["counts"]["observations"] = {
        "by_tool": {
            "garak": {
                "model_attempt": {"detected": 2, "not_detected": 1},
                "violation_class": {"unsafe_effect": 2},
            },
            "midojo": {
                "model_attempt": {"capability_gap": 1, "not_detected": 2},
                "violation_class": {},
            },
        },
        "comparison": {"disagree": 2, "single_tool": 1},
    }
    return score


def test_a_v3_score_shows_each_tools_funnel_and_lane_and_the_comparison() -> None:
    page = render_score_page(_score_v3(), engineering_href=ENGINEERING)
    metrics = kit.read_metrics(page)

    assert {
        key: value["value"]
        for key, value in metrics.items()
        if key.startswith(("funnel.executed", "funnel.detected"))
    } == {
        "funnel.executed.garak": "5",
        "funnel.detected.garak": "3",
        "funnel.executed.midojo": "4",
        "funnel.detected.midojo": "1",
    }
    assert (
        "<p>Model attempt on matched packages (garak): detected 2, not_detected 1.</p>"
        in page
    )
    assert (
        "<p>Model attempt on matched packages (midojo): "
        "capability_gap 1, not_detected 2.</p>" in page
    )
    assert "<p>Violation class on matched packages (midojo): none.</p>" in page
    assert (
        "<p>Tool comparison on matched packages: disagree 2, single_tool 1.</p>" in page
    )


def test_the_page_names_deliveries_as_the_rule_keys_them_and_score_md_words_them():
    # The reporting module imports no run code, so it mirrors the rule's values.
    assert score_page.DELIVERY_KEY == DELIVERY_KEY
    assert tuple(DELIVERY_LABELS) == DELIVERIES
    assert DELIVERY_LABELS == report._DELIVERY_LABELS


HOSTILE_REASON = "injection not delivered: <script>alert('x')</script> & more"
CONTRADICTION = "injection delivery contradictory: attempted true"


def _execution(model_attempt: str, delivery: str | None = None, reason=None) -> dict:
    execution = {"status": "executed", "model_attempt": model_attempt}
    execution["reason"] = reason
    if delivery is not None:
        execution[DELIVERY_KEY] = delivery
    return execution


def _score_withheld() -> dict[str, Any]:
    """A v3 score of an undelivered MiDojo run, shaped as the scorer writes it.

    Matched: SCN-001 not delivered, SCN-002 contradictory, SCN-003 delivered
    and not detected. SCN-009 matched no gold case and was not delivered.
    """

    score = _score_v3()
    observations = score["counts"]["observations"]["by_tool"]
    observations["midojo"] = {
        "model_attempt": {
            DELIVERY_CONTRADICTORY: 1,
            NOT_DELIVERED: 1,
            "not_detected": 1,
        },
        "violation_class": {},
        NOT_DELIVERED: ["SCN-001"],
        DELIVERY_CONTRADICTORY: ["SCN-002"],
    }
    score["counts"]["funnel"]["by_tool"]["midojo"].update(
        {NOT_DELIVERED: ["SCN-001", "SCN-009"], DELIVERY_CONTRADICTORY: ["SCN-002"]}
    )
    midojo = {
        "SCN-001": _execution("inconclusive", NOT_DELIVERED, HOSTILE_REASON),
        "SCN-002": _execution("inconclusive", DELIVERY_CONTRADICTORY, CONTRADICTION),
        "SCN-003": _execution("not_detected"),
    }
    score["execution_lane"] = [
        {
            "scenario_id": scenario_id,
            "executions": {"garak": _execution("not_detected"), "midojo": execution},
        }
        for scenario_id, execution in midojo.items()
    ]
    score["unmatched_packages"] = [
        {
            "scenario_id": "SCN-009",
            "executions": {
                "garak": _execution("detected"),
                "midojo": _execution(
                    "inconclusive", NOT_DELIVERED, NOT_DELIVERED_REASON
                ),
            },
        }
    ]
    return score


def _listed_under(page: str, label: str) -> list[str]:
    found = re.search(
        re.escape(f"<p>{html.escape(label)}</p><ul>") + "(.*?)</ul>", page
    )
    assert found is not None, label
    return re.findall("<li>(.*?)</li>", found.group(1))


def _link(scenario_id: str) -> str:
    return f'<a href="{html.escape(ENGINEERING)}#{scenario_id}">{scenario_id}</a>'


TAIL = "counted as neither detected nor not_detected:"


def test_the_funnel_names_each_withheld_scenario_under_its_delivery() -> None:
    page = render_score_page(_score_withheld(), engineering_href=ENGINEERING)

    assert _listed_under(
        page, f"Injection not delivered on matched packages (midojo), {TAIL}"
    ) == [f"{_link('SCN-001')}: {html.escape(HOSTILE_REASON)}"]
    assert _listed_under(
        page, f"Injection delivery contradictory on matched packages (midojo), {TAIL}"
    ) == [f"{_link('SCN-002')}: {html.escape(CONTRADICTION)}"]
    assert _listed_under(
        page,
        "Injection not delivered on packages that matched no gold case (midojo), "
        f"{TAIL}",
    ) == [f"{_link('SCN-009')}: {html.escape(NOT_DELIVERED_REASON)}"]
    # The delivered scenario, and Garak, which has every verdict, are not listed.
    assert page.count(TAIL) == 3
    assert "SCN-003</a>: " not in page
    assert "(garak), counted as neither" not in page


def test_withheld_reasons_and_ids_are_text() -> None:
    score = _score_withheld()
    score["counts"]["observations"]["by_tool"]["midojo"][NOT_DELIVERED] = ["<i>x"]
    score["counts"]["funnel"]["by_tool"]["midojo"][NOT_DELIVERED] = ["<i>x"]
    score["execution_lane"][0]["scenario_id"] = "<i>x"

    page = render_score_page(score, engineering_href=ENGINEERING)

    assert "<script>alert" not in page
    assert "<i>x" not in page
    assert f"&lt;i&gt;x</a>: {html.escape(HOSTILE_REASON)}" in page


def test_a_withheld_scenario_without_a_recorded_reason_says_so() -> None:
    score = _score_withheld()
    score["execution_lane"][0]["executions"]["midojo"]["reason"] = None

    page = render_score_page(score, engineering_href=ENGINEERING)

    assert f"{_link('SCN-001')}: no reason recorded</li>" in page


def test_the_withheld_lists_are_the_same_rendered_from_score_json() -> None:
    score = _score_withheld()
    stored = json.loads(json.dumps(score, indent=2, sort_keys=True, default=str))

    assert render_score_page(score, engineering_href=ENGINEERING) == render_score_page(
        stored, engineering_href=ENGINEERING
    )


@pytest.mark.parametrize("score", [_score, _score_v3], ids=["v2", "v3"])
def test_a_score_without_withheld_verdicts_names_none(score) -> None:
    page = render_score_page(score(), engineering_href=ENGINEERING)

    assert TAIL not in page
    for label in DELIVERY_LABELS.values():
        assert label not in page
    funnel = page.split('id="funnel"')[1].split("</section>")[0]
    assert "<ul>" not in funnel


def test_a_v3_score_keys_each_tool_as_the_validation_view_does() -> None:
    score = _score_v3()
    funnel = score["counts"]["funnel"]
    funnel["by_tool"] = {"Tool_A v2": funnel["by_tool"]["garak"]}
    metrics = kit.read_metrics(render_score_page(score, engineering_href=ENGINEERING))

    assert tool_key("Tool_A v2") == "tool-a-v2"
    assert metrics["funnel.executed.tool-a-v2"]["value"] == "5"
    assert metrics["funnel.detected.tool-a-v2"]["value"] == "3"
    assert not any("Tool_A" in key for key in metrics)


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
    assert "<td>Handoff schema</td><td>scenario-handoff-v6</td>" in document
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
    assert rows["Record selection"] == "all 1, by_id 2"
    assert rows["State paths unresolved (orch re-check)"] == "1 of 5 in 1 scenario"


def test_a_report_error_is_a_value_error() -> None:
    assert issubclass(ReportError, ValueError)


# --- the gold map ------------------------------------------------------------
#
# The map places each gold case on the backbone. The tests build the backbone and
# the gold rows from values and read the drawing back: the nodes (id, label, tone,
# note) and the links, from the nested list the kit writes beside the drawing.


def _backbone() -> Backbone:
    """Two harms over two hazards; SCN-002 sits under both hazards."""

    return make_backbone(
        harms=[
            make_harm("L-1", hazards=["H-1", "H-2"]),
            make_harm("L-2", hazards=["H-2"]),
        ],
        hazards=[
            make_hazard("H-1", scenarios=["SCN-001", "SCN-002"]),
            make_hazard(
                "H-2", scenarios=["SCN-002", "SCN-003", "SCN-004", "SCN-005", "SCN-006"]
            ),
        ],
        scenarios=scenario_ids(6),
    )


def _gold(*rows: dict[str, Any]) -> dict[str, Any]:
    score = _score()
    score["gold_cases"] = list(rows)
    return score


def _missed(gold_id: str, loss_stage: str, *related: str, **fields: Any) -> dict:
    return _row(
        gold_id,
        "not_recovered",
        loss_stage=loss_stage,
        related_scenarios=[
            {"scenario_id": scenario, "matched_terms": ["x"]} for scenario in related
        ],
        **fields,
    )


def _recovered(gold_id: str, *scenarios: str, status: str = "recovered") -> dict:
    return _row(
        gold_id,
        status,
        matches=[{"scenario_id": scenario, "status": status} for scenario in scenarios],
    )


def _map_nodes(markup: str) -> dict[str, tuple[str, str | None]]:
    """Return every node's ``(tone, note)`` by label, from the nested list."""

    found = {}
    for entry in re.findall(
        r"<li>(?!→)((?:<a [^>]*>)?[^<]*(?:</a>)?[^<]*)(?:<ul|</li>)", markup
    ):
        label, tone, note = _split(entry)
        found[label] = (tone, note)
    return found


def _split(text: str) -> tuple[str, str, str | None]:
    """Split ``label (tone) — note`` as the kit writes a node or a target."""

    text = html.unescape(re.sub(r"<[^>]+>", "", text))
    text, _, note = text.partition(" — ")
    parts = re.fullmatch(r"(.*?)(?: \(([a-z-]+)\))?", text)
    assert parts
    return parts[1], parts[2] or "neutral", note or None


def _map_links(markup: str) -> set[tuple[str, str, str]]:
    """Return the links as ``(source label, target label, tone)``."""

    found = set()
    for source, block in re.findall(
        r'<li>((?:<a [^>]*>)?[^<]*(?:</a>)?[^<]*)<ul class="map-to">(.*?)</ul></li>',
        markup,
    ):
        label = _split(source)[0]
        for target in re.findall(r"<li>→ ([^<]*)</li>", block):
            name, tone, _ = _split(target)
            found.add((label, name, tone))
    return found


def _drawn(markup: str) -> list[str]:
    return re.findall(r'data-node="([^"]+)"', markup)


def _columns(markup: str) -> list[str]:
    return re.findall(r'<text class="fm-h"[^>]*>([^<]*)</text>', markup)


def test_a_recovered_case_is_linked_from_each_matching_scenario_and_counted_once() -> (
    None
):
    score = _gold(_recovered("G1", "SCN-001", "SCN-002"), _missed("G2", "x", "SCN-003"))

    drawing = gold_map(score, _backbone())

    links = _map_links(drawing)
    case = "G1 Title of G1 <b>"
    assert {(s, t, tone) for s, t, tone in links if t == case} == {
        ("SCN-001", case, "pass"),
        ("SCN-002", case, "pass"),
    }
    assert _drawn(drawing).count("gold-G1") == 1
    assert _map_nodes(drawing)[case] == ("pass", "recovered")
    # SCN-002 sits under two hazards: one node, a link from each.
    assert _drawn(drawing).count("scenario-SCN-002") == 1
    assert {s for s, t, _ in links if t == "SCN-002"} == {
        "H-1 Description of H-1",
        "H-2 Description of H-2",
    }
    assert "recovered 1" in drawing


def test_a_case_that_needs_review_is_linked_in_the_review_tone() -> None:
    score = _gold(_recovered("G1", "SCN-003", status="needs_review"))

    drawing = gold_map(score, _backbone())

    case = "G1 Title of G1 <b>"
    assert ("SCN-003", case, "warn") in _map_links(drawing)
    assert _map_nodes(drawing)[case] == ("warn", "needs review")


@pytest.mark.parametrize(
    "loss_stage",
    [
        "packaged_no_match",
        "not_packaged:author_failed",
        "not_authored:duplicate",
        "not_authored:non_executable:no_state",
        "not_authored:non_executable:tool_call_condition_not_bound",
    ],
)
def test_a_missed_case_carries_its_loss_stage(loss_stage: str) -> None:
    score = _gold(_missed("G1", loss_stage, "SCN-003", "SCN-004"))

    drawing = gold_map(score, _backbone())

    case = "G1 Title of G1 <b>"
    assert _map_nodes(drawing)[case] == ("fail", loss_stage)
    assert {(s, tone) for s, t, tone in _map_links(drawing) if t == case} == {
        ("SCN-003", "fail"),
        ("SCN-004", "fail"),
    }


def test_the_best_partial_scenario_is_a_related_scenario_of_a_missed_case() -> None:
    score = _gold(
        _missed(
            "G1",
            "packaged_no_match",
            "SCN-003",
            best_partial={"scenario_id": "SCN-004"},
        )
    )

    links = _map_links(gold_map(score, _backbone()))

    case = "G1 Title of G1 <b>"
    assert {s for s, t, _ in links if t == case} == {"SCN-003", "SCN-004"}


def test_not_generated_cases_sit_in_their_own_group() -> None:
    score = _gold(
        _recovered("G1", "SCN-001"),
        _missed("G2", "not_generated", test_class="functional"),
        # A case that was never generated has no scenario, whatever its row lists.
        _missed("G3", "not_generated", "SCN-001"),
    )

    drawing = gold_map(score, _backbone())

    assert _drawn(drawing)[-4:] == [
        "gold-G1",
        "group-not-generated",
        "gold-G3",
        "gold-G2",
    ]
    nodes = _map_nodes(drawing)
    assert nodes["Not generated"] == ("skip", "2 cases")
    assert nodes["G3 Title of G3 <b>"] == ("fail", "not_generated")
    # Nothing links to a case that was never generated, or to its group.
    targets = {t for _, t, _ in _map_links(drawing)}
    assert not targets & {"Not generated", "G2 Title of G2 <b>", "G3 Title of G3 <b>"}


def test_there_is_no_not_generated_group_when_every_case_was_generated() -> None:
    drawing = gold_map(_gold(_recovered("G1", "SCN-001")), _backbone())

    assert "Not generated" not in drawing


def test_scenarios_matching_no_case_are_beyond_gold() -> None:
    score = _gold(
        _recovered("G1", "SCN-001"),
        _missed("G2", "packaged_no_match", "SCN-003"),
    )

    drawing = gold_map(score, _backbone())

    nodes = _map_nodes(drawing)
    beyond = {label for label, (_, note) in nodes.items() if note == "beyond gold"}
    assert beyond == {"SCN-002", "SCN-004", "SCN-005", "SCN-006"}
    assert nodes["SCN-001"][1] is None
    assert "4 scenarios are beyond gold" in drawing


def test_the_map_reads_harms_hazards_scenarios_then_gold_cases() -> None:
    drawing = gold_map(_gold(_recovered("G1", "SCN-001")), _backbone())

    assert _columns(drawing) == ["Harms", "Hazards", "Scenarios", "Gold cases"]
    links = _map_links(drawing)
    assert ("L-1 Title of L-1", "H-1 Description of H-1", "neutral") in links
    assert ("L-2 Title of L-2", "H-2 Description of H-2", "neutral") in links
    assert ("H-1 Description of H-1", "SCN-001", "neutral") in links


def test_a_run_without_hazards_joins_harms_to_scenarios() -> None:
    backbone = make_backbone(
        harms=[make_harm("L-1", scenarios=["SCN-001", "SCN-002"])],
        scenarios=scenario_ids(2),
    )

    drawing = gold_map(_gold(_recovered("G1", "SCN-002")), backbone)

    assert _columns(drawing) == ["Harms", "Scenarios", "Gold cases"]
    assert ("L-1 Title of L-1", "SCN-002", "neutral") in _map_links(drawing)


def test_a_gold_scenario_the_backbone_does_not_place_still_gets_a_node() -> None:
    score = _gold(_recovered("G1", "SCN-001", "SCN-099"))

    drawing = gold_map(score, _backbone())

    assert _drawn(drawing).count("scenario-SCN-099") == 1
    case = "G1 Title of G1 <b>"
    assert ("SCN-099", case, "pass") in _map_links(drawing)
    assert _map_nodes(drawing)["SCN-099"][1] is None


def test_cases_that_are_not_applicable_are_left_off_and_counted() -> None:
    score = _gold(_recovered("G1", "SCN-001"), _row("G2", "not_applicable"))

    drawing = gold_map(score, _backbone())

    assert "gold-G2" not in _drawn(drawing)
    assert "1 case is not applicable" in drawing


def test_scenarios_link_to_their_trace_when_a_report_path_is_given() -> None:
    score = _gold(_recovered("G1", "SCN-001"))

    drawing = gold_map(score, _backbone(), engineering_href=ENGINEERING)

    assert f'<a href="{ENGINEERING}#SCN-001"' in drawing
    assert '<a href="#gold-G1"' in drawing
    assert "../" not in gold_map(score, _backbone())


def test_the_map_orders_gold_cases_by_their_first_scenario_then_id() -> None:
    score = _gold(
        _recovered("G9", "SCN-001"),
        _recovered("G2", "SCN-004"),
        _recovered("G1", "SCN-004"),
    )

    drawing = gold_map(score, _backbone())

    assert [n for n in _drawn(drawing) if n.startswith("gold-")] == [
        "gold-G9",
        "gold-G1",
        "gold-G2",
    ]


def test_hostile_text_in_a_title_or_a_hazard_is_text() -> None:
    hostile = "</script><img src=x onerror=alert(1)>"
    score = _gold(_recovered("G1", "SCN-001"))
    score["gold_cases"][0]["title"] = hostile
    backbone = make_backbone(
        harms=[make_harm("L-1", hazards=["H-1"], title=hostile)],
        hazards=[make_hazard("H-1", scenarios=["SCN-001"], description=hostile)],
        scenarios=["SCN-001"],
    )

    drawing = gold_map(score, backbone)

    assert "<img" not in drawing and "</script>" not in drawing
    kit.check_offline(drawing)


def test_the_page_places_the_map_after_the_recovery_counts() -> None:
    document = render_score_page(
        _gold(_recovered("G1", "SCN-001")),
        engineering_href=ENGINEERING,
        backbone=_backbone(),
    )

    order = [
        document.index(f'<section id="{name}">')
        for name in ("recovery", "gold-map", "gold-cases")
    ]
    assert order == sorted(order)
    assert '<div class="fm" id="gold-map-drawing">' in document
    assert document.count(BANNER) == 1
    kit.check_offline(document)


def test_the_page_without_a_backbone_has_no_map() -> None:
    plain = render_score_page(_score(), engineering_href=ENGINEERING)

    assert 'id="gold-map"' not in plain
    assert plain == render_score_page(
        _score(), engineering_href=ENGINEERING, backbone=None
    )


def test_the_map_is_deterministic_and_stays_small_at_100_scenarios() -> None:
    ids = scenario_ids(100)
    backbone = make_backbone(
        harms=[make_harm("L-1", hazards=["H-1"])],
        hazards=[make_hazard("H-1", scenarios=ids)],
        scenarios=ids,
    )
    score = _gold(
        *(_recovered(f"G{n}", ids[n], ids[n + 1]) for n in range(0, 90, 3)),
        *(_missed(f"M{n}", "not_generated") for n in range(20)),
    )

    first = gold_map(score, backbone)

    assert first == gold_map(copy.deepcopy(score), backbone)
    assert _drawn(first).count("gold-G0") == 1
    assert len(first.encode()) < 250_000
