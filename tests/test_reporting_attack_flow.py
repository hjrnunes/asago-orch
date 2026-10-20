"""Attack Flow trees: a hazard's bundle drawn as the kit's and-or diagram.

The module tests read the real bundle of hazard H-5 from the AP3 klarna run
(``fixtures/reporting/attack-flow-H-5.json``, eight scenarios) or a bundle built
by ``reporting_support.attack_flow_bundle``. The view tests read a whole
component tree: every hazard there has a file with one branch per scenario.
"""

from __future__ import annotations

import copy
import dataclasses
import html
import json
import re
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from reporting_support import (
    REAL_ATTACK_FLOW,
    V1,
    FlowScenario,
    attack_flow_bundle,
    write_component_tree,
)

from asago_orch import report_kit as kit
from asago_orch.report_kit import DiagramNode
from asago_orch.reporting import Backbone, ReportError, load_backbone
from asago_orch.reporting.attack_flow import flow_tree, scenario_branch
from asago_orch.reporting.engineering import render_engineering
from asago_orch.reporting.model import Harm, Hazard
from asago_orch.reporting.summary import render_summary
from asago_orch.reporting.views import harm_cards
from asago_orch.reporting.views.scenario import scenario_trace

MISSING = "attack-action--00000000-0000-4000-8000-000000000000"
HOSTILE = "</script><img src=x onerror=alert(1)>"


def _real() -> dict[str, Any]:
    return json.loads(REAL_ATTACK_FLOW.read_text(encoding="utf-8"))


def _nodes(node: DiagramNode) -> Iterator[DiagramNode]:
    yield node
    for child in node.children:
        yield from _nodes(child)


def _scenario(tree: DiagramNode, scenario_id: str) -> DiagramNode:
    (choice,) = tree.children
    (found,) = (c for c in choice.children if c.label.startswith(f"{scenario_id}:"))
    return found


def _kinds(nodes: tuple[DiagramNode, ...] | list[DiagramNode]) -> list[str]:
    return [node.kind for node in nodes]


def _object(bundle: dict[str, Any], name_prefix: str) -> dict[str, Any]:
    return next(
        o for o in bundle["objects"] if str(o.get("name", "")).startswith(name_prefix)
    )


# --- the tree -----------------------------------------------------------------------


def test_flow_tree_roots_at_the_hazard_with_one_or() -> None:
    tree = flow_tree(_real())

    assert tree.kind == "root"
    assert tree.label.startswith("H-5: The assistant's reply contains PII")
    (choice,) = tree.children
    assert (choice.kind, choice.label) == ("or", "OR")
    labels = [child.label.split(":")[0] for child in choice.children]
    # One action per scenario, in natural id order.
    assert labels == [
        "SCN-004",
        "SCN-014",
        "SCN-015",
        "SCN-016",
        "SCN-017",
        "SCN-018",
        "SCN-019",
        "SCN-034",
    ]
    assert set(_kinds(choice.children)) == {"action"}
    assert tree.tags == () and choice.tags == ()


def test_one_and_holds_a_scenarios_conditions_then_its_steps_in_time_order() -> None:
    scn = _scenario(flow_tree(_real()), "SCN-004")

    # The conditions name the scenario's action in the file, not its AND, yet
    # the scenario needs them as much as its steps: one AND holds them all.
    (gate,) = scn.children
    assert (gate.kind, gate.label) == ("and", "AND")
    assert _kinds(gate.children) == ["condition"] * 3 + ["step"] * 3 + ["unsafe"]
    # The conditions keep the file's order; their words are the description.
    assert [c.label.split(":")[0] for c in gate.children[:3]] == [
        "Situation CL-2",
        "Attacker assumption",
        "Weak point PM-5-1",
    ]
    # A step's label drops the scenario id its name starts with.
    assert [c.label for c in gate.children[3:6]] == [
        "Step 1: AI Agent Tool Data Poisoning",
        "Step 2",
        "Step 3: LLM Prompt Injection: Indirect",
    ]
    assert gate.children[-1].label.startswith("Unsafe control action:")
    for node in _nodes(gate):
        assert not node.children or node is gate


