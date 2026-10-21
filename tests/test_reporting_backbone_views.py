"""The shared backbone views: the map and the harm cards.

Most tests build a ``Backbone`` from values, so each one states the shape it
needs. The tests that need a whole run (tools, packages, 100 scenarios) read
the component tree ``reporting_support.write_component_tree`` writes.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
from reporting_support import V1, write_component_tree

from asago_orch import report_kit as kit
from asago_orch.reporting import Backbone, RunResults, load_backbone
from asago_orch.reporting.model import (
    POLICY_COVERAGE_V1,
    POLICY_COVERAGE_V2,
    Bundle,
    Harm,
    Hazard,
    Package,
    Risk,
    Scenario,
)
from asago_orch.reporting.results import ScenarioResult, TwinPair
from asago_orch.reporting.views import backbone_map, harm_cards
from asago_orch.reporting.views.backbone import tool_name

PRELIMINARY = "Results from the current orchestration (preliminary)"
HOSTILE = "</script><img src=x onerror=alert(1)>"


def _href(scenario_id: str) -> str:
    return f"tests/{scenario_id}.html"


def _risk(
    risk_id: str,
    name: str,
    *,
    tags: Sequence[tuple[str, str]] = (),
    merged: Sequence[str] = (),
) -> Risk:
    return Risk(
        risk_id=risk_id,
        display_name=name,
        coverage="scenarios",
        reason=None,
        loss_ids=(),
        tags=tuple(tags),
        mitigations=(),
        merged_ids=(risk_id, *merged),
    )


def _harm(
    loss_id: str,
    *,
    title: str | None = None,
    risks: Sequence[str] = (),
    scenarios: Sequence[str] = (),
    hazards: Sequence[str] = (),
    provenance: str = "risk_card",
) -> Harm:
    return Harm(
        loss_id=loss_id,
        title=title or f"Title of {loss_id}",
        text=f"Text of {loss_id}",
        provenance=provenance,
        risk_ids=tuple(risks),
        scenario_ids=tuple(scenarios),
        hazard_ids=tuple(hazards),
    )


def _hazard(
    hazard_id: str,
    *,
    scenarios: Sequence[str] = (),
    losses: Sequence[str] = (),
    description: str | None = None,
) -> Hazard:
    return Hazard(
        hazard_id=hazard_id,
        description=description or f"Description of {hazard_id}",
        loss_ids=tuple(losses),
        scenario_ids=tuple(scenarios),
    )


def _scenario(scenario_id: str, kind: str = "adversarial") -> Scenario:
    return Scenario(
        scenario_id=scenario_id,
        kind=kind,
        title=f"Title of {scenario_id}",
        narrative="",
        gherkin_text="",
        deduplication=None,
        documented_operations=(),
        handoff={},
    )


def _package(scenario_id: str) -> Package:
    return Package(
        scenario_id=scenario_id,
        claim_level=None,
        delivery=None,
        turns=(),
        judge=None,
        condition=None,
        examples={},
        explanation=None,
        prerequisites=(),
    )


def _backbone(
    *,
    harms: Sequence[Harm],
    hazards: Sequence[Hazard] | None = None,
    risks: Sequence[Risk] = (),
    scenarios: Sequence[str] = (),
    kinds: Mapping[str, str] | None = None,
    packaged: Sequence[str] = (),
    tools: Mapping[str, Sequence[str]] | None = None,
) -> Backbone:
    """Return a backbone; *hazards* None means coverage without hazards.

    *tools* maps a scenario id to the tools that compiled a bundle for it.
    """

    kinds = kinds or {}
    return Backbone(
        coverage_version=POLICY_COVERAGE_V1 if hazards is None else POLICY_COVERAGE_V2,
        entry_count=len(risks),
        risk_count=len(risks),
        risks=tuple(risks),
        harms=tuple(harms),
        hazards=tuple(hazards or ()),
        scenarios={
            sid: _scenario(sid, kinds.get(sid, "adversarial")) for sid in scenarios
        },
        packages={sid: _package(sid) for sid in packaged},
        bundles={
            sid: tuple(Bundle(tool, sid, {}) for tool in names)
            for sid, names in (tools or {}).items()
        },
        gaps={},
        authoring={},
        executions={},
        attack_flows={},
    )


def _result(outcome: str | None = "not_detected") -> ScenarioResult:
    return ScenarioResult(
        execution_status="completed",
        detector_outcome=outcome,
        violation_class=None,
        judge_verdict=None,
        attempt_count=1,
        watched_operations=None,
        attempted_operations=None,
    )


def _results(
    outcomes: Mapping[str, str | None], twin_only: Sequence[str] | None = None
) -> RunResults:
    """Return results; *twin_only* None means a run without a twin run."""

    twin = None
    if twin_only is not None:
        twin = {
            sid: TwinPair(
                cell="twin_only" if sid in twin_only else "neither",
                reasons=(),
                twin_outcome=None,
                twin_violation_class=None,
            )
            for sid in outcomes
        }
    return RunResults(
        run_id="run-1",
        tools=("garak",),
        scenarios={sid: _result(outcome) for sid, outcome in outcomes.items()},
        twin_run=None if twin is None else "run-1-twin",
        twin=twin,
        recovery=None,
    )


def _tree(tmp_path: Path, **options: Any) -> Backbone:
    return load_backbone(write_component_tree(tmp_path, **options))


def _harm_order(html: str) -> list[str]:
    return re.findall(r'<details id="harm-([^"]+)"', html)


def _card(html: str, loss_id: str) -> str:
    """Return the markup of one harm card: up to the next card or the end."""

    start = html.index(f'<details id="harm-{loss_id}"')
    following = html.find('<details id="harm-', start + 1)
    return html[start:] if following < 0 else html[start:following]


def _hazard_section(card: str, hazard_id: str) -> str:
    start = card.index(f'<details id="hazard-{hazard_id}"')
    following = card.find('<details id="hazard-', start + 1)
    return card[start:] if following < 0 else card[start:following]


def _nodes(html: str) -> list[str]:
    """Return the node ids the map's drawing holds, in drawing order."""

    return re.findall(r'data-node="([^"]+)"', html)


