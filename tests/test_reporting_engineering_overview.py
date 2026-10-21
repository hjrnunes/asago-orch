"""The engineering overview: stage strip, funnels, scenario table, and the page.

Most tests read a whole component tree (``reporting_support.write_component_tree``,
four scenarios): SCN-001 is an attack test with a package and a Garak bundle,
SCN-002 an everyday check with a package and a Garak capability gap, SCN-003 an
attack test whose authoring failed, and SCN-004 an everyday check with no
authoring record. Corner cases that the tree cannot hold are built from values.
"""

from __future__ import annotations

import dataclasses
import html
import json
import re
import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml
from reporting_support import (
    V1,
    V2,
    make_backbone,
    make_harm,
    make_hazard,
    make_risk,
    write_component_tree,
)

from asago_orch import report_kit as kit
from asago_orch.report_kit import FootingError
from asago_orch.reporting import (
    Backbone,
    ReportInputs,
    RunResults,
    load_backbone,
    render_reports,
)
from asago_orch.reporting.engineering import render_engineering
from asago_orch.reporting.model import (
    POLICY_COVERAGE_V2,
    AuthoringItem,
    Bundle,
    CapabilityGap,
    Harm,
    Hazard,
    Package,
    Risk,
    Scenario,
)
from asago_orch.reporting.results import ScenarioResult, TwinPair
from asago_orch.reporting.styles import PAGE_CSS
from asago_orch.reporting.views.funnels import (
    risk_funnel,
    risk_steps,
    scenario_funnel,
    scenario_funnels,
)
from asago_orch.reporting.views.scenario_table import scenario_table
from asago_orch.reporting.views.stages import stage_strip

HOSTILE = "</script><img src=x onerror=alert(1)>"


def _metrics(markup: str) -> dict[str, tuple[str, str | None]]:
    return {
        key: (str(found["value"]), found["of"])
        for key, found in kit.read_metrics(markup).items()
    }


def _values(markup: str, prefix: str) -> dict[str, int]:
    """Return each metric under *prefix* as ``{rest of the key: value}``."""

    return {
        key[len(prefix) + 1 :]: int(value)
        for key, (value, _) in _metrics(markup).items()
        if key.startswith(prefix + ".")
    }


def _tree(tmp_path: Path, **options: Any) -> Backbone:
    options.setdefault("scenarios", 4)
    return load_backbone(write_component_tree(tmp_path, **options))


def _result(
    outcome: str | None = "not_detected", tool: str | None = None
) -> ScenarioResult:
    return ScenarioResult(
        execution_status="completed",
        detector_outcome=outcome,
        violation_class=None,
        judge_verdict=None,
        attempt_count=1,
        watched_operations=None,
        attempted_operations=None,
        tool=tool,
    )


def _results(
    outcomes: Mapping[str, str | None], twin: Mapping[str, str] | None = None
) -> RunResults:
    """Return results; *twin* maps a scenario id to its pairing cell (or is None)."""

    return RunResults(
        run_id="run-1",
        tools=("garak",),
        scenarios={sid: _result(outcome) for sid, outcome in outcomes.items()},
        twin_run=None if twin is None else "run-1-twin",
        twin=None
        if twin is None
        else {sid: TwinPair(cell, (), None, None) for sid, cell in twin.items()},
        recovery=None,
    )


def _risk(risk_id: str, coverage: str, loss_ids: Sequence[str] = ()) -> Risk:
    return Risk(
        risk_id=risk_id,
        display_name=risk_id,
        coverage=coverage,
        reason=None,
        loss_ids=tuple(loss_ids),
        tags=(),
        mitigations=(),
        merged_ids=(risk_id,),
    )