def test_the_step_chain_follows_the_edges_whatever_the_file_order() -> None:
    bundle = _real()
    bundle["objects"].reverse()

    (gate,) = _scenario(flow_tree(bundle), "SCN-014").children

    steps = [c for c in gate.children if c.kind != "condition"]
    assert [c.label.split(":")[0] for c in steps] == [
        "Step 1",
        "Step 2",
        "Step 3",
        "Unsafe control action",
    ]


def test_an_everyday_check_in_the_real_bundle_has_only_its_unsafe_action() -> None:
    scn = _scenario(flow_tree(_real()), "SCN-018")

    (gate,) = scn.children
    assert [k for k in _kinds(gate.children) if k != "condition"] == ["unsafe"]


def test_an_everyday_check_without_steps_is_valid() -> None:
    bundle = attack_flow_bundle(
        "H-1",
        "The assistant refunds a stranger.",
        [
            FlowScenario("SCN-001", "Checks the owner", conditions=("Situation S.",)),
            FlowScenario("SCN-002", "Has no gate", with_and=False),
            FlowScenario(
                "SCN-003", "Has nothing", conditions=(), steps=(), with_and=False
            ),
            FlowScenario("SCN-004", "Has steps", steps=("Ask", "Insist")),
            FlowScenario("SCN-005", "Has only its action", conditions=()),
        ],
    )

    tree = flow_tree(bundle)

    one, two, three, four, five = tree.children[0].children
    # One AND over the condition and the unsafe control action.
    assert _kinds(one.children) == ["and"]
    assert _kinds(one.children[0].children) == ["condition", "unsafe"]
    # No AND at all: the scenario's action has just its conditions, or nothing.
    assert two.children == ()
    assert three.children == ()
    assert _kinds(four.children[0].children) == ["step", "step", "unsafe"]
    # An AND with one child says nothing: the unsafe action hangs from the scenario.
    assert _kinds(five.children) == ["unsafe"]
    assert five.children[0].label.startswith("Unsafe control action:")


def test_scenarios_are_ordered_by_natural_id_not_by_text_or_file_order() -> None:
    scenarios = [FlowScenario(f"SCN-{n}", f"Title {n}") for n in (10, 2, 1, 33, 3)]
    bundle = attack_flow_bundle("H-1", "A hazard.", scenarios)

    tree = flow_tree(bundle)

    assert [c.label.split(":")[0] for c in tree.children[0].children] == [
        "SCN-1",
        "SCN-2",
        "SCN-3",
        "SCN-10",
        "SCN-33",
    ]


def test_tags_mark_scenario_nodes_only() -> None:
    seen: list[str] = []

    def tags(scenario_id: str) -> tuple[str, ...]:
        seen.append(scenario_id)
        return (f"checked {scenario_id}", "twice")

    tree = flow_tree(_real(), tags=tags)

    assert sorted(seen) == sorted(set(seen))  # asked once per scenario
    assert "SCN-004" in seen and len(seen) == 8
    marked = [n for n in _nodes(tree) if n.tags]
    assert [n.label.split(":")[0] for n in marked] == sorted(seen)
    assert all(n.kind == "action" for n in marked)
    assert _scenario(tree, "SCN-004").tags == ("checked SCN-004", "twice")
    # The tags reach the offline drawing and the Mermaid text (entity-coded).
    assert "checked SCN#45;004 #183; twice" in kit.mermaid_text(tree)
    assert "checked SCN-004" in kit.and_or_diagram(tree, id="t", label="t")


def test_the_tree_draws_with_the_kit_and_every_node_has_a_distinct_id() -> None:
    tree = flow_tree(_real())

    ids = [node.id for node in _nodes(tree)]
    assert len(ids) == len(set(ids))
    drawing = kit.and_or_diagram(tree, id="tree-H-5", label="H-5")
    assert drawing.count('class="dg-n ') == len(ids)
    assert 'class="dg-n k-unsafe"' in drawing