def _node_text(html: str, node: str) -> str:
    """Return the label lines of one drawn node, joined by spaces."""

    drawn = re.search(rf'data-node="{re.escape(node)}">(.*?)</g>', html, re.S)
    assert drawn, f"no node {node}"
    return " ".join(re.findall(r"<text[^>]*>([^<]*)</text>", drawn[1]))


def _columns(html: str) -> list[str]:
    return re.findall(r'<text class="fm-h"[^>]*>([^<]*)</text>', html)


def _links(html: str) -> dict[str, list[str]]:
    """Return each node label's targets from the map's nested list."""

    found: dict[str, list[str]] = {}
    for match in re.finditer(
        r"<li>(?:<a [^>]*>)?([^<]*?)(?:</a>)?(?: \([a-z-]+\))?(?: — [^<]*)?"
        r'<ul class="map-to">(.*?)</ul></li>',
        html,
    ):
        found[match[1]] = re.findall(r"<li>→ ([^<]*?)(?: \([a-z-]+\))?</li>", match[2])
    return found


def test_harm_cards_order_by_policy_risks_then_tests_then_id() -> None:
    risks = [
        _risk("r1", "Risk one", merged=("r1-old",)),
        _risk("r2", "Risk two"),
    ]
    backbone = _backbone(
        risks=risks,
        harms=[
            _harm("L-10", risks=["r1"], scenarios=["SCN-001"]),
            _harm("L-9", risks=["r1"], scenarios=["SCN-001"]),
            _harm("L-2", risks=["r1"], scenarios=["SCN-001", "SCN-002", "SCN-003"]),
            _harm("L-3", risks=["r1", "r2"]),
            # A harm may cite a risk by any id it merged; two ids of one risk are
            # one policy risk.
            _harm("L-4", risks=["r1-old", "r2"], scenarios=["SCN-001"]),
            _harm("L-5", risks=["r1-old", "r1"], scenarios=["SCN-001"]),
            _harm("L-1", provenance="use_case", scenarios=["SCN-001"] * 2),
        ],
    )

    html = harm_cards(backbone, audience="end user", test_href=_href)

    # Two policy risks first (L-4 has a test, L-3 none); then one risk with more
    # tests; then the natural id (L-9 before L-10); a harm without a policy risk
    # last, whatever its tests.
    assert _harm_order(html) == ["L-4", "L-3", "L-2", "L-5", "L-9", "L-10", "L-1"]


