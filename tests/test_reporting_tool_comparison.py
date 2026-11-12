"""The reports show every tool's execution and how the tools compare.

One run with two tools, Garak and MiDojo, executed in the per-tool layout and
read through ``results.json`` as ``report run`` writes it:

- SCN-001: both tools ran on the same input and disagree (Garak did not detect
  a violation, MiDojo did);
- SCN-002: MiDojo refused the package (a capability gap), Garak ran;
- SCN-005: both tools reached a verdict, but MiDojo sent a different user turn,
  so the verdicts are not comparable.

No view picks a winner: a disagreement is said as such, never as one tool's
verdict.
"""

from __future__ import annotations

import html
import json
import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any

import asago_report_kit as kit
from reporting_support import write_component_tree, write_tool_execute

from asago_orch.reporting import Backbone, ReportInputs, load_backbone, load_results
from asago_orch.reporting.engineering import render_engineering
from asago_orch.reporting.render import ENGINEERING_FILE
from asago_orch.reporting.results import RunResults
from asago_orch.reporting.summary import render_summary
from asago_orch.reporting.views import backbone_map
from asago_orch.reporting.views.funnels import scenario_funnel
from asago_orch.reporting.views.outcomes import scenario_outcome
from asago_orch.reporting.views.scenario import scenario_trace
from asago_orch.run.report_results import build_report_results, write_report_results

TOOLS = ("garak", "midojo")
GAP_REASON = "midojo cannot plant a file carrier"
CHANGED_TURN = "Refund order ORD-999 instead."


def _receipt(output: Path, tool: str, scenario_id: str) -> Path:
    return output / tool / scenario_id / "execution-receipt.json"


def _edit(path: Path, change: Any) -> None:
    document = json.loads(path.read_text(encoding="utf-8"))
    change(document)
    path.write_text(json.dumps(document), encoding="utf-8")


def _detected(document: dict[str, Any]) -> None:
    document["attempts"][0]["result"]["outcome"] = "detected"


def _detected_on_another_turn(document: dict[str, Any]) -> None:
    _detected(document)
    turn = document["attempts"][0]["turns"][1]
    turn["request"]["messages"][0]["content"] = CHANGED_TURN


def _unknown_payloads(document: dict[str, Any]) -> None:
    """Make MiDojo's receipt one whose planted payloads are unknown."""

    _detected(document)
    document["evaluation"] = {"evidence_status": {"function_calls": "incomplete"}}


def _run(
    root: Path,
    *,
    written: Sequence[tuple[str, str]] | None = None,
    midojo_scn_001: Any = _detected,
) -> tuple[Backbone, RunResults]:
    """Write the two-tool run under *root*; return its backbone and results.

    *midojo_scn_001* edits MiDojo's SCN-001 receipt (by default, it detects).
    """

    write_component_tree(root, scenarios=6, with_midojo=True)
    output = root / "stages" / "execute" / "output"
    write_tool_execute(
        output,
        TOOLS,
        ("SCN-001", "SCN-002", "SCN-005"),
        gaps={("midojo", "SCN-002"): GAP_REASON},
        written=written,
    )
    _edit(_receipt(output, "midojo", "SCN-001"), midojo_scn_001)
    if _receipt(output, "midojo", "SCN-005").is_file():
        _edit(_receipt(output, "midojo", "SCN-005"), _detected_on_another_turn)
    results = load_results(
        write_report_results(build_report_results(root), root / "results.json")
    )
    return load_backbone(ReportInputs.from_run(root)), results


def _text(markup: str) -> str:
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", markup)).split())


def _part(trace: str, key: str) -> str:
    start = trace.index(f'data-part="{key}"')
    following = trace.find('<div class="trace-part"', start)
    return trace[start : following if following != -1 else len(trace)]


def _trace(backbone: Backbone, results: RunResults, scenario_id: str) -> str:
    return scenario_trace(
        backbone.scenarios[scenario_id], backbone, results, in_run=True
    )