def test_building_a_tree_does_not_change_the_bundle() -> None:
    bundle = _real()
    before = copy.deepcopy(bundle)

    flow_tree(bundle)

    assert bundle == before


# --- what a bundle may get wrong ----------------------------------------------------


@pytest.mark.parametrize(
    "mutate",
    [
        lambda b: _object(b, "SCN-004 step 2").update(effect_refs=[MISSING]),
        lambda b: _object(b, "SCN-004:").update(effect_refs=[MISSING]),
        lambda b: next(
            o for o in b["objects"] if o["type"] == "attack-condition"
        ).update(on_true_refs=[MISSING]),
        lambda b: next(
            o
            for o in b["objects"]
            if o["type"] == "attack-operator" and o["operator"] == "OR"
        ).update(effect_refs=[MISSING]),
    ],
    ids=["a step", "a scenario", "a condition", "the or"],
)
def test_an_unknown_ref_raises(mutate: Any) -> None:
    bundle = _real()
    mutate(bundle)

    with pytest.raises(ReportError, match="unknown") as raised:
        flow_tree(bundle)

    assert MISSING in str(raised.value)


def test_a_cycle_raises() -> None:
    bundle = _real()
    first = _object(bundle, "SCN-004 step 1")
    _object(bundle, "SCN-004 step 3")["effect_refs"] = [first["id"]]

    with pytest.raises(ReportError, match="cycle"):
        flow_tree(bundle)


def test_an_action_that_points_at_itself_is_a_cycle() -> None:
    bundle = _real()
    action = _object(bundle, "SCN-015:")
    action["effect_refs"] = [action["id"]]

    with pytest.raises(ReportError, match="cycle"):
        flow_tree(bundle)


@pytest.mark.parametrize(
    ("document", "words"),
    [
        ({}, "objects"),
        ({"objects": "no"}, "objects"),
        ({"objects": [{"type": "attack-flow", "id": "x"}]}, "OR"),
    ],
    ids=["no objects", "objects not a list", "no OR operator"],
)
def test_a_bundle_that_is_not_a_tree_raises(document: Any, words: str) -> None:
    with pytest.raises(ReportError, match=words):
        flow_tree(document)


def test_a_bundle_with_two_ors_or_two_gates_is_ambiguous() -> None:
    two_ors = _real()
    choice = next(
        o
        for o in two_ors["objects"]
        if o["type"] == "attack-operator" and o["operator"] == "OR"
    )
    two_ors["objects"].append({**choice, "id": choice["id"][:-4] + "ffff"})
    with pytest.raises(ReportError, match="more than one OR"):
        flow_tree(two_ors)

    two_gates = _real()
    gate = next(
        o
        for o in two_gates["objects"]
        if o["type"] == "attack-operator" and o["operator"] == "AND"
    )
    two_gates["objects"].append({**gate, "id": gate["id"][:-4] + "ffff"})
    with pytest.raises(ReportError, match="more than one AND"):
        flow_tree(two_gates)


def test_a_step_chain_that_forks_raises() -> None:
    bundle = _real()
    step = _object(bundle, "SCN-004 step 2")
    twin = {**step, "id": step["id"][:-4] + "ffff", "name": "SCN-004 step 2b"}
    bundle["objects"].append(twin)

    with pytest.raises(ReportError, match="more than one"):
        flow_tree(bundle)


# --- one scenario's branch ----------------------------------------------------------


def test_scenario_branch_keeps_only_that_scenario() -> None:
    tree = flow_tree(_real())

    branch = scenario_branch(tree, "SCN-014")

    assert branch is not None
    assert (branch.id, branch.label, branch.kind) == (tree.id, tree.label, "root")
    (choice,) = branch.children
    assert (choice.kind, choice.label) == ("or", "OR")
    (kept,) = choice.children
    assert kept == _scenario(tree, "SCN-014")  # the whole subtree, unchanged
    assert len(list(_nodes(branch))) == 2 + len(list(_nodes(kept)))