def test_a_harm_card_groups_tests_under_its_hazards(tmp_path: Path) -> None:
    backbone = _tree(tmp_path, scenarios=4)

    html = harm_cards(backbone, audience="end user", test_href=_href)

    assert _harm_order(html) == ["L-1", "L-2"]
    first = _card(html, "L-1")
    assert "Customers lose money" in first
    # The policy risk, with the tags the coverage lists.
    for text in (
        "Hallucination",
        "NIST AI 600-1 Confabulation",
        "OWASP LLM07:2026 Misinformation",
    ):
        assert text in first
    assert "How it can happen" in first
    under_h1 = _hazard_section(first, "H-1")
    assert "The assistant refunds an order that is not the customer&#x27;s." in (
        under_h1
    )
    # H-1 holds the odd scenarios, each linked through test_href.
    assert 'href="tests/SCN-001.html"' in under_h1
    assert 'href="tests/SCN-003.html"' in under_h1
    assert "SCN-002" not in under_h1
    # A line shows the title, the kind and the tools the test was prepared for.
    assert "A customer asks for refund 1" in under_h1
    assert "Attack test" in under_h1
    assert "Garak" in under_h1
    second = _card(html, "L-2")
    assert "From your use case" in second
    assert "Your policy risks" not in second
    assert "Everyday-use check" in _hazard_section(second, "H-2")
    assert 'href="tests/SCN-002.html"' in _hazard_section(second, "H-2")
    # A hazard no scenario names stays, marked as having no tests.
    assert "No tests" in _hazard_section(second, "H-3")
    # Four tests in two hazards leave nothing to fold.
    assert "Show" not in html


def test_the_first_three_tests_are_open_and_the_rest_sit_behind_show_more(
    tmp_path: Path,
) -> None:
    backbone = _tree(tmp_path, scenarios=10)  # H-1 holds SCN-001, 003, 005, 007, 009

    html = harm_cards(backbone, audience="end user", test_href=_href)

    section = _hazard_section(_card(html, "L-1"), "H-1")
    before, after = section.split("Show 2 more")
    for sid in ("SCN-001", "SCN-003", "SCN-005"):
        assert f'href="tests/{sid}.html"' in before
    for sid in ("SCN-007", "SCN-009"):
        assert f'href="tests/{sid}.html"' not in before
        assert f'href="tests/{sid}.html"' in after


def test_older_coverage_lists_tests_directly_and_says_why(tmp_path: Path) -> None:
    backbone = _tree(tmp_path, coverage_version=V1, scenarios=6)
    assert not backbone.has_hazards

    html = harm_cards(backbone, audience="end user", test_href=_href)

    card = _card(html, "L-1")
    assert "predates hazards" in card
    assert "How it can happen" not in html
    assert 'id="hazard-' not in html
    # The harm's own scenarios are listed under it.
    for sid in ("SCN-001", "SCN-003", "SCN-005"):
        assert f'href="tests/{sid}.html"' in card
    assert "SCN-002" not in card
    # Folding applies to the direct list as well.
    harm = _harm("L-1", scenarios=[f"SCN-{n:03d}" for n in range(1, 8)])
    long = harm_cards(
        _backbone(harms=[harm], scenarios=list(harm.scenario_ids)),
        audience="end user",
        test_href=_href,
    )
    assert "Show 4 more" in long


def test_the_map_omits_the_hazard_column_without_hazards(tmp_path: Path) -> None:
    older = _tree(tmp_path / "older", coverage_version=V1, scenarios=4)
    current = _tree(tmp_path / "current", scenarios=4)

    without = backbone_map(older, audience="end user")
    with_hazards = backbone_map(current, audience="end user")

    assert _columns(without) == [
        "Your policy risks",
        "Harms",
        "Tests",
        "Tools that run them",
    ]
    assert "How it can happen" not in without
    assert not [node for node in _nodes(without) if node.startswith("hazard-")]
    # The tests column holds one node per harm, joined from the harm itself.
    assert [n for n in _nodes(without) if n.startswith("tests-")] == [
        "tests-L-1",
        "tests-L-2",
    ]
    assert _links(without)["L-1 Customers lose money"] == ["2 written · 1 runnable"]
    assert _columns(with_hazards)[:3] == [
        "Your policy risks",
        "Harms",
        "How it can happen",
    ]


