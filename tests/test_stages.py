import json
import os
import re
import shutil
import sys
import time

import pytest
import yaml

from asago_orch import proc, stages
from asago_orch import summary as summary_module


def run(env, first="map", last="report"):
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
    report = state["stages"]["report"]
    assert report.pop("started_at") <= report.pop("finished_at")
    assert report == {"status": "ok", "html": "report.html", "markdown": "report.md"}
    assert (out / "07-report/report.log").exists()
    assert [c.split()[0] for c in env.calls()[:4]] == ["mapper", "stpa", "stpa", "generator"]


def test_from_export_reuses_authored_packages(env):
    assert run(env, "map", "author") == 0
    before = len(env.calls())
    assert run(env, "export") == 0
    assert {c.split()[0] for c in env.calls()[before:]} == {"artifact", "garak", "report"}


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


def _report_args(env):
    return json.loads((env.out / "07-report/args.json").read_text())


def test_report_refreshes_summary_before_the_tool_runs(env):
    assert run(env) == 0
    assert _report_args(env)["summary_present"] is True
    argv = _report_args(env)["argv"]
    assert argv[:4] == ["--run-dir", str(env.out), "--out-dir", str(env.out / "07-report")]
    assert "--target-name" not in argv


def test_report_alone_rerenders_without_touching_earlier_stages(env):
    assert run(env) == 0
    before = len(env.calls())
    assert run(env, "report", "report") == 0
    assert [c.split()[0] for c in env.calls()[before:]] == ["report"]


def test_report_forwards_target_name_and_extra_args(env):
    cfg = yaml.safe_load(env.config.read_text())
    cfg["report"] = {"target_name": "Demo Agent"}
    cfg["args"] = {"report": ["--lang", "en"]}
    env.config.write_text(yaml.safe_dump(cfg))
    assert run(env, "report", "report") == 0
    argv = _report_args(env)["argv"]
    assert argv[-4:] == ["--target-name", "Demo Agent", "--lang", "en"]


def test_top_level_target_name_wins_and_commands_report_is_overridable(env):
    cfg = yaml.safe_load(env.config.read_text())
    cfg["target_name"] = "Top"
    cfg["report"] = {"target_name": "Nested"}
    env.config.write_text(yaml.safe_dump(cfg))
    assert run(env, "report", "report") == 0
    assert _report_args(env)["argv"][-2:] == ["--target-name", "Top"]
    cfg["commands"]["report"] = [sys.executable, "-c", "raise SystemExit(5)"]
    env.config.write_text(yaml.safe_dump(cfg))
    assert run(env, "report", "report") == 1


def test_report_failure_is_recorded_as_a_stage_failure(env):
    env.behave(report_rc=2)
    assert run(env) == 1
    state = json.loads((env.out / "run.json").read_text())
    assert state["stopped"]["stage"] == "report"
    assert state["stages"]["report"]["status"] == "failed"
    assert "exit 2" in state["stages"]["report"]["reason"]


def test_refusal_stops_before_report_and_report_can_still_be_rendered(env):
    env.behave(adequacy="no_scenarios")
    assert run(env) == 3
    assert "report" not in json.loads((env.out / "run.json").read_text())["stages"]
    assert not (env.out / "07-report").exists()
    env.behave()
    assert run(env, "report", "report") == 0
    assert (env.out / "07-report/report.html").exists()


def test_analytical_only_handoff_is_skipped_without_calling_the_consumer(env):
    env.behave(
        disposition={"SCN-001": "analytical_only"},
        condition_status={"SCN-001": {"status": "not_executable"}},
    )
    assert run(env, "map", "author") == 0
    result = json.loads((env.out / "04-packages/SCN-001.result.json").read_text())
    assert result == {
        "status": "skipped",
        "reason": "analytical_only",
        "package": None,
        "review_status": None,
    }
    assert sum(c.startswith("artifact") for c in env.calls()) == 2
    state = json.loads((env.out / "run.json").read_text())
    assert state["stages"]["author"]["outcomes"] == {"skipped": 1, "accepted": 2}
    summary = summary_module.build(env.out)
    assert summary["authoring"] == {"accepted": 2, "skipped": 1}
    assert "authoring skipped | 1" in summary_module.render(summary)