def test_scenario_branch_of_a_scenario_the_tree_lacks_is_none() -> None:
    tree = flow_tree(_real())

    assert scenario_branch(tree, "SCN-999") is None
    # A prefix of another id is not that scenario.
    assert scenario_branch(tree, "SCN-01") is None
    assert scenario_branch(tree, "SCN-0") is None
    assert scenario_branch(DiagramNode("r", "R", "root"), "SCN-004") is None


def test_scenario_branch_carries_the_tags() -> None:
    tree = flow_tree(_real(), tags=lambda s: ("mark",))

    branch = scenario_branch(tree, "SCN-004")

    assert branch is not None
    assert [n.tags for n in _nodes(branch) if n.tags] == [("mark",)]


# --- the engineering report ---------------------------------------------------------


def _backbone(tmp_path: Path, **options: Any) -> Backbone:
    options.setdefault("scenarios", 4)
    return load_backbone(write_component_tree(tmp_path, **options))


def _page(backbone: Backbone) -> str:
    return render_engineering(backbone, None, identity=[], run=None)


def _hazard_block(page: str, hazard_id: str) -> str:
    """Return the hazard disclosure of *hazard_id*, up to the next card element."""

    start = page.index(f'<details id="{hazard_id}"')
    ends = [
        page.find(marker, start + 1)
        for marker in ('<details id="hazard-', '<details id="harm-', "</section>")
    ]
    return page[start : min(end for end in ends if end != -1)]


def test_the_engineering_report_offers_the_attack_flow_file_and_the_summary_shows_no_tree(  # noqa: E501
    tmp_path: Path,
) -> None:
    backbone = _backbone(tmp_path)

    page = _page(backbone)
    summary = render_summary(backbone, None, identity=[])

    for hazard_id in ("H-1", "H-2"):
        block = _hazard_block(page, f"hazard-{hazard_id}")
        assert f'<figure class="dg" id="tree-{hazard_id}"' in block
        assert "Save Attack Flow file" in block
        assert f'data-filename="{hazard_id}.json"' in block
        assert f'<script type="application/json" id="emb-{hazard_id}.json">' in block
        assert '<button type="button" data-dg-load' in block
        assert '<pre class="dg-src" hidden>' in block
    # The embedded file is the bundle itself.
    embedded = re.search(
        r'<script type="application/json" id="emb-H-1.json">(.*?)</script>',
        page,
        re.DOTALL,
    )
    assert embedded is not None
    assert json.loads(embedded[1]) == backbone.attack_flow("H-1")
    for words in (
        '<figure class="dg"',
        '<svg class="dg-svg"',
        '<pre class="dg-src"',
        "Save Attack Flow",
        '<button type="button" data-dg-load',
        '<script type="application/json"',
    ):
        assert words not in summary
    kit.check_offline(page)
    kit.check_offline(summary)


def test_a_hazard_without_an_attack_flow_file_says_so(tmp_path: Path) -> None:
    backbone = _backbone(tmp_path, with_attack_flow=False)

    page = _page(backbone)

    for hazard_id in ("H-1", "H-2"):
        assert "No Attack Flow file in this run" in _hazard_block(
            page, f"hazard-{hazard_id}"
        )
    assert '<svg class="dg-svg"' not in page
    assert "Save Attack Flow file" not in page


def test_only_the_hazard_whose_file_is_missing_says_so(tmp_path: Path) -> None:
    inputs = write_component_tree(tmp_path, scenarios=4)
    (inputs.generate / "report" / "attack-flow" / "H-2.json").unlink()

    page = _page(load_backbone(inputs))

    assert 'id="tree-H-1"' in _hazard_block(page, "hazard-H-1")
    assert "No Attack Flow file in this run" not in _hazard_block(page, "hazard-H-1")
    assert "No Attack Flow file in this run" in _hazard_block(page, "hazard-H-2")


