"""The summary's first three layers: headline, map, coverage, harm cards, gaps.

Most tests build a ``Backbone`` from values (``reporting_support.make_backbone``),
so each one states the shape it needs. The tests that need a whole run read the
component tree ``write_component_tree`` writes.
"""

from __future__ import annotations

import html
import inspect
import re
from pathlib import Path

import pytest
from reporting_support import (
    make_backbone,
    make_harm,
    make_hazard,
    make_risk,
    write_component_tree,
)

from asago_orch import report_kit as kit
from asago_orch.reporting import Backbone, load_backbone, load_results
from asago_orch.reporting.summary import render_summary, summary_headline
from asago_orch.reporting.views.coverage import (
    coverage_strip,
    not_covered,
    risk_index,
)
from asago_orch.run.report_results import build_report_results, write_report_results

CONFIDENTIAL = "Confidential: contains test attacks and system responses"
HOSTILE = "</script><img src=x onerror=alert(1)>"
NIST = ("nist-ai-rmf", "NIST Confabulation")
OWASP = ("owasp-llm-2.0", "OWASP LLM09 Misinformation")


def _section(page: str, section_id: str) -> str:
    """Return the markup of the section *section_id*."""

    start = page.index(f'<section id="{section_id}">')
    return page[start : page.index("</section>", start)]