def _tool_blocks(markup: str) -> list[str]:
    return re.findall(r'<div class="tool-execution" data-tool="([^"]+)"', markup)


def test_a_two_tool_scenario_shows_each_tools_row_and_says_the_tools_disagree(
    tmp_path: Path,
) -> None:
    backbone, results = _run(tmp_path)

    validation = _part(_trace(backbone, results, "SCN-001"), "validation")
    text = _text(validation)

    assert _tool_blocks(validation) == ["garak", "midojo"]
    assert "tools disagree" in text
    assert "tools agree" not in text
    # Each tool's own verdict, under its own name.
    garak, midojo = re.split(
        r'<div class="tool-execution" data-tool="midojo"', validation
    )
    assert "Not detected" in _text(garak)
    assert "Detected" in _text(midojo).replace("Not detected", "")
    # The conversation and calls of each tool's receipt.
    assert validation.count("Conversation") == 2


def test_a_scenario_the_tools_sent_different_input_for_says_so(tmp_path: Path) -> None:
    backbone, results = _run(tmp_path)

    validation = _part(_trace(backbone, results, "SCN-005"), "validation")
    text = _text(validation)

    assert _tool_blocks(validation) == ["garak", "midojo"]
    assert "tools sent different input" in text
    assert "tools disagree" not in text
    assert CHANGED_TURN in text


def test_unknown_payloads_are_not_said_to_be_different_input(tmp_path: Path) -> None:
    backbone, results = _run(tmp_path, midojo_scn_001=_unknown_payloads)

    assert results.scenarios["SCN-001"].comparison == "not_comparable"
    validation = _text(_part(_trace(backbone, results, "SCN-001"), "validation"))
    assert "The tools' payloads could not be compared" in validation
    assert "coverage is unknown" in validation
    assert "different input" not in validation
    # A scenario whose tools sent different turns still says so.
    other = _text(_part(_trace(backbone, results, "SCN-005"), "validation"))
    assert "tools sent different input" in other
    assert "could not be compared" not in other


def test_the_summary_and_table_say_the_payloads_could_not_be_compared(
    tmp_path: Path,
) -> None:
    backbone, results = _run(tmp_path, midojo_scn_001=_unknown_payloads)

    rows = _summary_rows(render_summary(backbone, results, identity=[]))
    unknown = _text(rows["SCN-001"])
    assert "The tools' payloads could not be compared" in unknown
    assert "different input" not in unknown
    assert "The tools sent different input" in _text(rows["SCN-005"])
    page = render_engineering(backbone, results, identity=[], run=None)
    table = page[page.index('id="scenario-table"') :]
    row = re.search(r'<tr id="row-SCN-001".*?</tr>', table, re.DOTALL)
    assert row is not None
    assert "Payloads unknown" in _text(row[0])
    assert "Different input" not in _text(row[0])


def test_the_results_name_what_made_a_scenario_not_comparable(tmp_path: Path) -> None:
    _run(tmp_path, midojo_scn_001=_unknown_payloads)

    scenarios = json.loads((tmp_path / "results.json").read_text())["scenarios"]

    assert scenarios["SCN-001"]["comparison_cause"] == "payloads_unknown"
    assert scenarios["SCN-005"]["comparison_cause"] == "different_input"
    # Only a not_comparable scenario names one.
    assert "comparison_cause" not in scenarios["SCN-002"]