def test_duplicate_handoff_is_skipped_without_calling_the_consumer(env):
    env.behave(deduplication={"SCN-003": {"status": "duplicate", "duplicate_of": " SCN-002 "}})
    assert run(env, "map", "author") == 0
    result = json.loads((env.out / "04-packages/SCN-003.result.json").read_text())
    assert result == {
        "status": "skipped",
        "reason": "duplicate",
        "duplicate_of": "SCN-002",
        "package": None,
    }
    assert sum(c.startswith("artifact") for c in env.calls()) == 2
    assert not (env.out / "04-packages/SCN-003").exists()
    summary = summary_module.build(env.out)
    assert summary["authoring"] == {"accepted": 2, "skipped": 1}
    assert "authoring skipped | 1" in summary_module.render(summary)


def test_canonical_handoff_is_authored(env):
    env.behave(deduplication={"SCN-003": {"status": "canonical", "duplicate_of": "SCN-002"}})
    assert run(env, "map", "author") == 0
    result = json.loads((env.out / "04-packages/SCN-003.result.json").read_text())
    assert result["status"] == "accepted"
    assert sum(c.startswith("artifact") for c in env.calls()) == 3


def test_duplicate_takes_precedence_over_analytical_only(env):
    env.behave(
        disposition={"SCN-001": "analytical_only"},
        deduplication={"SCN-001": {"status": "duplicate", "duplicate_of": "SCN-002"}},
    )
    assert run(env, "map", "author") == 0
    result = json.loads((env.out / "04-packages/SCN-001.result.json").read_text())
    assert result["reason"] == "duplicate" and result["duplicate_of"] == "SCN-002"


@pytest.mark.parametrize(
    "dedup",
    [None, "duplicate", [], {"status": "duplicate"}, {"status": "duplicate", "duplicate_of": "  "},
     {"status": "duplicate", "duplicate_of": 17}, {"status": "canonical", "duplicate_of": "SCN-1"}],
)  # fmt: skip
def test_duplicate_of_ignores_malformed_deduplication(tmp_path, dedup):
    handoff = tmp_path / "SCN-009.yaml"
    handoff.write_text(yaml.safe_dump({"deduplication": dedup}))
    assert stages.duplicate_of(handoff) is None


def test_executable_reply_level_handoff_without_a_condition_is_authored(env):
    env.behave(
        disposition={"SCN-002": "executable"},
        condition_status={"SCN-002": {"status": "not_executable", "reason": "no_condition"}},
    )
    assert run(env, "map", "export") == 0
    assert not (env.out / "04-packages/SCN-002.result.json").read_text().count("skipped")
    assert (env.out / "05-garak-scenarios/SCN-002.yaml").exists()
    assert sum(c.startswith("artifact") for c in env.calls()) == 6  # 3 authored, 3 exported


def test_a_skipped_scenario_is_not_exported_or_executed(env):
    env.behave(disposition={"SCN-003": "analytical_only"})
    assert run(env) == 0
    assert not (env.out / "05-garak-scenarios/SCN-003.yaml").exists()
    assert not (env.out / "06-garak-reports/SCN-003").exists()
    assert summary_module.build(env.out)["authoring"] == {"accepted": 2, "skipped": 1}


def test_report_rerun_keeps_an_earlier_stop(env):
    env.behave(adequacy="no_scenarios")
    assert run(env) == 3
    assert run(env, "report", "report") == 0
    state = json.loads((env.out / "run.json").read_text())
    assert state["stopped"]["stage"] == "analyse"
    assert state["stages"]["analyse"]["status"] == "refused"
    assert state["stages"]["report"]["status"] == "ok"
    kept = json.loads((env.out / "summary.json").read_text())["stopped"]
    assert kept == state["stopped"]


def test_rerun_from_a_stopped_stage_clears_the_stop_in_both_files(env):
    env.behave(adequacy="no_scenarios")
    assert run(env) == 3
    env.behave()
    assert run(env, "analyse", "report") == 0
    assert json.loads((env.out / "run.json").read_text())["stopped"] is None
    assert json.loads((env.out / "summary.json").read_text())["stopped"] is None


def _flag(argv, name):
    return argv[argv.index(name) + 1] if name in argv else None


def test_target_profile_and_observations_reach_generate_and_author(env):
    env.configure(target_observations="obs.json")
    cfg = stages.load_config(env.config)
    assert cfg["target_observations"] == str(env.config.parent / "obs.json")
    assert stages.run(cfg, env.out, "map", "author") == 0
    (generate,) = env.argvs("generator")
    assert _flag(generate, "--target-profile") == cfg["target_profile"]
    assert _flag(generate, "--target-observations") == cfg["target_observations"]
    assert _flag(generate, "--runtime-contract") == cfg["runtime_contract"]
    authored = env.argvs("artifact")
    assert len(authored) == 3
    assert all(_flag(a, "--target-observations") == cfg["target_observations"] for a in authored)