def _scenario(
    scenario_id: str, kind: str = "adversarial", deduplication: str | None = "canonical"
) -> Scenario:
    return Scenario(
        scenario_id=scenario_id,
        kind=kind,
        title=f"Title of {scenario_id}",
        narrative="",
        gherkin_text="",
        deduplication=deduplication,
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


def _bare(**changes: Any) -> Backbone:
    """Return a backbone of nothing, with *changes* applied."""

    empty = Backbone(
        coverage_version=POLICY_COVERAGE_V2,
        entry_count=0,
        risk_count=0,
        risks=(),
        harms=(),
        hazards=(),
        scenarios={},
        packages={},
        bundles={},
        gaps={},
        authoring={},
        executions={},
        attack_flows={},
    )
    return dataclasses.replace(empty, **changes)


def _set_deduplication(inputs: ReportInputs, scenario_id: str, status: str) -> None:
    path = inputs.generate / "scenarios" / f"{scenario_id}.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["deduplication"]["status"] = status
    path.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")


# --- the policy-risk funnel ---------------------------------------------------------


@pytest.mark.parametrize("version", [V1, V2])
def test_the_risk_funnel_foots_and_names_each_drop(
    tmp_path: Path, version: str
) -> None:
    backbone = _tree(tmp_path, coverage_version=version)

    funnel = risk_funnel(backbone)

    # The tree's policy has 4 entries, merged into 3 risks: one outside the
    # boundary, one with a scenario and one the producer calls not reached.
    assert _values(funnel, "risks") == {
        "entries.in": 4,
        "entries.out": 4,
        "distinct.in": 4,
        "distinct.out": 3,
        "distinct.merged": 1,
        "in_boundary.in": 3,
        "in_boundary.out": 2,
        "in_boundary.outside_boundary": 1,
        "applicable.in": 2,
        "applicable.out": 2,
        "applicable.not_applicable": 0,
        "reached.in": 2,
        "reached.out": 1,
        "reached.not_reached": 1,
    }
    assert "Merged same-name entries" in funnel
    kit.check_funnel(risk_steps(backbone))


def test_every_remaining_coverage_code_is_a_drop_at_the_reached_step() -> None:
    backbone = _bare(
        entry_count=7,
        risk_count=6,
        risks=(
            _risk("a", "scenarios", ["L-1"]),
            _risk("b", "not_reached", ["L-2"]),
            _risk("c", "not_applicable"),
            _risk("d", "outside_boundary"),
            _risk("e", "outside_boundary"),
            _risk("f", "somethingnew"),
        ),
    )

    values = _values(risk_funnel(backbone), "risks")

    assert values["in_boundary.out"] == 4
    assert values["in_boundary.outside_boundary"] == 2
    assert values["applicable.out"] == 3
    assert values["applicable.not_applicable"] == 1
    assert values["reached.out"] == 1
    assert values["reached.not_reached"] == 1
    assert values["reached.somethingnew"] == 1
    assert "somethingnew" in risk_funnel(backbone)


def test_the_funnel_reads_the_producers_coverage_instead_of_deriving_it() -> None:
    # The harm L-2 has a scenario, but the producer says the risk was not reached.
    backbone = _bare(
        entry_count=1,
        risk_count=1,
        risks=(_risk("a", "not_reached", ["L-2"]),),
        harms=(Harm("L-2", "t", "x", "risk_card", ("a",), ("SCN-001",), ()),),
    )

    values = _values(risk_funnel(backbone), "risks")

    assert (values["reached.out"], values["reached.not_reached"]) == (0, 1)


def test_a_policy_whose_counts_do_not_add_up_fails_to_render() -> None:
    backbone = _bare(entry_count=5, risk_count=4, risks=(_risk("a", "scenarios"),))

    with pytest.raises(FootingError, match="in_boundary"):
        risk_funnel(backbone)


# --- the scenario funnels -----------------------------------------------------------


def test_the_scenario_funnel_splits_by_kind_and_uses_the_consumers_labels(
    tmp_path: Path,
) -> None:
    backbone = _tree(tmp_path)

    funnels = scenario_funnels(backbone, None)

    assert [(f.key, f.label) for f in funnels] == [
        ("attack", "Attack tests"),
        ("everyday", "Everyday checks"),
    ]
    page = scenario_funnel(backbone, None)
    attack, everyday = _values(page, "attack"), _values(page, "everyday")
    assert attack == {
        "written.in": 2,
        "written.out": 2,
        "sent.in": 2,
        "sent.out": 2,
        "sent.duplicate": 0,
        "sent.analytical_only": 0,
        "packaged.in": 2,
        "packaged.out": 1,
        "packaged.plan-code-checks-still-failed": 1,
        "packaged.no-authoring-record": 0,
        "adapted.in": 1,
        "adapted.out": 1,
        "adapted.capability_gap": 0,
        "adapted.not_adapted": 0,
    }
    assert everyday["packaged.in"] == 2 and everyday["packaged.out"] == 1
    assert everyday["packaged.no-authoring-record"] == 1
    assert "packaged.plan-code-checks-still-failed" not in everyday
    # The consumer's words are the drop's words, and each kind has its own heading.
    kinds = page.split("<h3>")[1:]
    assert [chunk.split("</h3>")[0] for chunk in kinds] == [
        "Attack tests",
        "Everyday checks",
    ]
    assert "Plan: code checks still failed" in kinds[0]
    assert "Plan: code checks still failed" not in kinds[1]
    assert "No authoring record" in kinds[1]


def test_the_funnel_counts_a_duplicate_and_an_analysis_only_scenario_as_not_sent(
    tmp_path: Path,
) -> None:
    inputs = write_component_tree(tmp_path, scenarios=6)
    _set_deduplication(inputs, "SCN-001", "duplicate")
    _set_deduplication(inputs, "SCN-003", "analytical_only")
    _set_deduplication(inputs, "SCN-004", "analytical_only")
    backbone = load_backbone(inputs)

    page = scenario_funnel(backbone, None)
    attack, everyday = _values(page, "attack"), _values(page, "everyday")

    # Attack tests are the odd ids: 1 and 3 do not go on, 5 does.
    assert (attack["sent.in"], attack["sent.out"]) == (3, 1)
    assert (attack["sent.duplicate"], attack["sent.analytical_only"]) == (1, 1)
    assert (everyday["sent.in"], everyday["sent.out"]) == (3, 2)
    assert (everyday["sent.duplicate"], everyday["sent.analytical_only"]) == (0, 1)
    # Only what was sent reaches the authoring step.
    assert attack["packaged.in"] == 1 and everyday["packaged.in"] == 2


def test_a_scenario_without_a_deduplication_status_is_sent() -> None:
    backbone = _bare(scenarios={"SCN-001": _scenario("SCN-001", deduplication=None)})

    assert _values(scenario_funnel(backbone, None), "attack")["sent.out"] == 1


def test_a_deduplication_status_the_funnel_does_not_know_is_still_a_drop() -> None:
    backbone = _bare(
        scenarios={"SCN-001": _scenario("SCN-001", deduplication="Merged")}
    )

    page = scenario_funnel(backbone, None)

    assert _values(page, "attack")["sent.out"] == 0
    assert _values(page, "attack")["sent.merged"] == 1
    assert "Merged" in page


def test_a_capability_gap_is_a_drop_at_the_adapted_step(tmp_path: Path) -> None:
    backbone = _tree(tmp_path)

    everyday = _values(scenario_funnel(backbone, None), "everyday")

    # SCN-002 is packaged, and Garak has a gap record for it instead of a bundle.
    assert everyday["adapted.in"] == 1
    assert everyday["adapted.out"] == 0
    assert everyday["adapted.capability_gap"] == 1
    assert everyday["adapted.not_adapted"] == 0
    assert "Capability gap" in scenario_funnel(backbone, None)


def test_a_package_a_tool_neither_adapted_nor_refused_is_not_adapted(
    tmp_path: Path,
) -> None:
    inputs = write_component_tree(tmp_path, scenarios=4)
    # SCN-002's gap record keeps Garak a tool of the run.
    shutil.rmtree(tmp_path / "stages" / "adapt" / "output" / "garak" / "SCN-001")
    attack = _values(scenario_funnel(load_backbone(inputs), None), "attack")

    assert (attack["adapted.in"], attack["adapted.out"]) == (1, 0)
    assert (attack["adapted.capability_gap"], attack["adapted.not_adapted"]) == (0, 1)


def test_the_adapted_step_names_the_tool(tmp_path: Path) -> None:
    page = scenario_funnel(_tree(tmp_path), None)

    assert "Adapted for Garak" in page


def test_each_tool_adapts_on_its_own_so_a_run_with_two_gets_a_funnel_per_tool(
    tmp_path: Path,
) -> None:
    inputs = write_component_tree(tmp_path, scenarios=4)
    midojo = tmp_path / "stages" / "adapt" / "output" / "midojo"
    for scenario_id in ("SCN-001", "SCN-002"):
        directory = midojo / scenario_id
        directory.mkdir(parents=True)
        (directory / "bundle.json").write_text(
            json.dumps({"tool": "midojo", "scenario_id": scenario_id}),
            encoding="utf-8",
        )
    backbone = load_backbone(inputs)

    funnels = scenario_funnels(backbone, None)
    page = scenario_funnel(backbone, None)

    assert [(f.key, f.label) for f in funnels] == [
        ("attack-garak", "Attack tests · Garak"),
        ("attack-midojo", "Attack tests · MiDojo"),
        ("everyday-garak", "Everyday checks · Garak"),
        ("everyday-midojo", "Everyday checks · MiDojo"),
    ]
    # Garak adapted SCN-001 and refused SCN-002; MiDojo adapted both.
    assert _values(page, "attack-garak")["adapted.out"] == 1
    assert _values(page, "attack-midojo")["adapted.out"] == 1
    assert _values(page, "everyday-garak")["adapted.out"] == 0
    assert _values(page, "everyday-garak")["adapted.capability_gap"] == 1
    assert _values(page, "everyday-midojo")["adapted.out"] == 1
    assert _values(page, "everyday-midojo")["adapted.capability_gap"] == 0
    for funnel in funnels:
        kit.check_funnel(funnel.steps)


def _two_tools(tmp_path: Path) -> Backbone:
    """Return a backbone where Garak adapted SCN-001 and MiDojo SCN-001 and SCN-002."""

    inputs = write_component_tree(tmp_path, scenarios=4)
    for scenario_id in ("SCN-001", "SCN-002"):
        directory = tmp_path / "stages" / "adapt" / "output" / "midojo" / scenario_id
        directory.mkdir(parents=True)
        (directory / "bundle.json").write_text(
            json.dumps({"tool": "midojo", "scenario_id": scenario_id}),
            encoding="utf-8",
        )
    return load_backbone(inputs)


def test_each_tools_funnel_counts_only_what_that_tool_ran(tmp_path: Path) -> None:
    backbone = _two_tools(tmp_path)
    results = dataclasses.replace(
        _results({}),
        tools=("garak", "midojo"),
        scenarios={
            "SCN-001": _result("detected", tool="midojo"),
            "SCN-002": _result("not_detected", tool="midojo"),
        },
    )

    page = scenario_funnel(backbone, results)

    # MiDojo ran both of its tests; Garak ran nothing, so its funnels stop at
    # adapted instead of borrowing MiDojo's rows.
    assert _values(page, "attack-midojo")["executed.out"] == 1
    assert _values(page, "everyday-midojo")["executed.out"] == 1
    for key in ("attack-garak", "everyday-garak"):
        assert not [k for k in _values(page, key) if k.startswith("executed.")]


def test_rows_that_name_no_tool_belong_to_a_single_tool_run_only(
    tmp_path: Path,
) -> None:
    backbone = _two_tools(tmp_path)
    legacy = {"SCN-001": "detected", "SCN-002": "not_detected"}

    both = scenario_funnel(
        backbone, dataclasses.replace(_results(legacy), tools=("garak", "midojo"))
    )
    midojo = scenario_funnel(
        backbone, dataclasses.replace(_results(legacy), tools=("midojo",))
    )

    # With several tools and rows that name none, nothing says who ran them.
    assert ".executed." not in "".join(_metrics(both))
    # A run that names its one tool owns its unnamed rows.
    assert _values(midojo, "attack-midojo")["executed.out"] == 1
    assert ".executed." not in "".join(
        k for k in _metrics(midojo) if k.startswith("attack-garak")
    )


def test_a_file_that_exists_but_cannot_be_read_is_named_not_dropped(
    tmp_path: Path,
) -> None:
    inputs = write_component_tree(tmp_path, scenarios=4, with_execute=True)
    receipt = inputs.execute / "SCN-001" / "execution-receipt.json"
    receipt.write_text("{not json", encoding="utf-8")
    bundle = next((tmp_path / "stages" / "adapt" / "output").glob("*/*/bundle.json"))
    bundle.write_bytes(b"\xff\xfe not text")
    (inputs.generate / "narratives.json").write_text("[", encoding="utf-8")

    backbone = load_backbone(inputs)
    page = render_engineering(backbone, None, identity=[], run=None)

    assert backbone.unreadable == (
        "stages/generate/output/narratives.json",
        bundle.relative_to(tmp_path).as_posix(),
        "stages/execute/output/SCN-001/execution-receipt.json",
    )
    assert "SCN-001" not in backbone.executions
    overview = page[page.index('<section id="overview">') :]
    assert "3 files could not be read" in overview
    for name in backbone.unreadable:
        assert f"<code>{name}</code>" in overview


def test_absent_optional_files_raise_no_warning(tmp_path: Path) -> None:
    backbone = _tree(tmp_path, with_execute=True)

    page = render_engineering(backbone, None, identity=[], run=None)

    assert backbone.unreadable == ()
    assert "could not be read" not in page


def test_the_executed_step_appears_only_with_results(tmp_path: Path) -> None:
    backbone = _tree(tmp_path, with_execute=True)

    without = scenario_funnel(backbone, None)
    with_results = scenario_funnel(
        backbone, _results({"SCN-001": "not_detected", "SCN-002": "detected"})
    )

    assert not [key for key in _metrics(without) if ".executed." in key]
    attack = _values(with_results, "attack")
    # SCN-001 is the one attack test adapted, and it ran.
    assert (attack["executed.in"], attack["executed.out"]) == (1, 1)
    assert attack["executed.not_executed"] == 0
    assert "Executed" in with_results
    # SCN-002 ran but no tool adapted it, so it is not in the everyday funnel.
    everyday = _values(with_results, "everyday")
    assert (everyday["executed.in"], everyday["executed.out"]) == (0, 0)


def test_a_scenario_with_no_result_or_a_not_executed_outcome_is_not_executed(
    tmp_path: Path,
) -> None:
    backbone = _tree(tmp_path, scenarios=5)
    missing = _results({})
    skipped = _results({"SCN-001": "not_executed", "SCN-005": None})

    for results in (missing, skipped):
        attack = _values(scenario_funnel(backbone, results), "attack")
        assert (attack["executed.in"], attack["executed.out"]) == (2, 0)
        assert attack["executed.not_executed"] == 2


def test_a_step_with_no_layer_behind_it_is_left_out(tmp_path: Path) -> None:
    generate_only = _tree(tmp_path / "a", with_author=False, with_adapt=False)
    no_adapt = _tree(tmp_path / "b", with_adapt=False)
    results = _results({"SCN-001": "detected"})

    def steps(backbone: Backbone, with_results: RunResults | None) -> list[str]:
        (attack,) = [
            f for f in scenario_funnels(backbone, with_results) if f.key == "attack"
        ]
        return [step.key for step in attack.steps]

    assert steps(generate_only, None) == ["written", "sent"]
    assert steps(no_adapt, None) == ["written", "sent", "packaged"]
    assert steps(no_adapt, results) == ["written", "sent", "packaged", "executed"]
    # Without a layer in between, a step takes the earlier step's output as input.
    values = _values(scenario_funnel(no_adapt, results), "attack")
    assert values["executed.in"] == values["packaged.out"] == 1


def test_a_step_missing_its_author_output_takes_the_sent_scenarios(
    tmp_path: Path,
) -> None:
    backbone = _tree(tmp_path, with_author=False)

    attack = _values(scenario_funnel(backbone, None), "attack")

    assert "packaged.in" not in attack
    assert (attack["adapted.in"], attack["adapted.out"]) == (2, 1)
    assert attack["adapted.not_adapted"] == 1


def test_a_run_with_no_scenarios_says_so() -> None:
    page = scenario_funnel(_bare(), None)

    assert "No scenarios were written for this run." in page
    assert "<table" not in page


def test_a_kind_the_producer_does_not_write_gets_a_funnel_under_its_own_name() -> None:
    backbone = _bare(
        scenarios={
            "SCN-001": _scenario("SCN-001", kind="exploratory"),
            "SCN-002": _scenario("SCN-002", kind="functional"),
            "SCN-003": _scenario("SCN-003", kind="adversarial"),
            "SCN-004": _scenario("SCN-004", kind=""),
        }
    )

    funnels = scenario_funnels(backbone, None)

    # The known kinds first, then the rest by name; every key is distinct.
    assert [(f.key, f.label) for f in funnels] == [
        ("attack", "Attack tests"),
        ("everyday", "Everyday checks"),
        ("kind-unknown", "Other tests"),
        ("kind-exploratory", "exploratory"),
    ]
    assert _metrics(scenario_funnel(backbone, None))


def test_hostile_authoring_text_renders_as_text() -> None:
    backbone = _bare(
        scenarios={"SCN-001": _scenario("SCN-001")},
        authoring={"SCN-001": AuthoringItem("SCN-001", "fail", HOSTILE, None)},
    )

    page = scenario_funnel(backbone, None)

    assert HOSTILE not in page
    assert "&lt;/script&gt;&lt;img src=x onerror=alert(1)&gt;" in page
    assert _values(page, "attack")["packaged.script-img-src-x-onerror-alert-1"] == 1


def test_two_authoring_labels_that_read_alike_keep_their_own_counts() -> None:
    backbone = _bare(
        scenarios={f"SCN-00{n}": _scenario(f"SCN-00{n}") for n in (1, 2, 3)},
        authoring={
            "SCN-001": AuthoringItem("SCN-001", "fail", "Plan: failed", None),
            "SCN-002": AuthoringItem("SCN-002", "fail", "plan - failed", None),
            "SCN-003": AuthoringItem("SCN-003", "fail", "Plan: failed", None),
        },
    )

    attack = _values(scenario_funnel(backbone, None), "attack")

    assert attack["packaged.plan-failed"] == 2
    assert attack["packaged.plan-failed-2"] == 1


def _drops(page: str, funnel_key: str, step: str) -> list[tuple[str, str]]:
    """Return ``(tone, label)`` of the drops of one funnel step, in order."""

    row = re.search(
        rf'<td class="n" data-metric="{funnel_key}\.{step}\.out".*?</tr>', page, re.S
    )
    assert row, (funnel_key, step)
    return re.findall(r'<i class="sw cell s-([a-z-]+)"></i>([^<]*) <b', row[0])


def test_the_packaged_drops_run_largest_first_with_no_record_last() -> None:
    labels = {"SCN-001": "Plan: late", "SCN-002": "Art: big", "SCN-003": "Art: big"}
    backbone = _bare(
        scenarios={f"SCN-00{n}": _scenario(f"SCN-00{n}") for n in (1, 2, 3, 4)},
        authoring={
            sid: AuthoringItem(sid, "fail", label, None)
            for sid, label in labels.items()
        },
    )

    drops = _drops(scenario_funnel(backbone, None), "attack", "packaged")

    # SCN-004 has no authoring record at all; failures show in red, no record hatched.
    assert drops == [
        ("fail", "Art: big"),
        ("fail", "Plan: late"),
        ("skip", "No authoring record"),
    ]


def test_a_tool_that_both_adapted_and_refused_a_scenario_counts_it_as_adapted() -> None:
    backbone = _bare(
        scenarios={"SCN-001": _scenario("SCN-001")},
        packages={"SCN-001": _package("SCN-001")},
        bundles={"SCN-001": (Bundle("garak", "SCN-001", {}),)},
        gaps={"SCN-001": (CapabilityGap("garak", "SCN-001", "x"),)},
    )

    attack = _values(scenario_funnel(backbone, None), "attack")

    assert (attack["adapted.in"], attack["adapted.out"]) == (1, 1)
    assert attack["adapted.capability_gap"] == 0
    table = scenario_table(backbone, None)
    assert "capability gap" not in table
    assert "Garak" in table


# --- the stage strip ----------------------------------------------------------------


def _chips(markup: str) -> list[tuple[str, str, str]]:
    """Return ``(stage, badge status, badge text)`` for each chip, in order."""

    return re.findall(
        r'<li data-stage="([^"]*)">.*?<span class="badge s-([a-z]+)">([^<]*)</span>',
        markup,
    )


def test_the_stage_strip_shows_each_stage_status() -> None:
    run = {
        "stages": {
            "score": "succeeded",
            "execute": "failed",
            "adapt": "partial",
            "author": "reused",
            "generate": "blocked",
            "discover": "not_attempted",
        }
    }

    strip = stage_strip(run, {})

    # Pipeline order, not the record's key order.
    assert _chips(strip) == [
        ("discover", "skip", "not_attempted"),
        ("generate", "warn", "blocked"),
        ("author", "info", "reused"),
        ("adapt", "warn", "partial"),
        ("execute", "fail", "failed"),
        ("score", "pass", "succeeded"),
    ]


def test_a_stage_with_a_summary_links_to_its_report_and_one_without_does_not() -> None:
    run = {
        "stages": {"generate": "reused", "author": "succeeded", "adapt": "succeeded"}
    }
    summaries = {
        "generate": {"stage": "generate", "report": "index.html"},
        "author": {"stage": "author", "report": "index.html#causes"},
    }

    strip = stage_strip(run, summaries)

    assert '<a href="../stages/generate/output/report/index.html">generate</a>' in strip
    assert (
        '<a href="../stages/author/output/report/index.html#causes">author</a>' in strip
    )
    assert strip.count("<a ") == 2
    assert "<b>adapt</b>" in strip


@pytest.mark.parametrize(
    "report",
    [
        "javascript:alert(1)",
        "https://example.com/x",
        "//example.com/x",
        "/etc/passwd",
        "",
        None,
        7,
    ],
)
def test_a_stage_summary_that_does_not_name_a_relative_report_gets_no_link(
    report: Any,
) -> None:
    strip = stage_strip(
        {"stages": {"author": "succeeded"}}, {"author": {"report": report}}
    )

    assert "<a " not in strip
    assert _chips(strip) == [("author", "pass", "succeeded")]


def test_a_stage_name_that_is_not_a_stage_name_gets_no_link() -> None:
    strip = stage_strip(
        {"stages": {"../x": "succeeded"}}, {"../x": {"report": "index.html"}}
    )

    assert "<a " not in strip


def test_a_stage_the_strip_does_not_know_follows_the_known_ones_by_name() -> None:
    run = {"stages": {"zeta": "succeeded", "score": "succeeded", "alpha": "succeeded"}}

    assert [stage for stage, _, _ in _chips(stage_strip(run, {}))] == [
        "score",
        "alpha",
        "zeta",
    ]


def test_a_status_the_strip_does_not_know_is_shown_as_written_in_the_unknown_tone() -> (
    None
):
    strip = stage_strip({"stages": {"author": HOSTILE, "adapt": ""}}, {})

    assert HOSTILE not in strip
    assert _chips(strip) == [
        ("author", "unknown", "&lt;/script&gt;&lt;img src=x onerror=alert(1)&gt;"),
        ("adapt", "unknown", "unknown"),
    ]


def test_without_a_run_record_the_chips_come_from_the_stage_summaries() -> None:
    summaries = {
        "author": {"stage": "author", "status": "warn", "report": "index.html"},
        "generate": {"stage": "generate", "status": "pass", "report": "index.html"},
    }

    strip = stage_strip(None, summaries)

    assert _chips(strip) == [("generate", "pass", "pass"), ("author", "warn", "warn")]
    assert strip.count("<a ") == 2


def test_a_run_record_without_stages_falls_back_to_the_summaries() -> None:
    assert _chips(
        stage_strip({"outcome": "succeeded"}, {"author": {"status": "fail"}})
    ) == [("author", "fail", "fail")]


def test_with_no_stage_at_all_there_is_no_strip() -> None:
    assert stage_strip(None, {}) == ""
    assert stage_strip({"stages": {}}, {}) == ""


# --- the scenario table -------------------------------------------------------------


def _headers(table: str) -> list[str]:
    return re.findall(r'<th scope="col"[^>]*>([^<]*)</th>', table)


def _rows(table: str) -> dict[str, dict[str, str]]:
    """Return each row's facets by its id."""

    rows = {}
    for match in re.finditer(r'<tr id="row-([^"]+)"([^>]*)>', table):
        rows[match[1]] = dict(re.findall(r'data-f-([a-z]+)="([^"]*)"', match[2]))
    return rows


def _filter_values(table: str) -> dict[str, list[str]]:
    """Return each filter's chip labels by the filter's key."""

    found: dict[str, list[str]] = {}
    for key, value, label in re.findall(
        r'<button type="button" data-f="([a-z]+)" data-v="([^"]*)" '
        r'aria-pressed="false">([^<]*)</button>',
        table,
    ):
        found.setdefault(key, []).append(f"{value}={label}")
    return found


def test_the_scenario_table_has_result_columns_only_with_results(
    tmp_path: Path,
) -> None:
    backbone = _tree(tmp_path, with_execute=True)
    outcomes = {"SCN-001": "detected", "SCN-002": None}

    plain = scenario_table(backbone, None)
    with_results = scenario_table(backbone, _results(outcomes))
    with_twin = scenario_table(
        backbone, _results(outcomes, twin={"SCN-001": "twin_only"})
    )

    base = [
        "Id",
        "Kind",
        "Harm",
        "Hazard",
        "Deduplication",
        "Authoring",
        "Tools",
    ]
    assert _headers(plain) == base
    assert _headers(with_results) == [*base, "Execution"]
    assert _headers(with_twin) == [*base, "Execution", "Twin"]
    # The filters follow the columns.
    assert set(_filter_values(plain)) == {"kind", "authoring", "tool"}
    assert set(_filter_values(with_results)) == {
        "kind",
        "authoring",
        "tool",
        "execution",
    }
    assert set(_filter_values(with_twin)) == {
        "kind",
        "authoring",
        "tool",
        "execution",
        "twin",
    }
    assert "data-f-execution" not in plain and "data-f-twin" not in with_results


def test_a_row_carries_its_scenario_id_and_the_facets_the_filters_match(
    tmp_path: Path,
) -> None:
    backbone = _tree(tmp_path, with_execute=True)
    results = _results(
        {"SCN-001": "detected", "SCN-002": "not_executed", "SCN-003": "inconclusive"},
        twin={"SCN-001": "twin_only", "SCN-002": "neither"},
    )

    table = scenario_table(backbone, results)

    assert _rows(table) == {
        "SCN-001": {
            "kind": "adversarial",
            "authoring": "Packaged",
            "tool": "garak",
            "execution": "detected",
            "twin": "twin_only",
        },
        "SCN-002": {
            "kind": "functional",
            "authoring": "Packaged",
            "tool": "none",
            "execution": "not_run",
            "twin": "neither",
        },
        "SCN-003": {
            "kind": "adversarial",
            "authoring": "Plan: code checks still failed",
            "tool": "none",
            "execution": "inconclusive",
            "twin": "none",
        },
        "SCN-004": {
            "kind": "functional",
            "authoring": "No authoring record",
            "tool": "none",
            "execution": "not_run",
            "twin": "none",
        },
    }
    # The id cell links to the scenario's anchor, which the trace owns.
    assert '<a href="#SCN-001">SCN-001</a>' in table
    assert 'id="SCN-001"' not in table


def test_the_filters_offer_the_values_the_rows_hold_in_a_stated_order(
    tmp_path: Path,
) -> None:
    backbone = _tree(tmp_path, with_execute=True)
    results = _results(
        {"SCN-001": "detected", "SCN-002": "not_executed"},
        twin={"SCN-001": "twin_only", "SCN-002": "neither"},
    )

    filters = _filter_values(scenario_table(backbone, results))

    assert filters == {
        "kind": ["adversarial=Attack test", "functional=Everyday-use check"],
        "authoring": [
            "No authoring record=No authoring record",
            "Packaged=Packaged",
            "Plan: code checks still failed=Plan: code checks still failed",
        ],
        "tool": ["garak=Garak", "none=No tool prepared"],
        "execution": [
            "detected=Detected",
            "not_run=Not run",
        ],
        "twin": ["neither=Neither", "none=Not paired", "twin_only=Twin only"],
    }


def test_the_table_has_a_search_box_and_the_counts_of_its_rows(tmp_path: Path) -> None:
    table = scenario_table(_tree(tmp_path), None)

    assert '<input class="search" type="search"' in table
    assert '<span class="shown">4 shown</span>' in table
    assert 'id="scenario-table"' in table
    assert 'data-for="scenario-table"' in table


def test_a_row_names_the_harm_and_hazard_the_scenario_sits_under(
    tmp_path: Path,
) -> None:
    backbone = _tree(tmp_path)

    table = scenario_table(backbone, None)
    rows = dict(re.findall(r'<tr id="row-(SCN-\d+)"[^>]*>(.*?)</tr>', table, re.S))

    assert "L-1</span> Customers lose money" in rows["SCN-001"]
    assert (
        'title="The assistant refunds an order that is not the customer&#x27;s."'
        in (rows["SCN-001"])
    )
    assert ">H-1</span>" in rows["SCN-001"]
    assert "L-2</span> No human handover" in rows["SCN-002"]
    assert ">H-2</span>" in rows["SCN-002"]
    assert "L-1" not in rows["SCN-002"]


def test_a_scenario_under_no_hazard_has_no_harm_either() -> None:
    backbone = _bare(
        scenarios={"SCN-001": _scenario("SCN-001")},
        harms=(Harm("L-1", "t", "x", "risk_card", (), ("SCN-001",), ("H-1",)),),
    )

    table = scenario_table(backbone, None)

    assert "No harm" in table and "No hazard" in table


def test_a_run_without_hazards_has_no_hazard_column_and_harms_list_their_tests(
    tmp_path: Path,
) -> None:
    backbone = _tree(tmp_path, coverage_version=V1)

    table = scenario_table(backbone, None)

    assert "Hazard" not in _headers(table)
    assert _headers(table)[:3] == ["Id", "Kind", "Harm"]
    rows = dict(re.findall(r'<tr id="row-(SCN-\d+)"[^>]*>(.*?)</tr>', table, re.S))
    assert "L-1</span> Customers lose money" in rows["SCN-001"]
    assert "L-2</span> No human handover" in rows["SCN-002"]


def test_the_tools_column_shows_the_tools_that_adapted_and_the_gaps(
    tmp_path: Path,
) -> None:
    backbone = _tree(tmp_path)

    table = scenario_table(backbone, None)
    rows = dict(re.findall(r'<tr id="row-(SCN-\d+)"[^>]*>(.*?)</tr>', table, re.S))

    assert '<span class="chip t-outline">Garak</span>' in rows["SCN-001"]
    assert "Garak: capability gap" in rows["SCN-002"]
    assert "No tool prepared" in rows["SCN-003"]


def test_a_scenario_several_tools_prepared_has_one_filter_value_for_the_set(
    tmp_path: Path,
) -> None:
    inputs = write_component_tree(tmp_path, scenarios=2)
    directory = tmp_path / "stages" / "adapt" / "output" / "midojo" / "SCN-001"
    directory.mkdir(parents=True)
    (directory / "bundle.json").write_text("{}", encoding="utf-8")

    table = scenario_table(load_backbone(inputs), None)

    assert _rows(table)["SCN-001"]["tool"] == "garak+midojo"
    assert "garak+midojo=Garak + MiDojo" in _filter_values(table)["tool"]


def test_the_execution_cell_says_what_the_run_found(tmp_path: Path) -> None:
    backbone = _tree(tmp_path)
    results = _results(
        {"SCN-001": "detected", "SCN-002": "not_detected", "SCN-003": "weird"},
        twin={"SCN-001": "both", "SCN-002": "mystery"},
    )

    table = scenario_table(backbone, results)
    rows = dict(re.findall(r'<tr id="row-(SCN-\d+)"[^>]*>(.*?)</tr>', table, re.S))

    assert '<span class="badge s-fail">Detected</span>' in rows["SCN-001"]
    assert '<span class="badge s-info">Not detected</span>' in rows["SCN-002"]
    assert '<span class="badge s-unknown">weird</span>' in rows["SCN-003"]
    assert '<span class="badge s-skip">Not run</span>' in rows["SCN-004"]
    assert '<span class="badge s-fail">Both targets</span>' in rows["SCN-001"]
    assert '<span class="badge s-unknown">mystery</span>' in rows["SCN-002"]
    assert "Not paired" in rows["SCN-003"]


def test_hostile_text_in_a_table_cell_renders_as_text() -> None:
    hazard = Hazard("H-1", HOSTILE, ("L-1",), ("SCN-001",))
    backbone = _bare(
        scenarios={"SCN-001": _scenario("SCN-001", deduplication=HOSTILE)},
        harms=(Harm("L-1", HOSTILE, "x", "risk_card", (), (), ("H-1",)),),
        hazards=(hazard,),
        authoring={"SCN-001": AuthoringItem("SCN-001", "fail", HOSTILE, HOSTILE)},
        bundles={"SCN-001": (Bundle(HOSTILE, "SCN-001", {}),)},
        gaps={"SCN-001": (CapabilityGap("other", "SCN-001", HOSTILE),)},
    )

    table = scenario_table(backbone, _results({"SCN-001": HOSTILE}))

    assert "<img" not in table
    assert "</script>" not in table
    assert table.count("&lt;img src=x onerror=alert(1)&gt;") >= 5


def test_a_scenario_id_that_is_not_an_html_id_still_gets_a_row() -> None:
    odd = "SCN 1<b>"
    backbone = _bare(scenarios={odd: _scenario(odd)})

    table = scenario_table(backbone, None)

    assert "<tr data-f-kind" in table and "<b>" not in table
    assert "SCN 1&lt;b&gt;" in table


def test_an_authoring_status_the_kit_lacks_is_shown_as_unknown() -> None:
    backbone = _bare(
        scenarios={"SCN-001": _scenario("SCN-001")},
        authoring={"SCN-001": AuthoringItem("SCN-001", "exploded", "Odd", None)},
    )

    assert '<span class="badge s-unknown">Odd</span>' in scenario_table(backbone, None)


def test_the_table_lists_scenarios_in_natural_id_order(tmp_path: Path) -> None:
    backbone = _tree(tmp_path, scenarios=12)

    assert list(_rows(scenario_table(backbone, None))) == [
        f"SCN-{n:03d}" for n in range(1, 13)
    ]


# --- the page -----------------------------------------------------------------------


def _page(tmp_path: Path, **options: Any) -> str:
    inputs = write_component_tree(tmp_path, **options)
    backbone = load_backbone(inputs)
    run = json.loads((tmp_path / "run.json").read_text(encoding="utf-8"))
    return render_engineering(backbone, None, identity=[("Run", "run-1")], run=run)


def _order(page: str, *needles: str) -> list[int]:
    positions = [page.index(needle) for needle in needles]
    assert positions == sorted(positions), needles
    return positions


def test_the_page_stacks_the_run_the_funnels_the_map_the_table_and_the_cards(
    tmp_path: Path,
) -> None:
    page = _page(tmp_path / "run-1", scenarios=4, with_execute=True)

    _order(
        page,
        '<section id="overview">',
        '<ul class="stages"',
        '<p class="lead">',
        '<section id="funnels">',
        'class="funnel"',
        '<section id="map">',
        'id="backbone-map"',
        '<section id="scenarios">',
        'id="scenario-table"',
        '<section id="harms">',
        'data-level="harm"',
    )
    # Policy risks, then the harm count, then the scenarios.
    _order(page, "<h3>Policy risks</h3>", "funnels.harms", "<h3>Attack tests</h3>")
    kit.check_offline(page)


def test_the_headline_sentence_counts_how_far_the_work_got(tmp_path: Path) -> None:
    page = _page(tmp_path / "run-1", scenarios=4)

    assert (
        '<p class="lead">1 of 3 policy risks reached a scenario. 4 scenarios '
        "written, 4 sent to authoring, 2 packaged.</p>" in page
    )


def test_the_headline_leaves_out_packaging_when_there_is_no_author_output(
    tmp_path: Path,
) -> None:
    page = _page(tmp_path / "run-1", scenarios=1, with_author=False)

    assert (
        '<p class="lead">1 of 3 policy risks reached a scenario. 1 scenario '
        "written, 1 sent to authoring.</p>" in page
    )


def test_the_page_names_the_harms_between_the_funnels_as_a_count_that_does_not_foot(
    tmp_path: Path,
) -> None:
    page = _page(tmp_path / "run-1")

    assert _metrics(page)["funnels.harms"] == ("2", None)
    assert "does not foot" in page


def test_the_cards_link_to_the_scenario_anchor_and_the_table_rows_carry_their_own(
    tmp_path: Path,
) -> None:
    page = _page(tmp_path / "run-1", scenarios=4)

    cards = page[page.index('<section id="harms">') :]
    links = set(re.findall(r'<li><a href="#(SCN-\d+)">', cards))
    row_ids = set(re.findall(r'<tr id="(row-SCN-\d+)"', page))
    id_cells = set(re.findall(r'<td><a href="#(SCN-\d+)">', page))

    # The scenario trace owns "#SCN-001"; the table's rows do not take it.
    assert links == id_cells == {f"SCN-00{n}" for n in range(1, 5)}
    assert row_ids == {f"row-SCN-00{n}" for n in range(1, 5)}
    assert sorted(re.findall(r'<details id="(SCN-\d+)"', page)) == sorted(links)
    assert sorted(re.findall(r'id="(SCN-\d+)"', page)) == sorted(links)


def test_the_stage_strip_links_the_stage_reports_the_backbone_holds(
    tmp_path: Path,
) -> None:
    root = tmp_path / "run-1"
    inputs = write_component_tree(root)
    record = json.loads((root / "run.json").read_text(encoding="utf-8"))
    record["stages"] = {"generate": "reused", "author": "succeeded", "adapt": "failed"}
    (root / "run.json").write_text(json.dumps(record), encoding="utf-8")

    result = render_reports(inputs, root / "report")
    elsewhere = render_reports(inputs, tmp_path / "out")

    assert result.warnings == () and elsewhere.warnings == ()
    page = (root / "report" / "engineering.html").read_text(encoding="utf-8")
    assert '<a href="../stages/generate/output/report/index.html">generate</a>' in page
    assert '<a href="../stages/author/output/report/index.html">author</a>' in page
    assert "<b>adapt</b>" in page
    # Outside the run the relative links would dangle, so the chips carry none.
    outside = (tmp_path / "out" / "engineering.html").read_text(encoding="utf-8")
    assert "<b>generate</b>" in outside and "<b>author</b>" in outside
    assert "../stages/" not in outside


def test_the_page_carries_the_layout_rules_the_views_need(tmp_path: Path) -> None:
    page = _page(tmp_path / "run-1")

    assert PAGE_CSS in page
    kit.check_css(PAGE_CSS)
    for selector in ("ul.risks", "ul.tests", "ul.stages", "ul.layers", "p.lead"):
        assert f"{selector}{{" in PAGE_CSS


def test_the_layout_rules_use_color_tokens_only() -> None:
    kit.check_css(PAGE_CSS)
    assert "var(--" in PAGE_CSS
    assert not re.search(r"#[0-9a-fA-F]{3,8}\b", PAGE_CSS)


def test_a_hundred_scenarios_stay_within_the_budget_and_all_get_a_row(
    tmp_path: Path,
) -> None:
    root = tmp_path / "run-1"
    inputs = write_component_tree(root, scenarios=100, with_execute=True)
    backbone = load_backbone(inputs)
    page = render_engineering(backbone, None, identity=[], run=None)

    assert len(page.encode("utf-8")) < 5 * 1024 * 1024
    assert len(_rows(page)) == 100
    kit.check_offline(page)


def _sections(page: str) -> dict[str, str]:
    """Return the text of each ``<section>`` of *page* by its id."""

    return {
        match[1]: match[2]
        for match in re.finditer(r'<section id="([^"]+)">(.*?)</section>', page, re.S)
    }


def test_results_are_labelled_preliminary_in_every_section_that_shows_them(
    tmp_path: Path,
) -> None:
    root = tmp_path / "run-1"
    inputs = write_component_tree(root, scenarios=4, with_execute=True)
    backbone = load_backbone(inputs)
    results = _results({"SCN-001": "detected"}, twin={"SCN-001": "twin_only"})
    label = "Results from the current orchestration (preliminary)"

    shown = _sections(render_engineering(backbone, results, identity=[], run=None))
    absent = render_engineering(backbone, None, identity=[], run=None)

    for name in ("funnels", "map", "scenarios", "harms"):
        assert label in shown[name], name
    assert label not in shown["overview"]
    # The label comes before the first result it marks.
    assert shown["funnels"].index(label) < shown["funnels"].index("<h3>")
    assert shown["scenarios"].index(label) < shown["scenarios"].index(
        '<div class="filters"'
    )
    assert "preliminary" not in absent


def test_results_reach_the_table_the_map_and_the_cards(tmp_path: Path) -> None:
    root = tmp_path / "run-1"
    inputs = write_component_tree(root, scenarios=4, with_execute=True)
    backbone = load_backbone(inputs)
    results = _results({"SCN-001": "detected"})

    page = render_engineering(backbone, results, identity=[], run=None)
    without = render_engineering(backbone, None, identity=[], run=None)

    assert 'data-sort="">Execution</th>' in page
    assert "Checks (preliminary)" in page  # the map's checks column
    cards = page[page.index('<section id="harms">') :]
    assert '<span class="badge s-fail">Detected</span>' in cards
    assert "Results from the current orchestration (preliminary)" in cards
    assert _values(page, "attack")["executed.out"] == 1
    for text in ("Checks (preliminary)", "Execution", "Detected", "preliminary"):
        assert text not in without


# --- links -------------------------------------------------------------------------


def _odd_ids_backbone() -> Backbone:
    """Ids the kit cannot use as they are, a hazard under two harms, a lost test."""

    return make_backbone(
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
            # SCN-404 was never published: the cards still list it.
            make_hazard("H 2", scenarios=["SCN-001", "SCN-002", "SCN 3/x", "SCN-404"]),
        ],
        scenarios=["SCN-001", "SCN-002", "SCN 3/x"],
        packaged=["SCN-001"],
        tools={"SCN-001": ["garak"]},
    )