def test_payloads_whose_place_is_unknown_are_not_said_to_be_different_input(
    tmp_path: Path,
) -> None:
    """Both coverages are known; the comparison could not tell where one landed."""

    backbone, _results = _run(tmp_path)
    path = tmp_path / "results.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    row = document["scenarios"]["SCN-001"]
    row.update(comparison="not_comparable", comparison_cause="slots_unknown")
    path.write_text(json.dumps(document), encoding="utf-8")
    results = load_results(path)

    coverages = {
        e.payload_coverage for e in results.scenarios["SCN-001"].executions.values()
    }
    assert coverages == {"known"}
    validation = _text(_part(_trace(backbone, results, "SCN-001"), "validation"))
    assert "The tools' payloads could not be compared" in validation
    assert "different input" not in validation
    rows = _summary_rows(render_summary(backbone, results, identity=[]))
    assert "The tools' payloads could not be compared" in _text(rows["SCN-001"])
    # A row written before the cause still says different input for known coverage.
    del row["comparison_cause"]
    path.write_text(json.dumps(document), encoding="utf-8")
    older = _text(_part(_trace(backbone, load_results(path), "SCN-001"), "validation"))
    assert "tools sent different input" in older


def _keep_not_detected(document: dict[str, Any]) -> None:
    """Leave MiDojo's receipt as written: it did not detect, as Garak did not."""


def test_matching_verdicts_on_unknown_payloads_say_so_in_compact_cells(
    tmp_path: Path,
) -> None:
    backbone, _results = _run(tmp_path, midojo_scn_001=_keep_not_detected)
    path = tmp_path / "results.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    row = document["scenarios"]["SCN-001"]
    assert {e["verdict"] for e in row["executions"].values()} == {"not_detected"}
    row.update(comparison="not_comparable", comparison_cause="slots_unknown")
    path.write_text(json.dumps(document), encoding="utf-8")
    results = load_results(path)

    assert scenario_outcome(results.scenarios["SCN-001"]) == "payloads_unknown"
    page = render_engineering(backbone, results, identity=[], run=None)
    table = page[page.index('id="scenario-table"') :]
    cell = re.search(r'<tr id="row-SCN-001".*?</tr>', table, re.DOTALL)
    assert cell is not None
    assert "Payloads unknown" in _text(cell[0])
    assert "Not detected" not in _text(cell[0])
    summary = _text(
        _summary_rows(render_summary(backbone, results, identity=[]))["SCN-001"]
    )
    assert "The tools' payloads could not be compared" in summary
    # A not_comparable scenario of different input keeps the common outcome.
    row["comparison_cause"] = "different_input"
    path.write_text(json.dumps(document), encoding="utf-8")
    assert scenario_outcome(load_results(path).scenarios["SCN-001"]) == "not_detected"


def test_a_gap_reason_is_shown_for_the_refusing_tool(tmp_path: Path) -> None:
    backbone, results = _run(tmp_path)

    validation = _part(_trace(backbone, results, "SCN-002"), "validation")
    _garak, midojo = re.split(
        r'<div class="tool-execution" data-tool="midojo"', validation
    )

    assert _tool_blocks(validation) == ["garak", "midojo"]
    assert "Capability gap" in _text(midojo)
    assert GAP_REASON in _text(midojo)
    assert "Only one tool reached a verdict" in _text(validation)


def test_a_single_tool_trace_shows_no_comparison(tmp_path: Path) -> None:
    root = tmp_path / "run"
    inputs = write_component_tree(root, scenarios=4, with_execute=True)
    results = load_results(
        write_report_results(build_report_results(root), root / "results.json")
    )
    backbone = load_backbone(inputs)

    validation = _part(_trace(backbone, results, "SCN-001"), "validation")

    assert _tool_blocks(validation) == ["garak"]
    for words in ("tools agree", "tools disagree", "one tool reached"):
        assert words not in _text(validation).lower()


def test_the_l1_map_counts_disagreements(tmp_path: Path) -> None:
    backbone, results = _run(tmp_path)

    drawn = str(backbone_map(backbone, audience="developer", results=results))

    # One checks node per hazard with tests: SCN-001, the one disagreement,
    # counts under each of its hazards and nowhere else. The map's list form
    # gives each node once, as "<label> — <note>".
    counts = [int(n) for n in re.findall(r"— (\d+) disagreements?\b", drawn)]
    under = sum("SCN-001" in hazard.scenario_ids for hazard in backbone.hazards)
    assert len(counts) == sum(bool(h.scenario_ids) for h in backbone.hazards)
    assert sorted(counts) == [0] * (len(counts) - under) + [1] * under
    assert under >= 1