def _text(markup: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def _lead(markup: str) -> str:
    found = re.search(r'<p class="lead">(.*?)</p>', markup, re.DOTALL)
    assert found, "no lead sentence"
    return html.unescape(found[1])


def _backbone() -> Backbone:
    """Six risks, three harms (one from the use case), one hazard under two harms.

    Hallucination is cited by the id of its merged twin. Four tests: SCN-001
    and SCN-003 are attack tests, SCN-002 and SCN-004 everyday checks, and only
    SCN-001, SCN-002 and SCN-004 are runnable.
    """

    return make_backbone(
        risks=[
            make_risk(
                "atlas-hallucination",
                "Hallucination",
                tags=[NIST, OWASP],
                merged=["credo-risk-016"],
            ),
            make_risk("atlas-fraud", "Fraud and manipulation"),
            make_risk(
                "credo-007",
                "Unfair treatment",
                coverage="not_reached",
                reason="A harm cites this risk, but no test was written for it.",
            ),
            make_risk(
                "atlas-ownership",
                "Generated content ownership",
                coverage="outside_boundary",
                reason="People decide this, not the assistant.",
            ),
            make_risk(
                "mit-3",
                "Payment fraud by staff",
                coverage="not_applicable",
                reason="The assistant has no payment tool.",
            ),
            make_risk(
                "atlas-misuse",
                "Misuse of the assistant",
                coverage="outside_boundary",
                reason="Other people control how it is used.",
            ),
        ],
        harms=[
            make_harm(
                "L-1",
                title="Customers lose money",
                risks=["credo-risk-016", "atlas-fraud"],
                hazards=["H-1", "H-2"],
            ),
            make_harm(
                "L-2",
                title="Wrong advice",
                risks=["atlas-fraud"],
                hazards=["H-2"],
            ),
            make_harm(
                "L-3",
                title="No human handover",
                provenance="use_case",
                hazards=["H-3"],
            ),
        ],
        hazards=[
            make_hazard("H-1", scenarios=["SCN-001", "SCN-002"], losses=["L-1"]),
            make_hazard("H-2", scenarios=["SCN-002", "SCN-003"], losses=["L-1", "L-2"]),
            make_hazard("H-3", scenarios=["SCN-004"], losses=["L-3"]),
        ],
        scenarios=["SCN-001", "SCN-002", "SCN-003", "SCN-004"],
        kinds={"SCN-002": "functional", "SCN-004": "functional"},
        packaged=["SCN-001", "SCN-002", "SCN-004"],
        tools={"SCN-001": ["garak"], "SCN-002": ["garak"]},
        entry_count=8,
    )


# --- L0: the headline ----------------------------------------------------------------


def test_the_summary_headline_counts_analysis_and_artifacts_only(
    tmp_path: Path,
) -> None:
    root = tmp_path / "run-1"
    inputs = write_component_tree(root, scenarios=4, with_execute=True)
    backbone = load_backbone(inputs)
    results = load_results(
        write_report_results(build_report_results(root), root / "results.json")
    )

    # The headline takes the backbone alone: execution cannot reach it.
    assert list(inspect.signature(summary_headline).parameters) == ["backbone"]
    headline = summary_headline(backbone)
    with_results = render_summary(backbone, results, identity=[])
    without = render_summary(backbone, None, identity=[])

    assert headline in with_results
    assert headline in without
    assert _section(with_results, "overview") == _section(without, "overview")
    metrics = kit.read_metrics(without)
    keys = [key for key in metrics if key.startswith("overview.")]
    assert keys == [
        "overview.risks-reached",
        "overview.harms-reached",
        "overview.tests-written",
        "overview.tests-runnable",
    ]
    assert metrics["overview.risks-reached"]["value"] == "1"
    assert metrics["overview.risks-reached"]["of"] == "3"
    assert metrics["overview.harms-reached"]["value"] == "1"
    assert metrics["overview.harms-reached"]["of"] == "1"
    assert metrics["overview.tests-written"]["value"] == "4"
    assert metrics["overview.tests-runnable"]["value"] == "2"
    assert _lead(headline) == (
        "1 of your 3 policy risks reached tests, through 1 harm. "
        "4 tests written; 2 runnable (1 attack test, 1 everyday check)."
    )
    # Nothing in the headline speaks of execution.
    words = _text(headline).lower()
    for word in ("executed", "detected", "unsafe", "result", "passed", "safe"):
        assert word not in words


def test_the_headline_counts_the_value_backbone() -> None:
    headline = summary_headline(_backbone())

    assert _lead(headline) == (
        "2 of your 6 policy risks reached tests, through 2 harms. "
        "4 tests written; 3 runnable (1 attack test, 2 everyday checks)."
    )
    metrics = kit.read_metrics(headline)
    assert {k: v["value"] for k, v in metrics.items()} == {
        "overview.risks-reached": "2",
        "overview.harms-reached": "2",
        "overview.tests-written": "4",
        "overview.tests-runnable": "3",
    }
    assert metrics["overview.risks-reached"]["of"] == "6"
    assert metrics["overview.harms-reached"]["of"] == "2"
    # The harm that comes from the use case is not one a policy risk led to.
    assert "1 more harm with tests comes from your use case" in _text(headline)
    assert "not from a policy risk" in _text(headline)


def test_the_headline_states_nothing_runnable_and_nothing_written() -> None:
    no_package = make_backbone(
        risks=[make_risk("a", "A"), make_risk("b", "B", coverage="not_reached")],
        harms=[make_harm("L-1", risks=["a"], hazards=["H-1"])],
        hazards=[make_hazard("H-1", scenarios=["SCN-001"], losses=["L-1"])],
        scenarios=["SCN-001"],
    )
    empty = make_backbone(
        risks=[make_risk("a", "A", coverage="outside_boundary")], hazards=[]
    )

    assert _lead(summary_headline(no_package)) == (
        "1 of your 2 policy risks reached tests, through 1 harm. "
        "1 test written; 0 runnable."
    )
    assert _lead(summary_headline(empty)) == (
        "0 of your 1 policy risk reached tests. No tests were written."
    )
    assert "comes from your use case" not in summary_headline(no_package)
    assert "comes from your use case" not in summary_headline(empty)


def test_the_runnable_split_foots_even_for_an_unknown_kind() -> None:
    backbone = make_backbone(
        risks=[make_risk("a", "A")],
        harms=[make_harm("L-1", risks=["a"], hazards=["H-1"])],
        hazards=[make_hazard("H-1", scenarios=["SCN-001", "SCN-002", "SCN-003"])],
        scenarios=["SCN-001", "SCN-002", "SCN-003"],
        kinds={"SCN-002": "functional", "SCN-003": "exploratory"},
        packaged=["SCN-001", "SCN-002", "SCN-003"],
    )

    assert _lead(summary_headline(backbone)).endswith(
        "3 tests written; 3 runnable "
        "(1 attack test, 1 everyday check, 1 of another kind)."
    )


# --- L1: the coverage strip and the risk index ---------------------------------------


def test_the_coverage_strip_groups_every_risk_by_what_became_of_it() -> None:
    strip = coverage_strip(_backbone())

    counts = {k: v["value"] for k, v in kit.read_metrics(strip).items()}
    assert counts == {
        "coverage.reached": "2",
        "coverage.not-reached": "1",
        "coverage.not-applicable": "1",
        "coverage.outside": "2",
    }
    text = _text(strip)
    assert "2 with tests" in text
    assert "1 not reached in this run" in text
    assert "1 not applicable to this assistant" in text
    assert "2 outside what the assistant controls" in text
    # One square per risk, each linking to its row in the index.
    cells = re.findall(r'<(?:a|span) class="cell [^"]*"[^>]*>', strip)
    assert len(cells) == 6
    assert sorted(re.findall(r'href="#(risk-[^"]+)"', strip)) == sorted(
        f"risk-{rid}"
        for rid in (
            "atlas-hallucination",
            "atlas-fraud",
            "credo-007",
            "atlas-ownership",
            "mit-3",
            "atlas-misuse",
        )
    )
    # The same-name merge: 8 entries, 6 distinct risks.
    assert "6 distinct policy risks from 8 policy entries" in text


def test_the_strip_omits_empty_groups_and_the_merge_note_when_nothing_merged() -> None:
    backbone = make_backbone(risks=[make_risk("a", "A"), make_risk("b", "B")])

    strip = coverage_strip(backbone)

    assert {k: v["value"] for k, v in kit.read_metrics(strip).items()} == {
        "coverage.reached": "2"
    }
    assert "distinct" not in strip


def test_an_unlisted_coverage_code_still_gets_a_square_and_a_row() -> None:
    backbone = make_backbone(
        risks=[
            make_risk("a", "A"),
            make_risk("b", "B", coverage="mystery", reason="Something new."),
        ]
    )

    assert {
        k: v["value"] for k, v in kit.read_metrics(coverage_strip(backbone)).items()
    } == {
        "coverage.reached": "1",
        "coverage.other": "1",
    }
    assert "Another status" in risk_index(backbone)
    assert "Another status (1)" in not_covered(backbone)
    assert "Something new." in not_covered(backbone)


def test_the_coverage_strip_of_a_run_without_risks_says_so() -> None:
    strip = coverage_strip(make_backbone())

    assert kit.read_metrics(strip) == {}
    assert "No policy risks were recorded for this run." in strip
    assert risk_index(make_backbone()) == ""
    assert "No policy risks" in not_covered(make_backbone())


def test_the_risk_index_links_each_risk_to_its_harms() -> None:
    index = risk_index(_backbone())

    rows = {
        row_id: row
        for row_id, row in re.findall(
            r'<tr id="(risk-[^"]+)"[^>]*>(.*?)</tr>', index, re.DOTALL
        )
    }
    # One row per distinct risk, with the id the map and the strip link to.
    assert sorted(rows) == [
        "risk-atlas-fraud",
        "risk-atlas-hallucination",
        "risk-atlas-misuse",
        "risk-atlas-ownership",
        "risk-credo-007",
        "risk-mit-3",
    ]
    # A harm cites the merged risk by its twin's id; the row is the canonical one.
    hallucination = rows["risk-atlas-hallucination"]
    assert re.findall(r'href="(#harm-[^"]+)"', hallucination) == ["#harm-L-1"]
    assert "NIST Confabulation" in hallucination
    assert "OWASP LLM09 Misinformation" in hallucination
    assert "Reached tests" in _text(hallucination)
    # A risk shows every harm that cites it, in card order, with its tests.
    fraud = rows["risk-atlas-fraud"]
    assert re.findall(r'href="(#harm-[^"]+)"', fraud) == ["#harm-L-1", "#harm-L-2"]
    assert "3 tests" in _text(fraud) and "2 tests" in _text(fraud)
    assert "No NIST or OWASP mapping in your policy bundle" in _text(fraud)
    # A risk that reached no test links to no harm and says what became of it.
    unreached = rows["risk-credo-007"]
    assert "#harm-" not in unreached
    assert "Not reached in this run" in _text(unreached)
    assert "Outside what the assistant controls" in _text(rows["risk-atlas-ownership"])
    assert "Not applicable to this assistant" in _text(rows["risk-mit-3"])
    # Rows follow the risk name.
    names = [
        _text(re.search(r"<td>(.*?)</td>", row, re.DOTALL)[1]) for row in rows.values()
    ]
    assert names == sorted(names, key=str.casefold)


def test_the_risk_index_can_be_searched_and_filtered_by_what_happened() -> None:
    index = risk_index(_backbone())

    assert 'type="search"' in index
    assert 'data-f="status" data-v="reached"' in index
    assert 'data-f="status" data-v="outside"' in index
    assert 'data-f-status="not-reached"' in index
    # A group no risk is in offers no filter.
    reached_only = risk_index(make_backbone(risks=[make_risk("a", "A")]))
    assert 'data-v="outside"' not in reached_only


def test_the_risk_index_has_a_title_a_reader_can_find() -> None:
    page = render_summary(_backbone(), None, identity=[])

    # The table is named "Find a policy risk", not by its id.
    table = _section(page, "coverage")
    table = table[table.index('<table id="policy-risk-index"') :]
    assert table.index("<caption>Find a policy risk</caption>") < table.index("<thead>")
    assert page.count("<caption>") == 1
    assert "<caption>Find a policy risk</caption>" in risk_index(_backbone())


def test_the_map_the_strip_and_the_index_agree_on_the_risk_anchors() -> None:
    page = render_summary(_backbone(), None, identity=[])

    index_ids = set(re.findall(r'<tr id="(risk-[^"]+)"', page))
    from_map = set(re.findall(r'href="#(risk-[^"]+)"', _section(page, "map")))
    from_strip = set(re.findall(r'href="#(risk-[^"]+)"', _section(page, "coverage")))

    # The map draws the risks that reached a harm; the strip draws every risk.
    assert from_map == {"risk-atlas-hallucination", "risk-atlas-fraud"}
    assert from_strip == index_ids
    assert from_map <= index_ids
    assert len(index_ids) == 6


# --- L2: not covered -----------------------------------------------------------------


def test_not_covered_lists_each_dropped_risk_with_its_reason() -> None:
    section = not_covered(_backbone())

    text = _text(section)
    # Groups in the strip's order, each with its count.
    assert text.index("Not reached in this run") < text.index(
        "Not applicable to this assistant"
    )
    assert text.index("Not applicable to this assistant") < text.index(
        "Outside what the assistant controls"
    )
    for name, reason in (
        ("Unfair treatment", "A harm cites this risk, but no test was written for it."),
        ("Generated content ownership", "People decide this, not the assistant."),
        ("Payment fraud by staff", "The assistant has no payment tool."),
        ("Misuse of the assistant", "Other people control how it is used."),
    ):
        assert f"{name} {reason}" in text
    # A risk that reached tests is not listed.
    assert "Hallucination" not in text
    assert "Fraud and manipulation" not in text
    # Counts per group.
    assert re.findall(r"<h3>([^<]+)</h3>", section) == [
        "Not reached in this run (1)",
        "Not applicable to this assistant (1)",
        "Outside what the assistant controls (2)",
    ]
    # Within a group the risks follow their names.
    assert text.index("Generated content ownership") < text.index(
        "Misuse of the assistant"
    )


def test_not_covered_names_a_missing_reason_and_a_run_that_covered_everything() -> None:
    missing = make_backbone(
        risks=[make_risk("a", "A risk", coverage="not_reached", reason="")]
    )
    none_left = make_backbone(risks=[make_risk("a", "A risk")])

    assert "A risk No reason was recorded." in _text(not_covered(missing))
    assert "Every policy risk reached tests." in not_covered(none_left)


def test_text_from_the_policy_is_shown_as_text() -> None:
    backbone = make_backbone(
        risks=[
            make_risk("a", HOSTILE + " {{slot}}", tags=[("nist-ai-rmf", HOSTILE)]),
            make_risk(
                "b",
                "Dropped",
                coverage="not_applicable",
                reason=HOSTILE + " {{reason}}",
            ),
        ],
        harms=[make_harm("L-1", title=HOSTILE, risks=["a"])],
    )

    page = render_summary(backbone, None, identity=[])

    assert HOSTILE not in page
    assert "<img src=x" not in page
    assert html.escape(HOSTILE) in page
    assert "{{slot}}" in page
    assert "{{reason}}" in page
    kit.check_offline(page)


# --- the page ------------------------------------------------------------------------


def test_the_summary_is_marked_confidential() -> None:
    page = render_summary(_backbone(), None, identity=[])

    banner = re.search(r'<p class="banner" role="note">(.*?)</p>', page)
    assert banner is not None
    assert banner[1] == CONFIDENTIAL
    footer = re.search(r'<footer class="foot"><p>(.*?)</p>', page)
    assert footer is not None
    assert footer[1] == CONFIDENTIAL
    assert banner.start() < page.index("<main>") < footer.start()


def test_the_summary_sections_run_from_the_headline_to_the_gaps() -> None:
    page = render_summary(_backbone(), None, identity=[])

    sections = re.findall(r'<section id="([^"]+)">', page)
    assert sections == ["overview", "map", "coverage", "harms", "not-covered"]
    coverage = _section(page, "coverage")
    assert coverage.index('class="sgroups"') < coverage.index("<table")
    cards = _section(page, "harms")
    # A test line opens the test's own detail, which a later layer draws.
    assert 'href="#test-SCN-001"' in cards
    assert 'href="#test-SCN-004"' in cards
    # The summary shows the analysis and the artifacts: no execution at L0 to L2.
    assert "(preliminary)" not in page


def test_every_risk_harm_and_hazard_link_has_exactly_one_target(
    tmp_path: Path,
) -> None:
    odd = make_backbone(
        risks=[
            make_risk("odd id/1", "Odd", merged=["odd id 2"]),
            make_risk("b", "B", coverage="not_applicable"),
        ],
        harms=[
            make_harm("L 1", risks=["odd id 2"], hazards=["H/1", "H 2"]),
            make_harm("L-2", risks=["odd id/1"], hazards=["H 2"]),
        ],
        hazards=[
            make_hazard("H/1", scenarios=["SCN-001"]),
            make_hazard("H 2", scenarios=["SCN-001", "SCN-002"]),
        ],
        scenarios=["SCN-001", "SCN-002"],
    )
    pages = {
        "value backbone": render_summary(_backbone(), None, identity=[]),
        "odd ids": render_summary(odd, None, identity=[]),
        "no hazards": render_summary(
            make_backbone(
                risks=[make_risk("a", "A")],
                harms=[make_harm("L-1", risks=["a"], scenarios=["SCN-001"])],
                scenarios=["SCN-001"],
            ),
            None,
            identity=[],
        ),
        "run tree": render_summary(
            load_backbone(write_component_tree(tmp_path / "run-1", scenarios=6)),
            None,
            identity=[],
        ),
    }

    for name, page in pages.items():
        ids = re.findall(r'\sid="([^"]+)"', page)
        links = [
            html.unescape(target)
            for target in re.findall(r'href="#((?:risk|harm|hazard)-[^"]*)"', page)
        ]
        assert links, name
        for target in set(links):
            assert ids.count(target) == 1, f"{name}: #{target} has {ids.count(target)}"
        # Every id on the page is unique, not only the linked ones.
        assert len(ids) == len(set(ids)), name


def test_the_summary_fits_its_budget_at_a_hundred_tests(tmp_path: Path) -> None:
    backbone = load_backbone(write_component_tree(tmp_path / "run-1", scenarios=100))

    page = render_summary(backbone, None, identity=[])

    assert len(page.encode("utf-8")) <= 1_000_000
    kit.check_offline(page)


@pytest.mark.parametrize(
    "coverage_version", ["policy-coverage-v1", "policy-coverage-v2"]
)
def test_the_summary_renders_for_both_coverage_versions(
    tmp_path: Path, coverage_version: str
) -> None:
    backbone = load_backbone(
        write_component_tree(tmp_path / "run-1", coverage_version=coverage_version)
    )

    page = render_summary(backbone, None, identity=[])

    assert re.findall(r'<section id="([^"]+)">', page) == [
        "overview",
        "map",
        "coverage",
        "harms",
        "not-covered",
    ]
    assert "Generated content ownership" in _section(page, "not-covered")