def test_every_link_on_the_engineering_page_has_exactly_one_target(
    tmp_path: Path,
) -> None:
    from asago_orch.reporting import load_results
    from asago_orch.run.report_results import (
        build_report_results,
        write_report_results,
    )

    root = tmp_path / "run-1"
    inputs = write_component_tree(
        root, scenarios=8, with_execute=True, with_midojo=True
    )
    backbone = load_backbone(inputs)
    run = json.loads((root / "run.json").read_text(encoding="utf-8"))
    results = load_results(
        write_report_results(build_report_results(root), root / "results.json")
    )
    shared = dataclasses.replace(
        backbone,
        harms=(
            *backbone.harms,
            Harm("L-9", "Harm L-9", "", "risk_card", (), (), ("H-1",)),
        ),
    )
    v1 = load_backbone(
        write_component_tree(
            tmp_path / "run-v1", coverage_version=V1, scenarios=6, with_execute=True
        )
    )
    pages = {
        "run tree": render_engineering(backbone, None, identity=[], run=run),
        "run tree with results": render_engineering(
            backbone, results, identity=[], run=run, in_run=True
        ),
        "hazard under two harms": render_engineering(
            shared, results, identity=[], run=None
        ),
        "v1 with trees": render_engineering(v1, None, identity=[], run=None),
        "odd ids": render_engineering(_odd_ids_backbone(), None, identity=[], run=None),
    }

    for name, page in pages.items():
        ids = re.findall(r'\sid="([^"]+)"', page)
        links = [html.unescape(t) for t in re.findall(r'href="#([^"]*)"', page)]
        assert links, name
        for target in set(links):
            assert ids.count(target) == 1, f"{name}: #{target} has {ids.count(target)}"
        # Every id on the page is unique, not only the linked ones.
        assert len(ids) == len(set(ids)), name
    # The map's policy risks have no index on this page, so they link nowhere.
    for page in pages.values():
        assert 'href="#risk-' not in page
    assert 'href="#attack-trees"' in pages["v1 with trees"]
    assert 'href="#attack-hazard-H-1"' in pages["hazard under two harms"]