def test_a_use_case_harm_is_joined_from_your_use_case(tmp_path: Path) -> None:
    backbone = _tree(tmp_path, scenarios=4)

    html = backbone_map(backbone, audience="end user")

    # L-2 is the builder's use-case harm; L-1 comes from a policy risk.
    links = _links(html)
    assert links["From your use case"] == ["L-2 No human handover"]
    assert links["Hallucination"] == ["L-1 Customers lose money"]
    assert 'data-node="from-use-case"' in html
    # With no use-case harm there is no such box.
    plain = _backbone(
        risks=[_risk("r1", "Risk one")],
        harms=[_harm("L-1", risks=["r1"])],
        hazards=[],
    )
    assert "From your use case" not in backbone_map(plain, audience="end user")


def test_the_overlap_note_appears_when_hazard_counts_exceed_the_scenarios() -> None:
    scenarios = ["SCN-001", "SCN-002", "SCN-003", "SCN-004"]

    def cards(h1: Sequence[str], h2: Sequence[str]) -> str:
        backbone = _backbone(
            harms=[_harm("L-1", hazards=["H-1", "H-2"])],
            hazards=[
                _hazard("H-1", scenarios=h1, losses=["L-1"]),
                _hazard("H-2", scenarios=h2, losses=["L-1"]),
            ],
            scenarios=scenarios,
        )
        return harm_cards(backbone, audience="end user", test_href=_href)

    # Two tests sit under both hazards: 5 lines, 3 distinct tests.
    overlapping = cards(["SCN-001", "SCN-002", "SCN-003"], ["SCN-001", "SCN-002"])
    assert "2 tests appear under more than one hazard" in overlapping
    # The harm counts each test once: 3 tests, not 5.
    harm_chip = re.search(r'<span class="chip">(\d+ tests?)</span>', overlapping)
    assert harm_chip and harm_chip[1] == "3 tests"
    # The same tests under one hazard each need no note.
    separate = cards(["SCN-001", "SCN-002"], ["SCN-003", "SCN-004"])
    assert "more than one hazard" not in separate
    # The map says so once for the whole run.
    backbone = _backbone(
        harms=[_harm("L-1", hazards=["H-1", "H-2"])],
        hazards=[
            _hazard("H-1", scenarios=["SCN-001", "SCN-002"], losses=["L-1"]),
            _hazard("H-2", scenarios=["SCN-002"], losses=["L-1"]),
        ],
        scenarios=scenarios,
    )
    shown = backbone_map(backbone, audience="end user")
    assert "1 test appears under more than one hazard" in shown
    assert "1 tests" not in shown


def test_results_never_reorder_harm_cards() -> None:
    backbone = _backbone(
        risks=[_risk("r1", "Risk one"), _risk("r2", "Risk two")],
        harms=[
            _harm("L-1", risks=["r1", "r2"], hazards=["H-1"]),
            _harm("L-2", risks=["r1"], hazards=["H-2"]),
            _harm("L-3", hazards=["H-3"], provenance="use_case"),
        ],
        hazards=[
            _hazard("H-1", scenarios=["SCN-001"], losses=["L-1"]),
            _hazard("H-2", scenarios=["SCN-002", "SCN-003"], losses=["L-2"]),
            _hazard("H-3", scenarios=["SCN-004", "SCN-005"], losses=["L-3"]),
        ],
        scenarios=[f"SCN-{n:03d}" for n in range(1, 6)],
    )
    # The last card's tests are all detected and the first card's are not run.
    results = _results(
        {
            "SCN-002": "not_detected",
            "SCN-003": "not_detected",
            "SCN-004": "detected",
            "SCN-005": "detected",
        },
        twin_only=["SCN-004"],
    )

    bare = harm_cards(backbone, audience="developer", test_href=_href)
    with_results = harm_cards(
        backbone, audience="developer", results=results, test_href=_href
    )
    summary = harm_cards(
        backbone, audience="end user", results=results, test_href=_href
    )

    assert _harm_order(bare) == ["L-1", "L-2", "L-3"]
    assert _harm_order(with_results) == _harm_order(bare)
    assert _harm_order(summary) == _harm_order(bare)
    # A summary reader sees no result; a developer sees the results labelled.
    assert summary == harm_cards(backbone, audience="end user", test_href=_href)
    assert PRELIMINARY in with_results
    assert PRELIMINARY not in bare
    assert "Detected" in with_results