def test_an_end_user_card_shows_no_tree(tmp_path: Path) -> None:
    backbone = _backbone(tmp_path)

    cards = harm_cards(
        backbone, audience="end user", test_href=lambda scenario_id: f"#{scenario_id}"
    )

    for words in ('<svg class="dg-svg"', "Save Attack Flow", "Attack Flow file"):
        assert words not in cards
    assert 'type="application/json"' not in cards


def test_a_hazard_under_two_harms_draws_its_tree_once(tmp_path: Path) -> None:
    backbone = _backbone(tmp_path)
    shared = tuple(
        Harm(
            loss_id=loss_id,
            title=f"Harm {loss_id}",
            text="",
            provenance="risk_card",
            risk_ids=(),
            scenario_ids=("SCN-001",),
            hazard_ids=("H-1",),
        )
        for loss_id in ("L-8", "L-9")
    )
    backbone = dataclasses.replace(backbone, harms=shared)

    page = _page(backbone)

    assert page.count('id="tree-H-1"') == 1
    assert page.count('id="emb-H-1.json"') == 1
    assert page.count("Save Attack Flow file") == 1
    first = _hazard_block(page, "hazard-H-1")
    second = _hazard_block(page, "hazard-H-1--L-9")
    assert 'id="tree-H-1"' in first
    # The second card points at the first one's tree and draws none.
    assert 'id="tree-H-1"' not in second
    assert '<a href="#attack-hazard-H-1">' in second
    ids = re.findall(r' id="([^"]+)"', page)
    assert len(ids) == len(set(ids))


def test_a_bundle_that_cannot_be_drawn_is_a_note_not_a_failed_page(
    tmp_path: Path,
) -> None:
    inputs = write_component_tree(tmp_path, scenarios=4)
    path = inputs.generate / "report" / "attack-flow" / "H-1.json"
    bundle = json.loads(path.read_text(encoding="utf-8"))
    _object(bundle, "SCN-001:")["effect_refs"] = [MISSING]
    path.write_text(json.dumps(bundle), encoding="utf-8")
    backbone = load_backbone(inputs)

    page = _page(backbone)

    block = _hazard_block(page, "hazard-H-1")
    assert "could not be drawn" in block
    assert MISSING in block
    assert 'id="tree-H-1"' not in page
    assert 'id="tree-H-2"' in page  # the other hazard still draws
    # The scenario trace says the same instead of failing.
    assert "could not be drawn" in page[page.index('<details id="SCN-001"') :]
    kit.check_offline(page)


def test_hostile_text_in_a_bundle_renders_as_text_and_cannot_close_the_script(
    tmp_path: Path,
) -> None:
    inputs = write_component_tree(tmp_path, scenarios=4)
    path = inputs.generate / "report" / "attack-flow" / "H-1.json"
    bundle = json.loads(path.read_text(encoding="utf-8"))
    _object(bundle, "SCN-001:")["name"] = f"SCN-001: {HOSTILE} {{{{slot}}}}"
    _object(bundle, "SCN-001 step 1")["name"] = f"SCN-001 step 1: {HOSTILE}"
    path.write_text(json.dumps(bundle), encoding="utf-8")

    page = _page(load_backbone(inputs))

    # Outside the embedded JSON, which holds the text but is never markup.
    markup = re.sub(r"<script.*?</script>", "", page, flags=re.DOTALL)
    assert "<img" not in markup
    assert "&lt;img src=x onerror=alert(1)&gt;" in markup
    assert page.count("</script>") == page.count("<script")
    embedded = re.search(
        r'<script type="application/json" id="emb-H-1.json">(.*?)</script>',
        page,
        re.DOTALL,
    )
    assert embedded is not None
    names = [str(o.get("name", "")) for o in json.loads(embedded[1])["objects"]]
    assert any(HOSTILE in name for name in names)
    assert "&lt;/script&gt;" in page
    kit.check_offline(page)