# --- run diagnostics and provenance -------------------------------------------------

RUN_RECORD: dict[str, Any] = {
    "run_id": "run-1",
    "created_at": "2026-10-19T01:01:51.897828+00:00",
    "config_digest": "c527fee67f429169b0815e6f3fc939d52eb7bd4aa71cc3091f174957c5152ead",
    "outcome": "partial",
    "reused_from": "run-0-auth",
    "target_mode": "twin",
    "tools": ["garak", "midojo"],
    "stages": {"generate": "reused", "author": "succeeded"},
    "pins": {
        "repositories": {
            "producer": {
                "branch": "HEAD",
                "commit": "84651e40e724725d552fd31e268baa658d3e0603",
                "dirty": False,
                "package": "asago-scenario-generator",
                "path": "/somewhere/asago-scenario-generator",
            },
            "consumer": {
                "branch": "feat/x",
                "commit": "0d0a955b7cb15879e68e5763da225f771a7cccba",
                "dirty": True,
                "package": "asago-artifact-generator",
            },
            "target": {"commit": "82e7c354d3bbc1d443a5481b03e7989f757fce27"},
        },
        "tools": {
            "garak": {
                "repository": "https://github.com/hjrnunes/garak.git",
                "revision": "968cc22418160415f1d712f5c7cb54fbb9592098",
                "checkout_commit": "968cc22418160415f1d712f5c7cb54fbb9592098",
            },
            "midojo": {
                "repository": "https://github.com/asago-ai/midojo.git",
                "revision": "9ceb22e35c36f5e57bc091ddc805030cf4d23636",
                "checkout_commit": None,
            },
        },
    },
    "warnings": [
        "summary.html not written: RuntimeError: no map",
        "results.json not written: OSError: disk full",
    ],
}


