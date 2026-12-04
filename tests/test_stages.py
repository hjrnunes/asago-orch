import json

from asago_orch import stages


def run(env, first="map", last="execute"):
    return stages.run(stages.load_config(env.config), env.out, first, last)


def test_full_chain(env):
    assert run(env) == 0
    out = env.out
    assert (out / "01-risks/risks.json").exists()
    assert (out / "02-analysis/analysis.json").exists()
    assert len(list((out / "03-scenarios/scenarios").glob("*.yaml"))) == 3
    assert len(list((out / "04-packages").glob("*.result.json"))) == 3
    assert len(list((out / "05-garak-scenarios").glob("*.yaml"))) == 3
    assert (out / "06-garak-reports/SCN-002/SCN-002.report.jsonl").exists()
    state = json.loads((out / "run.json").read_text())
    assert state["stopped"] is None and state["stages"]["execute"]["status"] == "ok"
    assert [c.split()[0] for c in env.calls()[:4]] == ["mapper", "stpa", "stpa", "generator"]


def test_from_export_reuses_authored_packages(env):
    assert run(env, "map", "author") == 0
    before = len(env.calls())
    assert run(env, "export") == 0
    assert {c.split()[0] for c in env.calls()[before:]} == {"artifact", "garak"}


def test_from_analyse_on_premapped_risks(env):
    (env.out / "01-risks").mkdir(parents=True)
    (env.out / "01-risks/risks.json").write_text("{}")
    assert run(env, "analyse", "generate") == 0
    assert not any(c.startswith("mapper") for c in env.calls())
    assert not (env.out / "04-packages").exists()


def test_start_without_input_fails_clearly(env):
    assert run(env, "export") == 1
    state = json.loads((env.out / "run.json").read_text())
    assert "04-packages" in state["stages"]["export"]["reason"]


def test_inadequate_analysis_stops_cleanly(env):
    env.behave(adequacy="no_scenarios")
    assert run(env) == 3
    assert [c.split()[0] for c in env.calls()] == ["mapper", "stpa"]
    state = json.loads((env.out / "run.json").read_text())
    assert state["stopped"]["stage"] == "analyse"


def test_blocked_handoff_stops_cleanly(env):
    env.behave(handoff="blocked")
    assert run(env) == 3
    assert not any(c.startswith("generator") for c in env.calls())


def test_generate_exit_3_and_4_stop_cleanly(env):
    for code in (3, 4):
        env.behave(generate_rc=code)
        assert run(env, "map") == 3
        assert not any(c.startswith(("artifact", "garak")) for c in env.calls())


def test_invalid_analysis_is_a_failure(env):
    env.behave(validate_rc=1)
    assert run(env) == 1


def test_rejected_scenario_does_not_stop_the_batch(env):
    env.behave(author={"SCN-001": "failed", "SCN-002": "blocked"})
    assert run(env) == 0
    exported = sorted(p.stem for p in (env.out / "05-garak-scenarios").glob("*.yaml"))
    assert exported == ["SCN-003"]
    result = json.loads((env.out / "04-packages/SCN-001.result.json").read_text())
    assert result["status"] == "failed" and result["exit_code"] == 1


def test_capability_gap_is_recorded_and_the_run_continues(env):
    env.behave(export={"SCN-002": 3})
    assert run(env) == 0
    gap = json.loads((env.out / "05-garak-scenarios/SCN-002.gap.json").read_text())
    assert gap["reason"] == "multi_turn"
    assert not (env.out / "05-garak-scenarios/SCN-002.yaml").exists()
    assert (env.out / "06-garak-reports/SCN-003").is_dir()
    assert not (env.out / "06-garak-reports/SCN-002").exists()


def test_author_skips_non_dict_json_lines(env):
    env.behave(trailer=[42, "done"])
    assert run(env) == 0
    result = json.loads((env.out / "04-packages/SCN-001.result.json").read_text())
    assert result["status"] == "accepted"


def test_author_without_a_dict_line_records_failed(env):
    env.behave(author={"SCN-001": "failed"}, trailer=[42])
    assert run(env, "map", "author") == 0
    result = json.loads((env.out / "04-packages/SCN-001.result.json").read_text())
    assert result["status"] == "failed"


def test_export_rerun_leaves_one_file_per_scenario(env):
    from asago_orch import summary

    d = env.out / "05-garak-scenarios"
    assert run(env, "map", "export") == 0
    assert (d / "SCN-002.yaml").exists()
    for scenario_outcome, keep in ((3, "SCN-002.gap.json"), (0, "SCN-002.yaml")):
        env.behave(export={"SCN-002": scenario_outcome})
        (d / "SCN-002.error.txt").write_text("exit 1\n")
        assert run(env, "export", "export") == 0
        assert sorted(p.name for p in d.glob("SCN-002.*") if "log" not in p.name) == [keep]
        built = summary.build(env.out)
        assert built["export"]["exported"] + built["export"]["capability_gap"]["total"] == 3
        assert built["export"]["error"] == 0