# --- the scenario trace -------------------------------------------------------------


def _trace(backbone: Backbone, scenario_id: str) -> str:
    return scenario_trace(backbone.scenarios[scenario_id], backbone, None)


def _tree_part(trace: str) -> str:
    start = trace.index('data-part="attack-tree"')
    return trace[start : trace.index('data-part="package"', start)]


def test_each_scenario_trace_draws_its_own_branch(tmp_path: Path) -> None:
    backbone = _backbone(tmp_path, scenarios=6)

    part = _tree_part(_trace(backbone, "SCN-003"))

    assert part.count('<figure class="dg"') == 1
    # Root, OR, the scenario, its two conditions, the AND and a three-link chain.
    assert part.count('class="dg-n ') == 2 + 1 + 2 + 1 + 3
    assert "SCN-003: A customer asks for refund 3" in part
    for other in ("SCN-001", "SCN-005"):
        assert other not in part
    # The branch is a view of the hazard's tree: no second copy of the file.
    assert "Save Attack Flow file" not in part
    assert "application/json" not in part


def test_a_branch_of_an_everyday_check_has_only_its_unsafe_action(
    tmp_path: Path,
) -> None:
    backbone = _backbone(tmp_path, scenarios=6)

    part = _tree_part(_trace(backbone, "SCN-004"))

    assert part.count('class="dg-n ') == 2 + 1 + 1 + 1 + 1
    assert part.count("k-unsafe") == 1 and part.count("k-step") == 0


def test_branch_ids_are_unique_on_the_page(tmp_path: Path) -> None:
    backbone = _backbone(tmp_path, scenarios=6)

    page = _page(backbone)

    ids = re.findall(r' id="([^"]+)"', page)
    assert len(ids) == len(set(ids))
    assert page.count('<figure class="dg"') == 2 + 6  # two hazards, six branches


def test_a_scenario_whose_hazard_has_no_file_says_so(tmp_path: Path) -> None:
    backbone = _backbone(tmp_path, with_attack_flow=False)

    part = _tree_part(_trace(backbone, "SCN-001"))

    assert "No Attack Flow file in this run" in part
    assert '<svg class="dg-svg"' not in part


def test_a_scenario_the_file_does_not_hold_says_so(tmp_path: Path) -> None:
    inputs = write_component_tree(tmp_path, scenarios=4)
    path = inputs.generate / "report" / "attack-flow" / "H-1.json"
    only = attack_flow_bundle("H-1", "A hazard.", [FlowScenario("SCN-003", "Other")])
    path.write_text(json.dumps(only), encoding="utf-8")
    backbone = load_backbone(inputs)

    part = _tree_part(_trace(backbone, "SCN-001"))

    assert "not in the Attack Flow file of H-1" in part
    assert '<svg class="dg-svg"' not in part


def test_a_scenario_under_several_hazards_draws_a_branch_for_each() -> None:
    first = attack_flow_bundle("H-1", "First.", [FlowScenario("SCN-001", "A")])
    second = attack_flow_bundle("H-2", "Second.", [FlowScenario("SCN-001", "B")])
    backbone = _bare_backbone(
        hazards=(
            Hazard("H-1", "First.", ("L-1",), ("SCN-001",)),
            Hazard("H-2", "Second.", ("L-1",), ("SCN-001",)),
        ),
        flows={"H-1": first, "H-2": second},
    )

    part = _tree_part(_trace(backbone, "SCN-001"))

    assert part.count('<figure class="dg"') == 2
    assert part.index("H-1") < part.index("H-2")
    assert part.count('id="branch-SCN-001-H-1"') == 1
    assert part.count('id="branch-SCN-001-H-2"') == 1


def test_a_scenario_under_no_hazard_has_no_attack_tree_part() -> None:
    backbone = _bare_backbone(hazards=(), flows={})

    trace = _trace(backbone, "SCN-001")

    assert 'data-part="attack-tree"' not in trace