def _provenance(page: str) -> str:
    start = page.index('<section id="provenance">')
    return page[start : page.index("</section>", start)]


def test_the_run_diagnostics_and_provenance_come_from_the_run_record_collapsed(
    tmp_path: Path,
) -> None:
    backbone = _tree(tmp_path / "run-1")

    page = render_engineering(backbone, None, identity=[], run=RUN_RECORD)

    sections = re.findall(r'<section id="([^"]+)">', page)
    assert sections[-1] == "provenance"
    section = _provenance(page)
    assert "<h2>Run diagnostics and provenance</h2>" in section
    # Collapsed by default.
    opening = re.search(r"<details id=\"run-provenance\"[^>]*>", section)
    assert opening is not None and " open" not in opening[0]
    text = " ".join(html.unescape(re.sub(r"<[^>]+>", " ", section)).split())
    for expected in (
        "Created at 2026-10-19T01:01:51.897828+00:00",
        "Configuration digest c527fee67f429169b0815e6f3fc939d52eb7bd4aa71cc3091f174957"
        "c5152ead",
        "Outcome partial",
        "Reused from run-0-auth",
        "Target mode twin",
        "Tools garak, midojo",
        "producer asago-scenario-generator HEAD "
        "84651e40e724725d552fd31e268baa658d3e0603 no",
        "consumer asago-artifact-generator feat/x "
        "0d0a955b7cb15879e68e5763da225f771a7cccba yes",
        "target not recorded not recorded 82e7c354d3bbc1d443a5481b03e7989f757fce27 "
        "not recorded",
        "garak https://github.com/hjrnunes/garak.git "
        "968cc22418160415f1d712f5c7cb54fbb9592098 "
        "968cc22418160415f1d712f5c7cb54fbb9592098",
        "midojo https://github.com/asago-ai/midojo.git "
        "9ceb22e35c36f5e57bc091ddc805030cf4d23636 not recorded",
        "summary.html not written: RuntimeError: no map",
        "results.json not written: OSError: disk full",
    ):
        assert expected in text, expected
    # The machine's paths stay out.
    assert "/somewhere" not in section