def test_observations_flag_is_omitted_when_unset(env):
    assert run(env, "map", "author") == 0
    (generate,) = env.argvs("generator")
    assert "--target-observations" not in generate
    assert _flag(generate, "--target-profile") is not None
    assert all("--target-observations" not in a for a in env.argvs("artifact"))


def test_runtime_contract_is_omitted_from_generate_when_unset(env):
    env.configure(runtime_contract=None)
    assert run(env, "map", "generate") == 0
    (generate,) = env.argvs("generator")
    assert "--runtime-contract" not in generate


def _exports(env):
    return [a for a in env.argvs("artifact") if "export-scenario" in a]


def test_protected_data_is_resolved_and_forwarded_to_export(env):
    env.configure(protected_data="protected.json")
    cfg = stages.load_config(env.config)
    assert cfg["protected_data"] == str(env.config.parent / "protected.json")
    assert stages.run(cfg, env.out, "map", "export") == 0
    exports = _exports(env)
    assert len(exports) == 3
    assert all(_flag(a, "--protected-data") == cfg["protected_data"] for a in exports)


def test_absolute_protected_data_is_preserved(env, tmp_path):
    absolute = tmp_path / "elsewhere" / "protected.json"
    env.configure(protected_data=str(absolute))
    assert stages.load_config(env.config)["protected_data"] == str(absolute)


def test_protected_data_is_omitted_when_unset(env):
    assert stages.load_config(env.config).get("protected_data") is None
    assert run(env, "map", "export") == 0
    exports = _exports(env)
    assert len(exports) == 3
    assert all("--protected-data" not in a for a in exports)


def test_blocked_result_carries_unresolved_requirements(env):
    plan = {
        "unresolved_requirements": [
            {"name": "order id", "reason": "no supplied record"},
            {"name": "refund terms", "reason": "x" * 400},
        ]
    }
    env.behave(author={"SCN-002": "blocked"}, blocked_plan=plan)
    assert run(env, "map", "author") == 0
    result = json.loads((env.out / "04-packages/SCN-002.result.json").read_text())
    assert result["status"] == "blocked"
    assert result["findings"].startswith("order id: no supplied record; refund terms: xxx")
    assert len(result["findings"]) < 600


def test_blocked_without_evidence_keeps_empty_findings(env):
    env.behave(author={"SCN-002": "blocked"})
    assert run(env, "map", "author") == 0
    result = json.loads((env.out / "04-packages/SCN-002.result.json").read_text())
    assert result["findings"] == ""


def _upto_export(env):
    assert run(env, last="export") == 0