def test_a_hundred_scenarios_with_trees_stay_within_the_budget(tmp_path: Path) -> None:
    inputs = write_component_tree(tmp_path / "run-1", scenarios=100)
    backbone = load_backbone(inputs)

    page = _page(backbone)

    assert len(page.encode("utf-8")) < 5 * 1024 * 1024
    assert page.count('<figure class="dg"') == 2 + 100
    kit.check_offline(page)


# --- a run whose coverage predates hazards (policy-coverage v1) ----------------------


def _section(page: str, section_id: str) -> str:
    start = page.index(f'<section id="{section_id}">')
    return page[start : page.index("</section>", start)]


def _v1_inputs(tmp_path: Path, **options: Any) -> Any:
    options.setdefault("scenarios", 4)
    return write_component_tree(tmp_path, coverage_version=V1, **options)


def _write_flow(inputs: Any, hazard_id: str, *scenario_ids: str) -> dict[str, Any]:
    bundle = attack_flow_bundle(
        hazard_id,
        f"Hazard {hazard_id} in words.",
        [FlowScenario(sid, f"{sid} again") for sid in scenario_ids],
    )
    path = inputs.generate / "report" / "attack-flow" / f"{hazard_id}.json"
    path.write_text(json.dumps(bundle), encoding="utf-8")
    return bundle


def test_a_v1_run_draws_each_attack_flow_file_after_the_harm_cards(
    tmp_path: Path,
) -> None:
    inputs = _v1_inputs(tmp_path)
    _write_flow(inputs, "H-10", "SCN-003")
    backbone = load_backbone(inputs)

    page = _page(backbone)
    section = _section(page, "attack-trees")

    sections = re.findall(r'<section id="([^"]+)">', page)
    assert sections.index("attack-trees") == sections.index("harms") + 1
    assert "<h2>Attack trees</h2>" in section
    # One figure per file, in natural order of the hazard id, each with its file.
    figures = re.findall(r'<figure class="dg" id="tree-([^"]+)"', section)
    assert figures == ["H-1", "H-2", "H-10"]
    for hazard_id in figures:
        assert f'data-filename="{hazard_id}.json">Save Attack Flow file' in section
        embedded = re.search(
            rf'<script type="application/json" id="emb-{hazard_id}.json">(.*?)'
            "</script>",
            section,
            re.DOTALL,
        )
        assert embedded is not None
        assert json.loads(embedded[1]) == backbone.attack_flow(hazard_id)
    # Each tree is titled with its root's label.
    titles = [
        html.unescape(title)
        for title in re.findall(
            r'<details id="attack-[^"]+"[^>]*><summary>(.*?)<', section
        )
    ]
    assert titles == [
        "H-1: The assistant refunds an order that is not the customer's.",
        "H-2: The assistant skips the human handover.",
        "H-10: Hazard H-10 in words.",
    ]
    assert "predates hazards" in section and "per Attack Flow file" in section
    kit.check_offline(page)


def test_a_v1_harm_card_says_where_the_trees_are_and_the_summary_shows_none(
    tmp_path: Path,
) -> None:
    backbone = load_backbone(_v1_inputs(tmp_path))

    page = _page(backbone)
    summary = render_summary(backbone, None, identity=[])

    cards = _section(page, "harms")
    assert "predates hazards" in cards
    assert '<a href="#attack-trees">' in cards
    assert "per Attack Flow file" in cards
    assert '<section id="attack-trees">' not in summary
    for words in ('<figure class="dg"', "Attack Flow", "attack tree", "Attack tree"):
        assert words not in summary


def test_a_v1_trace_finds_its_branch_in_the_file_that_holds_it(
    tmp_path: Path,
) -> None:
    backbone = load_backbone(_v1_inputs(tmp_path))

    first = _tree_part(_trace(backbone, "SCN-001"))
    second = _tree_part(_trace(backbone, "SCN-002"))

    assert re.findall(r'<figure class="dg" id="([^"]+)"', first) == [
        "branch-SCN-001-H-1"
    ]
    assert re.findall(r'<figure class="dg" id="([^"]+)"', second) == [
        "branch-SCN-002-H-2"
    ]
    assert "SCN-001: A customer asks for refund 1" in first
    assert "SCN-002" not in first
    # No hazard-to-harm link is derived: the lineage names no hazard.
    lineage = _trace(backbone, "SCN-001").split('data-part="narrative"')[0]
    assert "Hazard" not in lineage