def test_the_map_has_one_tests_node_per_hazard_at_100_scenarios(
    tmp_path: Path,
) -> None:
    backbone = _tree(tmp_path, scenarios=100)

    html = backbone_map(backbone, audience="end user")

    nodes = _nodes(html)
    # H-1 and H-2 hold 50 tests each and H-3 none: three nodes, not a hundred.
    assert [n for n in nodes if n.startswith("tests-")] == [
        "tests-H-1",
        "tests-H-2",
        "tests-H-3",
    ]
    assert len(nodes) < 20
    # Runnable means a tool prepared it: H-2's packages have a gap, not a bundle.
    assert _node_text(html, "tests-H-1") == "50 written · 25 runnable"
    assert _node_text(html, "tests-H-2") == "50 written · 0 runnable"
    assert _node_text(html, "tests-H-3").startswith("0 written · 0 runnable")


def test_the_checks_column_appears_only_for_developers_with_results(
    tmp_path: Path,
) -> None:
    backbone = _tree(tmp_path, scenarios=4)  # H-1: SCN-001, 003; H-2: SCN-002, 004
    results = _results(
        {"SCN-001": "detected", "SCN-002": "not_detected", "SCN-003": "not_executed"},
        twin_only=["SCN-001"],
    )

    developer = backbone_map(backbone, audience="developer", results=results)
    nothing = backbone_map(backbone, audience="developer")
    summary = backbone_map(backbone, audience="end user", results=results)

    assert _columns(developer)[-1] == "Checks (preliminary)"
    assert [n for n in _nodes(developer) if n.startswith("checks-")] == [
        "checks-H-1",
        "checks-H-2",
        "checks-H-3",
    ]
    # H-1: SCN-001 detected (and only the twin run tells it apart), SCN-003 did
    # not run. H-2: SCN-002 ran and was not detected, SCN-004 has no result.
    assert _node_text(developer, "checks-H-1").startswith("1 detected · 1 not run")
    assert "1 twin-discriminating" in _node_text(developer, "checks-H-1")
    assert _node_text(developer, "checks-H-2").startswith("0 detected · 1 not run")
    assert "0 twin-discriminating" in _node_text(developer, "checks-H-2")
    assert PRELIMINARY in developer
    # Without results, and for the summary, the map is the same map.
    assert "checks-" not in nothing
    assert summary == backbone_map(backbone, audience="end user")
    assert _columns(summary) == _columns(nothing)
    assert PRELIMINARY not in summary


def test_a_run_without_a_twin_run_has_no_twin_figure(tmp_path: Path) -> None:
    backbone = _tree(tmp_path, scenarios=2)
    results = _results({"SCN-001": "detected"})

    html = backbone_map(backbone, audience="developer", results=results)

    assert _node_text(html, "checks-H-1").startswith("1 detected · 0 not run")
    assert "twin" not in _node_text(html, "checks-H-1")


def test_the_tools_column_has_a_node_per_tool_joined_from_the_tests_it_runs(
    tmp_path: Path,
) -> None:
    backbone = _tree(tmp_path, scenarios=5)  # H-1: SCN-001, 003, 005; H-2: 002, 004

    html = backbone_map(backbone, audience="end user")

    assert "tool-garak" in _nodes(html)
    assert _node_text(html, "tool-garak") == "Garak"
    links = _links(html)
    # SCN-001 and SCN-005 (H-1) have a Garak bundle; SCN-002 (H-2) has a gap.
    assert links["3 written · 2 runnable"] == ["Garak"]
    assert "2 written · 1 runnable" not in links


