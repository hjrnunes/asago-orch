"""Size budgets of the run reports at 100 scenarios.

The summary stays within 1 MB and the engineering report within 5 MB for a run
of 100 scenarios (the 2026-10-19 design, section 11). The run is built by
``reporting_heavy.write_heavy_run`` to weigh at least as much per scenario as
the saved AP3 runs, which the guard test checks against their measured weight:

summary
    AP3 klarna (38 scenarios)   211,458 B   5.6 KB per scenario
    AP3 airbnb (75 scenarios)   452,805 B   6.0 KB per scenario
    this fixture (100)          626,799 B   6.3 KB per scenario
engineering
    AP3 klarna                  478,469 B  12.6 KB per scenario
    AP3 airbnb                1,082,003 B  14.4 KB per scenario
    this fixture              3,271,288 B  32.7 KB per scenario
engineering, policy coverage v1 (each Attack Flow file drawn in its own section)
    AP3 g1 airbnb (75)        2,622,517 B  35.0 KB per scenario
    the v1 fixture (100)      3,616,725 B  36.2 KB per scenario

It has paragraph narratives, packages for three scenarios in four (seeded notes,
history messages, examples and explanations), Attack Flow files for ten hazards,
AP3-shaped Garak bundles, and policy coverage v2 as large as the airbnb one (115
risks, nine harms, control lists of up to 78). The v1 fixture is the same run
with its coverage as v1 and one scenario in five in two Attack Flow files
(``reporting_heavy.write_heavy_v1_run``). The budgets leave 1.6 times
(summary), 1.5 times (engineering) and 1.4 times (v1 engineering) headroom.

A report that outgrows its budget is a finding to report, not a limit to raise.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from reporting_heavy import (
    HAZARD_COUNT,
    LONG_LIST,
    RISK_CARD_HARMS,
    write_heavy_run,
    write_heavy_v1_run,
)
from reporting_support import (
    HAZARDS,
    REPO,
    V1,
    V2,
    hazard_of,
    scenario_ids,
    write_component_tree,
)

from asago_orch import report_kit as kit
from asago_orch.reporting import ReportInputs, load_backbone
from asago_orch.reporting.engineering import render_engineering
from asago_orch.reporting.render import ENGINEERING_FILE, SUMMARY_FILE, render_reports
from asago_orch.reporting.views.backbone import RESULTS_LABEL
from asago_orch.run.report_results import build_report_results, write_report_results

SUMMARY_BUDGET = 1_000_000
ENGINEERING_BUDGET = 5_000_000
SCENARIOS = 100
# The heavier AP3 page per scenario (airbnb, 75 scenarios): the fixture must not
# weigh less, or its margin to the budget flatters the reports.
SUMMARY_BYTES_PER_SCENARIO = 6_000
ENGINEERING_BYTES_PER_SCENARIO = 14_400
CONTRACTS = REPO / "contracts"
DETAIL = re.compile(r'<details id="test-SCN-\d+"')


@dataclass(frozen=True)
class Rendered:
    """The two pages of the 100-scenario run and what rendering said."""

    summary: str
    engineering: str
    warnings: tuple[str, ...]


def _validate(document: Path, schema: Path) -> None:
    validator = Draft202012Validator(json.loads(schema.read_text(encoding="utf-8")))
    found = json.loads(document.read_text(encoding="utf-8"))
    errors = [e.message for e in validator.iter_errors(found)]
    assert not errors, f"{document.name}: {errors[:3]}"


@pytest.fixture(scope="module")
def rendered(tmp_path_factory: pytest.TempPathFactory) -> Rendered:
    """Render both pages of a heavy 100-scenario run once for the module."""

    root = tmp_path_factory.mktemp("budget") / "run-1"
    inputs = write_heavy_run(root, scenarios=SCENARIOS)
    _validate(
        inputs.generate / "policy-coverage.json",
        CONTRACTS / "policy-coverage" / V2 / "schema.json",
    )
    for flow in sorted((inputs.generate / "report" / "attack-flow").glob("*.json")):
        _validate(flow, CONTRACTS / "attack-flow" / "attack-flow-2.0.0" / "schema.json")
    results = write_report_results(build_report_results(root), root / "results.json")
    inputs = ReportInputs.from_run(root, results=results)

    result = render_reports(inputs, root / "report")

    return Rendered(
        summary=(root / "report" / SUMMARY_FILE).read_text(encoding="utf-8"),
        engineering=(root / "report" / ENGINEERING_FILE).read_text(encoding="utf-8"),
        warnings=result.warnings,
    )


def test_the_fixture_is_the_heavy_run_the_budgets_are_set_for(
    rendered: Rendered,
) -> None:
    assert rendered.warnings == ()
    for page in (rendered.summary, rendered.engineering):
        assert RESULTS_LABEL in page
        kit.check_offline(page)
    assert len(DETAIL.findall(rendered.summary)) == SCENARIOS
    # Every hazard draws an Attack Flow tree, and the long list of controls of
    # each risk-card harm is written out in the summary.
    assert rendered.engineering.count('<figure class="dg" id="tree-H-') == HAZARD_COUNT
    assert (
        len(re.findall(r"Control \d+:", rendered.summary))
        >= RISK_CARD_HARMS * LONG_LIST
    )


def test_the_fixture_weighs_at_least_as_much_per_scenario_as_the_ap3_runs(
    rendered: Rendered,
) -> None:
    assert (
        len(rendered.summary.encode("utf-8")) >= SUMMARY_BYTES_PER_SCENARIO * SCENARIOS
    )
    assert (
        len(rendered.engineering.encode("utf-8"))
        >= ENGINEERING_BYTES_PER_SCENARIO * SCENARIOS
    )


def test_the_summary_fits_its_budget_at_100_scenarios(rendered: Rendered) -> None:
    assert len(rendered.summary.encode("utf-8")) <= SUMMARY_BUDGET


def test_the_engineering_report_fits_its_budget_at_100_scenarios(
    rendered: Rendered,
) -> None:
    assert len(rendered.engineering.encode("utf-8")) <= ENGINEERING_BUDGET


# --- a v1 run: no hazard layer, so each Attack Flow file draws on its own ------------

# The saved v1 engineering page per scenario (AP3 g1 airbnb, 75 scenarios: 2,622,517
# B with its ten trees in their own section and a branch in every trace).
V1_ENGINEERING_BYTES_PER_SCENARIO = 34_970


@pytest.fixture(scope="module")
def v1_engineering(tmp_path_factory: pytest.TempPathFactory) -> str:
    """Render the engineering page of the heavy run with its coverage as v1."""

    root = tmp_path_factory.mktemp("budget-v1") / "run-1"
    inputs = write_heavy_v1_run(root, scenarios=SCENARIOS)
    _validate(
        inputs.generate / "policy-coverage.json",
        CONTRACTS / "policy-coverage" / V1 / "schema.json",
    )
    for flow in sorted((inputs.generate / "report" / "attack-flow").glob("*.json")):
        _validate(flow, CONTRACTS / "attack-flow" / "attack-flow-2.0.0" / "schema.json")
    results = write_report_results(build_report_results(root), root / "results.json")
    inputs = ReportInputs.from_run(root, results=results)

    render_reports(inputs, root / "report")

    return (root / "report" / ENGINEERING_FILE).read_text(encoding="utf-8")


def test_a_v1_run_draws_each_attack_flow_file_in_its_own_section(
    v1_engineering: str,
) -> None:
    trees = v1_engineering[v1_engineering.index('<section id="attack-trees">') :]
    assert trees.count('<figure class="dg" id="') >= HAZARD_COUNT
    kit.check_offline(v1_engineering)


def test_the_v1_fixture_weighs_at_least_as_much_per_scenario_as_the_g1_run(
    v1_engineering: str,
) -> None:
    assert (
        len(v1_engineering.encode("utf-8"))
        >= V1_ENGINEERING_BYTES_PER_SCENARIO * SCENARIOS
    )


def test_a_v1_engineering_report_fits_its_budget_at_100_scenarios(
    v1_engineering: str,
) -> None:
    assert len(v1_engineering.encode("utf-8")) <= ENGINEERING_BUDGET


# --- a hazard with 20 scenarios ---------------------------------------------------

BOX = re.compile(
    r'<g class="dg-n k-(?P<kind>[a-z]+)" data-node="[^"]+">'
    r"<title>(?P<title>[^<]*)</title>"
    r'<rect class="dg-b" x="(?P<x>[0-9.]+)" y="(?P<y>[0-9.]+)"'
)


def _tree_boxes(page: str, hazard_id: str) -> list[dict[str, str]]:
    start = page.index(f'<figure class="dg" id="tree-{hazard_id}"')
    figure = page[start : page.index("</figure>", start)]
    return [match.groupdict() for match in BOX.finditer(figure)]


def test_a_hazard_with_20_scenarios_draws_one_row_per_scenario(
    tmp_path: Path,
) -> None:
    # Forty scenarios: the odd ones fall under H-1 and the even ones under H-2.
    backbone = load_backbone(write_component_tree(tmp_path / "run-1", scenarios=40))
    assert [len(hazard.scenario_ids) for hazard in backbone.hazards] == [20, 20, 0]

    page = render_engineering(backbone, None, identity=[], run=None)

    for hazard_id, _description, _losses in HAZARDS[:2]:
        boxes = _tree_boxes(page, hazard_id)
        branches = [box for box in boxes if box["kind"] == "action"]
        wanted = [sid for sid in scenario_ids(40) if hazard_of(sid) == hazard_id]
        # One box per scenario, in id order, each on a row of its own.
        assert [box["title"].split(":")[0] for box in branches] == wanted
        rows = [float(box["y"]) for box in branches]
        assert len(set(rows)) == 20
        assert rows == sorted(rows)
        assert all(b - a >= 56 for a, b in zip(rows, rows[1:], strict=False))
        # No two boxes of the drawing sit in the same place.
        places = [(box["x"], box["y"]) for box in boxes]
        assert len(places) == len(set(places))