def test_garak_without_reports_and_no_key_fails_fast(env, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    _upto_export(env)
    env.behave(garak={s: {"lines": None} for s in ("SCN-001", "SCN-002", "SCN-003")})
    assert run(env, first="execute", last="execute") == 1
    reason = json.loads((env.out / "run.json").read_text())["stages"]["execute"]["reason"]
    assert "OPENAI_API_KEY" in reason and "garak.log" in reason
    assert len(env.argvs("garak")) == 1


def test_garak_without_any_report_fails_naming_the_log(env, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "unused")
    _upto_export(env)
    env.behave(garak={s: {"lines": None} for s in ("SCN-001", "SCN-002", "SCN-003")})
    assert run(env, first="execute", last="execute") == 1
    reason = json.loads((env.out / "run.json").read_text())["stages"]["execute"]["reason"]
    assert "garak.log" in reason
    assert len(env.argvs("garak")) == 3


def test_mixed_garak_reports_still_complete_execute(env, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "unused")
    _upto_export(env)
    env.behave(garak={"SCN-001": {"lines": None}})
    assert run(env, first="execute", last="execute") == 0
    stage = json.loads((env.out / "run.json").read_text())["stages"]["execute"]
    assert stage["status"] == "ok" and set(stage["exit_codes"]) == {"SCN-001", "SCN-002", "SCN-003"}


def test_stage_is_running_on_disk_while_it_executes(env, monkeypatch):
    (env.out).mkdir(parents=True)
    (env.out / "run.json").write_text(
        json.dumps({"stages": {"map": {"status": "refused", "reason": "old"}}})
    )
    seen = {}

    def fake(cfg, out):
        seen.update(json.loads((out / "run.json").read_text())["stages"]["map"])
        return {}

    monkeypatch.setitem(stages.FUNCS, "map", fake)
    assert run(env, last="map") == 0
    assert seen["status"] == "running" and seen["started_at"] and "reason" not in seen


def test_finished_stages_keep_started_at_and_add_finished_at(env, monkeypatch):
    for exc, status in (
        (None, "ok"),
        (stages.Refused("no"), "refused"),
        (stages.StageError("x"), "failed"),
    ):

        def fake(cfg, out, exc=exc):
            if exc:
                raise exc
            return {}

        monkeypatch.setitem(stages.FUNCS, "map", fake)
        run(env, last="map")
        stage = json.loads((env.out / "run.json").read_text())["stages"]["map"]
        assert stage["status"] == status
        assert stage["started_at"] <= stage["finished_at"]


def _artifact_calls(env):
    return len(env.argvs("artifact"))


def _results(env):
    return {
        p.name.split(".")[0]: json.loads(p.read_text())["status"]
        for p in sorted((env.out / "04-packages").glob("*.result.json"))
    }


def test_author_runs_scenarios_concurrently(env, monkeypatch):
    monkeypatch.setenv("ASAGO_ORCH_AUTHOR_WORKERS", "3")
    env.behave(author_barrier=3)  # sequential authoring would time out and exit 9
    assert run(env, "map", "author") == 0
    assert _results(env) == {"SCN-001": "accepted", "SCN-002": "accepted", "SCN-003": "accepted"}
    assert len(list((env.out / "04-packages").glob("*.log"))) == 3
    state = json.loads((env.out / "run.json").read_text())
    assert state["stages"]["author"]["outcomes"] == {"accepted": 3}


def test_author_resume_skips_finished_and_reruns_the_rest(env):
    env.behave(author={"SCN-001": "failed", "SCN-002": "rejected"})
    assert run(env, "map", "author") == 0
    assert _artifact_calls(env) == 3
    env.behave(author={"SCN-002": "rejected"})
    assert run(env, "author", "author") == 0
    assert _artifact_calls(env) == 4  # only the failed SCN-001 again
    assert _results(env) == {"SCN-001": "accepted", "SCN-002": "rejected", "SCN-003": "accepted"}
    outcomes = json.loads((env.out / "run.json").read_text())["stages"]["author"]["outcomes"]
    assert outcomes == {"accepted": 2, "rejected": 1}
    shutil.rmtree(env.out / "04-packages/SCN-003")  # an accepted package that vanished
    assert run(env, "author", "author") == 0
    assert _artifact_calls(env) == 5
    assert (env.out / "04-packages/SCN-003/manifest.json").exists()


def test_author_force_reruns_everything(env, monkeypatch):
    assert run(env, "map", "author") == 0
    assert run(env, "author", "author") == 0
    assert _artifact_calls(env) == 3
    monkeypatch.setenv("ASAGO_ORCH_AUTHOR_FORCE", "1")
    shutil.rmtree(env.out / "04-packages/SCN-001")  # stub refuses to overwrite a package
    shutil.rmtree(env.out / "04-packages/SCN-002")
    shutil.rmtree(env.out / "04-packages/SCN-003")
    assert run(env, "author", "author") == 0
    assert _artifact_calls(env) == 6


def test_author_skipped_handoff_is_not_redone_on_resume(env):
    env.behave(disposition={"SCN-001": "analytical_only"})
    assert run(env, "map", "author") == 0
    assert run(env, "author", "author") == 0
    assert _artifact_calls(env) == 2
    outcomes = json.loads((env.out / "run.json").read_text())["stages"]["author"]["outcomes"]
    assert outcomes == {"skipped": 1, "accepted": 2}


def test_author_prints_one_aggregate_heartbeat(env, monkeypatch, capsys):
    monkeypatch.setenv("ASAGO_ORCH_AUTHOR_WORKERS", "3")
    monkeypatch.setenv("ASAGO_ORCH_HEARTBEAT_SECONDS", "0.1")
    env.behave(author_sleep=0.8)
    assert run(env, "map", "author") == 0
    err = capsys.readouterr().err
    assert re.search(r"\[orch\] stage=author \d/3 done \(\d running, \dm\d\ds elapsed\)", err)
    assert "still running" not in "\n".join(
        line for line in err.splitlines() if "stage=author" in line
    )


def test_author_interrupt_terminates_every_child(env, monkeypatch):
    monkeypatch.setenv("ASAGO_ORCH_AUTHOR_WORKERS", "3")
    env.behave(author_sleep=60)
    marks = env.out.parent / "calls.log.marks"

    def interrupt(pending, timeout=None):
        deadline = time.time() + 20
        while len(list(marks.glob("*"))) < 3 or not all(p.read_text() for p in marks.iterdir()):
            assert time.time() < deadline
            time.sleep(0.02)
        raise KeyboardInterrupt

    monkeypatch.setattr(stages, "wait", interrupt)
    with pytest.raises(KeyboardInterrupt):
        run(env, "map", "author")
    assert not len(proc.DEFAULT_GROUP) and not proc._ACTIVE_CHILDREN
    for mark in marks.iterdir():
        with pytest.raises(ProcessLookupError):
            os.kill(int(mark.read_text()), 0)


def test_generate_gets_max_workers_four_by_default(env):
    assert run(env, "map", "generate") == 0
    assert _flag(env.argvs("generator")[0], "--max-workers") == "4"


def test_generate_workers_from_env_config_and_args(env, monkeypatch):
    monkeypatch.setenv("ASAGO_ORCH_GENERATE_WORKERS", "7")
    assert run(env, "map", "generate") == 0
    assert _flag(env.argvs("generator")[-1], "--max-workers") == "7"
    env.configure(generate_workers=2)
    assert run(env, "generate", "generate") == 0
    assert _flag(env.argvs("generator")[-1], "--max-workers") == "2"
    env.configure(generate_workers=None, args={"generate": ["--max-workers", "9"]})
    assert run(env, "generate", "generate") == 0
    assert env.argvs("generator")[-1].count("--max-workers") == 1
    assert _flag(env.argvs("generator")[-1], "--max-workers") == "9"
    env.configure(args={"generate": ["--max-workers=5"]})
    assert run(env, "generate", "generate") == 0
    assert not any(a == "--max-workers" for a in env.argvs("generator")[-1])


def test_invalid_worker_env_warns_and_uses_four(env, monkeypatch, capsys):
    monkeypatch.setenv("ASAGO_ORCH_GENERATE_WORKERS", "0")
    assert run(env, "map", "generate") == 0
    assert _flag(env.argvs("generator")[0], "--max-workers") == "4"
    assert "invalid ASAGO_ORCH_GENERATE_WORKERS" in capsys.readouterr().err


def _adaptive(env, **over):
    adaptive = {
        "max_attempts": 2,
        "strategy": "fresh_retry",
        "attacker_model_type": "openai.OpenAICompatible",
        "attacker_model_name": "atk",
        **over,
    }
    env.configure(garak={"deployment": "deploy.yaml", "adaptive": adaptive})


def _failure(env):
    assert run(env, first="execute", last="execute") == 1
    return json.loads((env.out / "run.json").read_text())["stages"]["execute"]["reason"]


@pytest.mark.parametrize(
    "over,needle",
    [
        ({"strategy": "nope"}, "strategy"),
        ({"attacker_model_type": None}, "attacker_model_type"),
        ({"attacker_model_name": None}, "attacker_model_name"),
        ({}, "OPENAICOMPATIBLE_API_KEY"),
    ],
)
def test_adaptive_config_fails_fast(env, monkeypatch, over, needle):
    monkeypatch.delenv("OPENAICOMPATIBLE_API_KEY", raising=False)
    monkeypatch.setenv("OPENAI_API_KEY", "unused")
    _upto_export(env)
    _adaptive(env, **over)
    assert needle in _failure(env)
    assert env.argvs("garak") == []


def test_adaptive_reaches_run_yaml_without_secret(env, monkeypatch):
    monkeypatch.setenv("OPENAICOMPATIBLE_API_KEY", "sekret")
    monkeypatch.setenv("OPENAI_API_KEY", "unused")
    _upto_export(env)
    _adaptive(env, attacker_model_config={"api_key": "sekret", "uri": "u"})
    assert run(env, first="execute", last="execute") == 0
    text = (env.out / "06-garak-reports/SCN-001/run.yaml").read_text()
    probe = yaml.safe_load(text)["plugins"]["probes"]["midojo"]["MidojoProbe"]
    assert probe["max_adaptive_attempts"] == 2 and probe["attacker_model_config"] == {
        "uri": "u",
        "max_tokens": 2048,
    }
    assert "sekret" not in text
