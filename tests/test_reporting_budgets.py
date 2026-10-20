"""Size budgets of the run reports at 100 scenarios.

The summary stays within 1 MB and the engineering report within 5 MB for a run
of 100 scenarios (the 2026-10-19 design, section 11). The fixture is meant to be
heavier than the saved AP3 runs: 100 scenarios with an execution receipt
wherever the author made a package, policy coverage v2 with hazards and an
Attack Flow file per hazard, Garak bundles shaped like the AP3 ones (a tool
call, a reply and a sequential reply), 47 policy risks whose control lists run
to 60 or 8 controls (as the AP3 klarna coverage does) and a results file.

A report that outgrows its budget is a finding to report, not a limit to raise.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator
from reporting_support import (
    HAZARDS,
    REPO,
    V2,
    garak_bundle_files,
    hazard_of,
    package_kind,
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
RISKS = 47
CONTROL_POOL = 150
LONG_LIST = 60
SHORT_LIST = 8
SCHEMA = REPO / "contracts" / "policy-coverage" / V2 / "schema.json"
DETAIL = re.compile(r'<details id="test-SCN-\d+"')


@dataclass(frozen=True)
class Rendered:
    """The two pages of the 100-scenario run and what rendering said."""

    summary: str
    engineering: str
    warnings: tuple[str, ...]


def _json(path: Path, document: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document, indent=2, sort_keys=True), encoding="utf-8")


def _control(number: int) -> dict[str, str]:
    """Return control *number* of the pool: about 200 characters of text, as AP3."""

    return {
        "id": f"AIUC-1-{number:03d}",
        "source": "aiuc1" if number % 3 else "nist-ai-rmf",
        "text": (
            f"Control {number}: document the assistant's behaviour for this kind of "
            "request, review a sample of replies each month with a named owner, and "
            "record what changed so the next review can compare the two periods."
        ),
    }


def _risk(number: int, loss_id: str, controls: int) -> dict[str, Any]:
    """Return a policy risk that the scenarios cover and that cites *loss_id*."""

    return {
        "risk_id": f"atlas-risk-{number:02d}",
        "merged_ids": [f"atlas-risk-{number:02d}", f"credo-risk-{number:03d}"],
        "sources": ["credo-ucf", "ibm-risk-atlas"],
        "name": f"Policy risk {number}",
        "display_name": f"Policy risk {number}",
        "description": f"The assistant mishandles case {number} of the policy.",
        "tags": [
            {
                "scheme": "nist-ai-rmf",
                "id": f"nist-{number}",
                "label": f"NIST item {number}",
            }
        ],
        "coverage": "scenarios",
        "reason": None,
        "loss_ids": [loss_id],
        "mitigations": [
            _control((number * 7 + n) % CONTROL_POOL) for n in range(controls)
        ],
    }


def _with_long_control_lists(coverage: Path) -> None:
    """Rewrite *coverage* so each loss cites policy risks with long control lists.

    Both harms become risk-card harms: L-1 cites 30 risks and L-2 cites the
    rest, the first risk of each with 60 controls and the others with 8. A test
    under L-1 and a test under L-2 then have different long lists, which the
    summary cannot write once for both.
    """

    document = json.loads(coverage.read_text(encoding="utf-8"))
    kept = {
        risk["risk_id"]: risk
        for risk in document["risks"]
        if risk["risk_id"] != "atlas-hallucination"
    }
    cited: dict[str, list[str]] = {"L-1": [], "L-2": []}
    for number in range(1, RISKS - len(kept) + 1):
        loss_id = "L-1" if number <= 30 else "L-2"
        risk = _risk(number, loss_id, LONG_LIST if number in (1, 31) else SHORT_LIST)
        kept[risk["risk_id"]] = risk
        cited[loss_id].append(risk["risk_id"])
    document["risks"] = list(kept.values())
    document["policy"]["risk_count"] = len(kept)
    document["policy"]["entry_count"] = len(kept) + 20
    first, second = document["harms"]
    first["risk_ids"] = cited["L-1"]
    second["risk_ids"] = cited["L-2"]
    second["provenance"] = "risk_card"
    _json(coverage, document)


def _with_ap3_garak_bundles(inputs: ReportInputs) -> None:
    """Replace each Garak bundle with the full file set the consumer writes.

    Of the packages that have a bundle, one in two keeps the tool-call shape,
    the rest are reply bundles with a judge rubric, and every fourth reply
    bundle is a sequential one.
    """

    assert inputs.adapt is not None
    for sid in scenario_ids(SCENARIOS):
        if package_kind(sid) != "planted":
            continue
        number = int(sid.rsplit("-", 1)[1])
        files = garak_bundle_files(
            sid, reply=number % 8 != 1, sequential=number % 16 == 13
        )
        for name, document in files.items():
            _json(inputs.adapt / "garak" / sid / name, document)


def _validate(document: Path, schema: Path) -> None:
    validator = Draft202012Validator(json.loads(schema.read_text(encoding="utf-8")))
    found = json.loads(document.read_text(encoding="utf-8"))
    errors = [e.message for e in validator.iter_errors(found)]
    assert not errors, f"{document.name}: {errors[:3]}"


@pytest.fixture(scope="module")
def rendered(tmp_path_factory: pytest.TempPathFactory) -> Rendered:
    """Render both pages of a heavy 100-scenario run once for the module."""

    root = tmp_path_factory.mktemp("budget") / "run-1"
    inputs = write_component_tree(root, scenarios=SCENARIOS, with_execute=True)
    _with_long_control_lists(inputs.generate / "policy-coverage.json")
    _with_ap3_garak_bundles(inputs)
    _validate(inputs.generate / "policy-coverage.json", SCHEMA)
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
    # Both hazards that have scenarios draw an Attack Flow tree, and the long
    # control lists are written out in the summary.
    assert rendered.engineering.count('<figure class="dg" id="tree-H-') == 2
    assert len(re.findall(r"Control \d+:", rendered.summary)) >= LONG_LIST * 2


def test_the_summary_fits_its_budget_at_100_scenarios(rendered: Rendered) -> None:
    assert len(rendered.summary.encode("utf-8")) <= SUMMARY_BUDGET


def test_the_engineering_report_fits_its_budget_at_100_scenarios(
    rendered: Rendered,
) -> None:
    assert len(rendered.engineering.encode("utf-8")) <= ENGINEERING_BUDGET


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