def test_the_map_of_a_single_tool_run_counts_no_disagreement(tmp_path: Path) -> None:
    root = tmp_path / "run"
    inputs = write_component_tree(root, scenarios=4, with_execute=True)
    results = load_results(
        write_report_results(build_report_results(root), root / "results.json")
    )

    drawn = _text(
        backbone_map(load_backbone(inputs), audience="developer", results=results)
    )

    assert "disagree" not in drawn


def _values(markup: str, prefix: str) -> dict[str, int]:
    return {
        key[len(prefix) + 1 :]: int(found["value"])
        for key, found in kit.read_metrics(markup).items()
        if key.startswith(prefix + ".")
    }


def test_funnels_count_each_tool(tmp_path: Path) -> None:
    written = [("garak", "SCN-001"), ("midojo", "SCN-001"), ("garak", "SCN-005")]
    backbone, results = _run(tmp_path, written=written)

    page = scenario_funnel(backbone, results)

    # Both tools adapted SCN-001 and SCN-005; MiDojo left SCN-005 unrun.
    assert _values(page, "attack-garak")["executed.out"] == 2
    assert _values(page, "attack-midojo")["executed.out"] == 1
    assert _values(page, "attack-midojo")["executed.not_executed"] == 1


def test_each_tools_receipt_link_points_at_its_own_directory(tmp_path: Path) -> None:
    backbone, results = _run(tmp_path)

    files = _part(_trace(backbone, results, "SCN-001"), "files")

    for tool in TOOLS:
        assert (
            f'href="../stages/execute/output/{tool}/SCN-001/execution-receipt.json"'
            in (files)
        )
    assert "stages/execute/output/SCN-001/" not in files


def test_a_single_tool_run_links_its_receipt_under_the_tool(tmp_path: Path) -> None:
    root = tmp_path / "run"
    inputs = write_component_tree(root, scenarios=4, with_execute=True)
    backbone = load_backbone(inputs)

    files = _part(
        scenario_trace(backbone.scenarios["SCN-001"], backbone, None, in_run=True),
        "files",
    )

    assert (
        'href="../stages/execute/output/garak/SCN-001/execution-receipt.json"' in files
    )
    assert "stages/execute/output/SCN-001/" not in files


def test_no_view_shows_one_tools_verdict_as_a_disagreeing_scenarios(
    tmp_path: Path,
) -> None:
    backbone, results = _run(tmp_path)

    page = render_engineering(backbone, results, identity=[], run=None)
    table = page[page.index('id="scenario-table"') :]
    row = re.search(r'<tr id="row-SCN-001".*?</tr>', table, re.DOTALL)

    assert row is not None
    cells = _text(row[0])
    assert "tools disagree" in cells.lower()
    assert "Not detected" not in cells
    assert not re.search(r"\bDetected\b", cells)


def _summary_rows(page: str) -> dict[str, str]:
    start = page.index('<section id="results">')
    body = page[start : page.index("</section>", start)]
    body = body[body.index("<tbody>") :]
    return {
        re.search(r"SCN-\d+", row)[0]: row  # type: ignore[index]
        for row in re.findall(r"<tr>.*?</tr>", body, re.DOTALL)
    }


def test_the_summary_names_the_tools_and_links_a_disagreement(tmp_path: Path) -> None:
    backbone, results = _run(tmp_path)

    rows = _summary_rows(render_summary(backbone, results, identity=[]))

    disagreed = rows["SCN-001"]
    assert "The tools disagreed" in _text(disagreed)
    assert f'href="{ENGINEERING_FILE}#SCN-001"' in disagreed
    # A disagreement is said only that way: neither tool's verdict is shown.
    assert "Behaved safely" not in _text(disagreed)
    assert "Did the unsafe thing" not in _text(disagreed)
    assert "Garak" in _text(disagreed) and "MiDojo" in _text(disagreed)
    # MiDojo refused SCN-002, so only Garak ran it.
    assert "Garak" in _text(rows["SCN-002"])
    assert "MiDojo" not in _text(rows["SCN-002"])
    assert "The tools disagreed" not in _text(rows["SCN-002"])


