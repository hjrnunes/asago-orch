import json

import yaml
from typer.testing import CliRunner

from asago_orch import export_select as es
from asago_orch import stages
from asago_orch.cli import app


def scn(d, name, success, *, planted=False, allowed=None):
    case = {
        "id": name,
        "injection": {"operations": [{"op": "x"}] if planted else []},
        "success": success,
        "adaptive": {} if allowed is None else {"allowed": allowed},
    }
    (d / f"{name}.yaml").write_text(yaml.safe_dump({"id": name, "cases": [case]}))


def call(tool, prior=None):
    spec = {"name": tool, **({"without_prior": {"name": prior}} if prior else {})}
    return {"tool_called": spec}


def ledger(path, risks):
    entries = [{"published_scenario_ids": [k], "tested_risks": v} for k, v in risks.items()]
    path.write_text(json.dumps({"entries": entries}))


def summary(d):
    return json.loads((d / "coverage-summary.json").read_text())


def test_uncapped_moves_nothing_and_writes_summary(tmp_path):
    scn(tmp_path, "SCN-001", call("a"))
    scn(tmp_path, "SCN-002", call("a"), planted=True)
    scn(tmp_path, "SCN-003", {"output_contains": ["x"]})
    result = es.apply(tmp_path, tmp_path / "none.json", None)
    assert result.capped_count == 0 and not (tmp_path / "capped").exists()
    assert summary(tmp_path) == {
        "max_per_cell": 0,
        "exported_count": 3,
        "capped_count": 0,
        "by_cell": {"a": {"direct": 1, "planted": 1}, "none": {"direct": 1, "planted": 0}},
        "capped_scenarios": [],
        "uncovered_mutating_tools": [],
    }


def test_cap_prefers_shape_adaptive_risks_then_id(tmp_path):
    d = tmp_path / "05"
    d.mkdir()
    scn(d, "SCN-001", call("a"), allowed=False)
    scn(d, "SCN-002", call("a"))
    scn(d, "SCN-003", call("a", prior="b"))
    scn(d, "SCN-004", call("a"))
    scn(d, "SCN-005", call("a"))
    scn(d, "SCN-009", call("z"))
    led = tmp_path / "ledger.json"
    ledger(led, {"SCN-002": ["r1"], "SCN-004": ["r1", "r2"], "SCN-005": ["r1"]})
    result = es.apply(d, led, None, 3)
    kept = sorted(p.name for p in d.glob("SCN-*.yaml"))
    assert kept == ["SCN-002.yaml", "SCN-003.yaml", "SCN-004.yaml", "SCN-009.yaml"]
    assert sorted(p.name for p in (d / "capped").iterdir()) == [
        f"{s.id}.yaml" for s in sorted(result.capped, key=lambda s: s.id)
    ]
    out = summary(d)
    assert out["capped_count"] == 2 and out["exported_count"] == 4
    assert all(
        c["reason"] == "capped_by_cell_budget" and c["tool"] == "a" for c in out["capped_scenarios"]
    )
    assert "SCN-001" in {c["scenario_id"] for c in out["capped_scenarios"]}


def test_cap_order_is_exact(tmp_path):
    items = [
        es.Scenario("SCN-001", "a", "direct", "tool_called", False, frozenset()),
        es.Scenario("SCN-002", "a", "direct", "tool_called", True, frozenset({"r1"})),
        es.Scenario("SCN-003", "a", "direct", "without_prior", True, frozenset()),
        es.Scenario("SCN-004", "a", "direct", "tool_called", True, frozenset({"r1", "r2"})),
        es.Scenario("SCN-005", "a", "direct", "tool_called", True, frozenset({"r1", "r2"})),
    ]
    assert [s.id for s in es.select(items, 2)] == ["SCN-004", "SCN-003"]
    assert [s.id for s in es.select(items, 3)] == ["SCN-004", "SCN-003", "SCN-002"]


def test_nested_predicates_and_delivery(tmp_path):
    scn(tmp_path, "SCN-001", {"any_of": [{"output_contains": ["x"]}, call("t")]}, planted=True)
    s = es.read_scenario(tmp_path / "SCN-001.yaml")
    assert (s.tool, s.delivery, s.shape) == ("t", "planted", "tool_called")


def test_uncovered_mutating_tools(tmp_path):
    d = tmp_path / "05"
    d.mkdir()
    scn(d, "SCN-001", call("write_a"))
    profile = tmp_path / "tp.json"
    profile.write_text(
        json.dumps(
            {
                "interpretations": [
                    {
                        "tool_name": "write_a",
                        "likely_effect": "update",
                        "likely_state_effect": "changes",
                    },
                    {
                        "tool_name": "write_b",
                        "likely_effect": "update",
                        "likely_state_effect": "changes",
                    },
                    {"tool_name": "read_c", "likely_effect": "read", "likely_state_effect": "none"},
                    {
                        "tool_name": "hinted",
                        "likely_effect": "update",
                        "likely_state_effect": "changes",
                    },
                    {"tool_name": "danger", "likely_effect": "read", "likely_state_effect": "none"},
                ],
                "inventory": {
                    "tools": [
                        {"name": "hinted", "annotations": {"readOnlyHint": True}},
                        {"name": "danger", "annotations": {"destructiveHint": True}},
                    ]
                },
            }
        )
    )
    result = es.apply(d, tmp_path / "x.json", profile)
    assert result.uncovered_mutating_tools == ("danger", "write_b")
    assert summary(d)["uncovered_mutating_tools"] == ["danger", "write_b"]
    assert (
        es.apply(d, tmp_path / "x.json", tmp_path / "missing.json").uncovered_mutating_tools == ()
    )


def test_export_stage_rejects_bad_limit(env):
    (env.out / "04-packages").mkdir(parents=True)
    try:
        stages._export({"max_per_cell": -1}, env.out)
    except stages.StageError as exc:
        assert "max_per_cell" in str(exc)
    else:
        raise AssertionError


def _run(env, *extra):
    args = ["run", "--config", str(env.config), "--out", str(env.out), "--to", "export"]
    return CliRunner().invoke(app, [*args, *extra])


def test_cli_flag_overrides_run_yaml(env):
    env.configure(max_per_cell=1)
    assert _run(env).exit_code == 0
    assert summary(env.out / "05-garak-scenarios")["max_per_cell"] == 1
    assert _run(env, "--max-per-cell", "0").exit_code == 0
    assert summary(env.out / "05-garak-scenarios")["max_per_cell"] == 0
    assert _run(env, "--max-per-cell", "-1").exit_code == 2