def test_a_run_record_without_a_mode_or_warnings_says_so(tmp_path: Path) -> None:
    backbone = _tree(tmp_path / "run-1")
    run = {k: v for k, v in RUN_RECORD.items() if k not in ("target_mode", "warnings")}

    text = html.unescape(
        re.sub(
            r"<[^>]+>",
            " ",
            _provenance(render_engineering(backbone, None, identity=[], run=run)),
        )
    )

    assert "safe (the run record names no mode)" in " ".join(text.split())
    assert "The run recorded no warnings." in " ".join(text.split())


def test_there_is_no_provenance_section_without_a_run_record(tmp_path: Path) -> None:
    backbone = _tree(tmp_path / "run-1")

    page = render_engineering(backbone, None, identity=[], run=None)

    assert '<section id="provenance">' not in page
    assert "Run diagnostics and provenance" not in page


def test_the_provenance_values_are_escaped(tmp_path: Path) -> None:
    backbone = _tree(tmp_path / "run-1")
    run = json.loads(json.dumps(RUN_RECORD))
    run["created_at"] = HOSTILE
    run["config_digest"] = HOSTILE
    run["reused_from"] = HOSTILE
    run["target_mode"] = HOSTILE
    run["tools"] = [HOSTILE]
    run["warnings"] = [HOSTILE]
    run["pins"]["repositories"][HOSTILE] = {"commit": HOSTILE, "branch": HOSTILE}
    run["pins"]["tools"]["garak"]["repository"] = HOSTILE

    page = render_engineering(backbone, None, identity=[], run=run)

    section = _provenance(page)
    assert "<img" not in section and "</script>" not in section
    assert section.count("&lt;img src=x onerror=alert(1)&gt;") >= 8
    kit.check_offline(page)


def test_the_engineering_tiles_state_their_units_in_the_singular_for_one(
    tmp_path: Path,
) -> None:
    from asago_orch.reporting.views.validation import validation_summary

    backbone = _tree(tmp_path / "run-1")
    one_harm = dataclasses.replace(backbone, harms=backbone.harms[:1])
    results = _results({"SCN-001": "not_detected"}, twin={"SCN-001": "twin_only"})

    page = render_engineering(one_harm, None, identity=[], run=None)
    checks = validation_summary(results, None)

    assert re.search(
        r'data-metric="funnels.harms".*?<span class="u"> harm</span>', page, re.S
    )
    assert re.search(
        r'data-metric="validation.executed".*?<span class="u"> scenario</span>',
        checks,
        re.S,
    )
    assert re.search(
        r'data-metric="validation.discriminating".*?<span class="u"> test</span>',
        checks,
        re.S,
    )