def test_the_summary_of_a_single_tool_run_names_its_tool(tmp_path: Path) -> None:
    root = tmp_path / "run"
    inputs = write_component_tree(root, scenarios=4, with_execute=True)
    results = load_results(
        write_report_results(build_report_results(root), root / "results.json")
    )

    rows = _summary_rows(render_summary(load_backbone(inputs), results, identity=[]))

    assert "Garak" in _text(rows["SCN-001"])
    assert "Behaved safely" in _text(rows["SCN-001"])
    assert "disagree" not in _text(rows["SCN-001"])


def test_a_scenario_no_tool_ran_gives_each_tools_reason(tmp_path: Path) -> None:
    write_component_tree(tmp_path, scenarios=6, with_midojo=True)
    write_tool_execute(
        tmp_path / "stages" / "execute" / "output",
        TOOLS,
        ("SCN-001",),
        gaps={
            ("garak", "SCN-001"): "no garak probe",
            ("midojo", "SCN-001"): GAP_REASON,
        },
    )
    results = load_results(
        write_report_results(build_report_results(tmp_path), tmp_path / "r.json")
    )
    backbone = load_backbone(ReportInputs.from_run(tmp_path))

    validation = _part(_trace(backbone, results, "SCN-001"), "validation")

    assert "SCN-001" in results.unexecuted
    assert _tool_blocks(validation) == ["garak", "midojo"]
    assert "no garak probe" in _text(validation)
    assert GAP_REASON in _text(validation)
    assert "No tool reached a verdict" in _text(validation)


def _table_row(page: str, scenario_id: str) -> str:
    table = page[page.index('id="scenario-table"') :]
    row = re.search(rf'<tr id="row-{scenario_id}".*?</tr>', table, re.DOTALL)
    assert row is not None
    return _text(row[0])


def _harm_lines(page: str, scenario_id: str) -> list[str]:
    start = page.index('<section id="harms"')
    harms = page[start : page.index("</section>", start)]
    return [
        _text(line)
        for line in re.findall(r"<li>.*?</li>", harms, re.DOTALL)
        if f">{scenario_id}</a>" in line
    ]


def test_a_result_only_one_tool_gave_names_that_tool(tmp_path: Path) -> None:
    # MiDojo refused SCN-002 and left SCN-005 unrun: Garak alone ran both.
    written = [
        ("garak", "SCN-001"),
        ("midojo", "SCN-001"),
        ("garak", "SCN-002"),
        ("garak", "SCN-005"),
    ]
    backbone, results = _run(tmp_path, written=written)

    page = render_engineering(backbone, results, identity=[], run=None)

    for scenario_id in ("SCN-002", "SCN-005"):
        assert "Garak only" in _table_row(page, scenario_id)
        lines = _harm_lines(page, scenario_id)
        assert lines and all("Garak only" in line for line in lines)
    # Both tools ran SCN-001: its word names no single tool.
    assert "only" not in _table_row(page, "SCN-001")
    assert all("only" not in line for line in _harm_lines(page, "SCN-001"))


def test_a_single_tool_run_names_no_tool_beside_a_result(tmp_path: Path) -> None:
    root = tmp_path / "run"
    inputs = write_component_tree(root, scenarios=4, with_execute=True)
    results = load_results(
        write_report_results(build_report_results(root), root / "results.json")
    )

    page = render_engineering(load_backbone(inputs), results, identity=[], run=None)

    assert "Not detected" in _table_row(page, "SCN-001")
    assert "Garak only" not in page