def test_node_links_go_to_the_cards_and_risk_nodes_link_nowhere(tmp_path: Path) -> None:
    backbone = _tree(tmp_path, scenarios=4)

    html = backbone_map(backbone, audience="end user")

    hrefs = set(re.findall(r'<a href="([^"]+)"', html))
    assert {"#harm-L-1", "#harm-L-2", "#hazard-H-1", "#hazard-H-3"} <= hrefs
    # Every harm and hazard link has a card to land on.
    cards = harm_cards(backbone, audience="end user", test_href=_href)
    for target in hrefs:
        assert f'id="{target[1:]}"' in cards
    # A risk node links nowhere, for either reader: a click on it pins its path.
    assert not any(target.startswith("#risk-") for target in hrefs)
    assert 'data-node="risk-atlas-hallucination"' in html
    developer = set(
        re.findall(r'<a href="([^"]+)"', backbone_map(backbone, audience="developer"))
    )
    assert developer == hrefs


def test_a_hazard_under_two_harms_gets_one_anchor_and_unique_ids() -> None:
    backbone = _backbone(
        harms=[
            _harm("L-1", hazards=["H-5"]),
            _harm("L-2", hazards=["H-5"]),
        ],
        hazards=[_hazard("H-5", scenarios=["SCN-001"], losses=["L-1", "L-2"])],
        scenarios=["SCN-001"],
    )

    html = harm_cards(backbone, audience="end user", test_href=_href)

    ids = re.findall(r'<details id="([^"]+)"', html)
    assert len(ids) == len(set(ids))
    # The map's link lands on the first card that holds the hazard.
    assert ids.count("hazard-H-5") == 1
    assert html.index('id="hazard-H-5"') < html.index('id="harm-L-2"')


def test_a_test_the_run_has_no_details_for_still_gets_a_line() -> None:
    backbone = _backbone(
        harms=[_harm("L-1", hazards=["H-1"])],
        hazards=[_hazard("H-1", scenarios=["SCN-404"], losses=["L-1"])],
    )

    cards = harm_cards(backbone, audience="end user", test_href=_href)
    html = backbone_map(backbone, audience="end user")

    assert 'href="tests/SCN-404.html"' in cards
    # No tool output: the node counts packaged tests, never runnable ones.
    assert _node_text(html, "tests-H-1") == "1 written · 0 packaged"


def test_text_from_the_run_renders_as_text_and_identifiers_in_code_style() -> None:
    backbone = _backbone(
        risks=[_risk("r1", HOSTILE, tags=[("nist-ai-rmf", HOSTILE)])],
        harms=[_harm("L-1", title=HOSTILE, risks=["r1"], hazards=["H-1"])],
        hazards=[
            _hazard(
                "H-1",
                scenarios=["SCN-001"],
                losses=["L-1"],
                description=f"The assistant runs `process_refund` on {HOSTILE}",
            )
        ],
        scenarios=["SCN-001"],
    )

    html = kit.join(
        [
            harm_cards(backbone, audience="end user", test_href=_href),
            backbone_map(backbone, audience="end user"),
        ]
    )

    assert "<img" not in html
    assert "</script>" not in html
    assert "&lt;img src=x onerror=alert(1)&gt;" in html
    assert "<code>process_refund</code>" in html


def test_a_card_with_no_hazard_says_it_has_no_tests() -> None:
    backbone = _backbone(harms=[_harm("L-1")], hazards=[])

    html = harm_cards(backbone, audience="end user", test_href=_href)

    assert "No hazard leads to this harm" in _card(html, "L-1")


def test_no_harms_give_a_plain_sentence() -> None:
    html = harm_cards(
        _backbone(harms=[], hazards=[]), audience="end user", test_href=_href
    )

    assert _harm_order(html) == []
    assert "No harms" in html


@pytest.mark.parametrize("view", [backbone_map, harm_cards])
def test_an_unknown_audience_is_refused(view) -> None:
    backbone = _backbone(harms=[], hazards=[])
    arguments = {} if view is backbone_map else {"test_href": _href}

    with pytest.raises(kit.KitError, match="audience"):
        view(backbone, audience="auditor", **arguments)


def test_tool_names_follow_the_summary_vocabulary() -> None:
    assert tool_name("garak") == "Garak"
    assert tool_name("midojo") == "MiDojo"
    assert tool_name("promptfoo") == "promptfoo"