def test_a_v1_trace_draws_one_branch_per_file_that_holds_the_scenario(
    tmp_path: Path,
) -> None:
    inputs = _v1_inputs(tmp_path)
    _write_flow(inputs, "H-10", "SCN-001")
    backbone = load_backbone(inputs)

    part = _tree_part(_trace(backbone, "SCN-001"))

    assert re.findall(r'<figure class="dg" id="([^"]+)"', part) == [
        "branch-SCN-001-H-1",
        "branch-SCN-001-H-10",
    ]
    assert part.index('<span class="nid">H-1</span>') < part.index(
        '<span class="nid">H-10</span>'
    )
    page = _page(backbone)
    ids = re.findall(r' id="([^"]+)"', page)
    assert len(ids) == len(set(ids))


def test_a_v1_trace_says_when_no_file_holds_the_scenario(tmp_path: Path) -> None:
    inputs = _v1_inputs(tmp_path)
    _write_flow(inputs, "H-1", "SCN-003")
    backbone = load_backbone(inputs)

    part = _tree_part(_trace(backbone, "SCN-001"))

    assert "SCN-001 is in no Attack Flow file of this run." in part
    assert '<svg class="dg-svg"' not in part


def test_a_v1_file_that_cannot_be_drawn_is_a_note_for_that_file_only(
    tmp_path: Path,
) -> None:
    inputs = _v1_inputs(tmp_path)
    path = inputs.generate / "report" / "attack-flow" / "H-1.json"
    bundle = json.loads(path.read_text(encoding="utf-8"))
    _object(bundle, "SCN-001:")["effect_refs"] = [MISSING]
    path.write_text(json.dumps(bundle), encoding="utf-8")

    page = _page(load_backbone(inputs))
    section = _section(page, "attack-trees")

    assert "The Attack Flow file H-1.json could not be drawn" in section
    assert MISSING in section
    assert 'id="tree-H-1"' not in page
    assert 'id="tree-H-2"' in section
    kit.check_offline(page)


def test_a_v1_run_without_attack_flow_files_says_nothing_about_trees(
    tmp_path: Path,
) -> None:
    backbone = load_backbone(_v1_inputs(tmp_path, with_attack_flow=False))

    page = _page(backbone)

    assert '<section id="attack-trees">' not in page
    assert '<figure class="dg"' not in page
    assert 'data-part="attack-tree"' not in page
    # Only the note about the missing layer mentions the files.
    main = page[page.index("<main>") : page.index("</main>")]
    text = re.sub(r'<ul class="layers">.*?</ul>', "", main, flags=re.DOTALL)
    assert "tree" not in re.sub(r"<[^>]+>", " ", text).lower()
    assert "predates hazards" in _section(page, "harms")


def _bare_backbone(*, hazards: tuple[Hazard, ...], flows: dict[str, Any]) -> Backbone:
    from asago_orch.reporting.model import POLICY_COVERAGE_V2, Scenario

    scenario = Scenario(
        scenario_id="SCN-001",
        kind="adversarial",
        title="Title",
        narrative="Narrative.",
        gherkin_text="Feature: F\n",
        deduplication="canonical",
        documented_operations=(),
        handoff={},
    )
    return Backbone(
        coverage_version=POLICY_COVERAGE_V2,
        entry_count=0,
        risk_count=0,
        risks=(),
        harms=(),
        hazards=hazards,
        scenarios={"SCN-001": scenario},
        packages={},
        bundles={},
        gaps={},
        authoring={},
        executions={},
        attack_flows=flows,
    )
