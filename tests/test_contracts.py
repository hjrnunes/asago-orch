"""Contract tests for the pure helpers: adaptive config, handoff skips, run state, env, processes."""

import os
import subprocess
import sys

import pytest

from asago_orch import garak_runner, proc, stages
from asago_orch.garak_runner import AdaptiveConfig, parse_adaptive

ATTACKER = {"attacker_model_type": "openai.OpenAICompatible", "attacker_model_name": "atk"}


def test_parse_adaptive_canonical_keys():
    raw = {
        "max_attempts": 3,
        "strategy": "multi_turn_otsr",
        "generations": 2,
        "max_chars": 500,
        **ATTACKER,
    }
    got = parse_adaptive(raw)
    assert got == AdaptiveConfig(
        max_attempts=3,
        strategy="multi_turn_otsr",
        generations=2,
        max_chars=500,
        attacker_model_type="openai.OpenAICompatible",
        attacker_model_name="atk",
        attacker_model_config={"max_tokens": 2048},
    )


def test_parse_adaptive_garak_alias_keys():
    raw = {
        "max_adaptive_attempts": 4,
        "adaptive_strategy": "multi_turn_otsr",
        "adaptive_generations": 3,
        "adaptive_max_chars": 900,
        "forbidden_patterns": ["x"],
        "adaptive_invariant_rules": ["r"],
        **ATTACKER,
    }
    got = parse_adaptive(raw)
    assert (got.max_attempts, got.strategy, got.generations, got.max_chars) == (
        4,
        "multi_turn_otsr",
        3,
        900,
    )
    assert got.forbidden_patterns == ["x"] and got.invariant_rules == ["r"]


def test_parse_adaptive_canonical_wins_over_alias():
    got = parse_adaptive({"max_attempts": 2, "max_adaptive_attempts": 9, **ATTACKER})
    assert got.max_attempts == 2


@pytest.mark.parametrize(
    "raw", [None, {}, {"max_attempts": 0, **ATTACKER}, {"max_adaptive_attempts": 0}]
)
def test_parse_adaptive_off_is_none(raw):
    assert parse_adaptive(raw) is None


def test_parse_adaptive_rejects_bad_strategy_and_missing_attacker():
    with pytest.raises(ValueError, match="strategy"):
        parse_adaptive({"max_attempts": 1, "strategy": "nope", **ATTACKER})
    for key in ATTACKER:
        with pytest.raises(ValueError, match=key):
            parse_adaptive({"max_attempts": 1, **ATTACKER, key: None})
    assert parse_adaptive({"max_attempts": 1}, require_attacker=False).max_attempts == 1


def test_parse_adaptive_strips_api_key_in_any_case():
    cfg = {"uri": "u", "api_key": "a", "API_KEY": "b", "Api_Key": "c"}
    got = parse_adaptive({"max_attempts": 1, "attacker_model_config": cfg, **ATTACKER})
    assert got.attacker_model_config == {"uri": "u", "max_tokens": 2048}
    assert "api_key" in cfg  # the input is untouched


def test_build_config_accepts_parsed_or_raw_adaptive(tmp_path):
    raw = {"max_adaptive_attempts": 2, "adaptive_strategy": "multi_turn_otsr"}
    from_raw = garak_runner.build_config({}, tmp_path / "s.yaml", tmp_path, "s", raw)
    parsed = parse_adaptive(raw, require_attacker=False)
    assert garak_runner.build_config({}, tmp_path / "s.yaml", tmp_path, "s", parsed) == from_raw


def test_stages_adaptive_accepts_garak_alias_keys():
    cfg = {"garak": {"adaptive": {"max_adaptive_attempts": 2, **ATTACKER}}}
    env = proc.RuntimeEnv(openai_compatible_api_key="k")
    assert stages._adaptive(cfg, env).max_attempts == 2
    assert stages._adaptive({"garak": {"adaptive": {"max_attempts": 0}}}, env) is None
    with pytest.raises(stages.StageError, match="strategy"):
        stages._adaptive({"garak": {"adaptive": {"max_attempts": 1, "strategy": "x"}}}, env)
    with pytest.raises(stages.StageError, match="OPENAICOMPATIBLE_API_KEY"):
        stages._adaptive(cfg, proc.RuntimeEnv())


def test_handoff_skip_reason():
    dup = {"deduplication": {"status": "duplicate", "duplicate_of": " SCN-2 "}}
    analytical = {"observation": {"assessment": {"disposition": "analytical_only"}}}
    assert stages.handoff_skip_reason(dup) == {
        "status": "skipped",
        "reason": "duplicate",
        "duplicate_of": "SCN-2",
        "package": None,
    }
    assert stages.handoff_skip_reason(analytical) == {
        "status": "skipped",
        "reason": "analytical_only",
        "package": None,
        "review_status": None,
    }
    assert stages.handoff_skip_reason({**analytical, **dup})["reason"] == "duplicate"
    broken_dup = {**analytical, "deduplication": {"status": "duplicate"}}
    assert stages.handoff_skip_reason(broken_dup)["reason"] == "analytical_only"
    assert stages.handoff_skip_reason({"id": "SCN-1"}) is None
    assert stages.handoff_skip_reason(None) is None


def test_advance_run_state_success_and_running_do_not_mutate():
    state = {"stages": {}, "stopped": None}
    running = stages.advance_run_state(state, "map", {"status": "running"}, "t0", None)
    assert running["stages"]["map"] == {"status": "running", "started_at": "t0"}
    assert state == {"stages": {}, "stopped": None}
    done = stages.advance_run_state(running, "map", {"status": "ok", "n": 1}, "t0", "t1")
    assert done["stages"]["map"] == {
        "status": "ok",
        "n": 1,
        "started_at": "t0",
        "finished_at": "t1",
    }
    assert running["stages"]["map"]["status"] == "running" and done["stopped"] is None


@pytest.mark.parametrize("status", ["failed", "refused"])
def test_advance_run_state_failure_records_stop(status):
    out = stages.advance_run_state(
        {"stages": {"map": {"status": "ok"}}},
        "analyse",
        {"status": status, "reason": "why"},
        "a",
        "b",
    )
    assert out["stopped"] == {"stage": "analyse", "reason": "why"}
    assert out["stages"]["map"] == {"status": "ok"}
    assert out["stages"]["analyse"]["reason"] == "why"


def test_stopped_is_preserved_unless_its_stage_reruns():
    prior = {"stages": {}, "stopped": {"stage": "export", "reason": "old"}}
    kept = stages.initial_run_state(prior, ("map", "analyse"))
    assert kept["stopped"] == prior["stopped"]
    assert (
        stages.advance_run_state(kept, "map", {"status": "ok"}, "a", "b")["stopped"]
        == prior["stopped"]
    )
    assert stages.initial_run_state(prior, ("export",))["stopped"] is None


def test_runtime_env_explicit_injection_leaves_os_environ_alone(monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    before = dict(os.environ)
    env = proc.RuntimeEnv.from_environ(
        {
            proc.HEARTBEAT_ENV: "7",
            proc.AUTHOR_FORCE_ENV: "1",
            proc.AUTHOR_WORKERS_ENV: "3",
            "OPENAI_API_KEY": "k",
        }
    )
    assert (env.heartbeat_seconds, env.author_force, env.author_workers) == (7.0, "1", "3")
    assert env.openai_api_key == "k" and env.generate_workers is None
    assert dict(os.environ) == before
    with pytest.raises(AttributeError):
        env.author_force = "0"
    assert proc.RuntimeEnv.from_environ({}).heartbeat_seconds == proc.DEFAULT_HEARTBEAT


def test_runtime_env_defaults_to_os_environ(monkeypatch):
    monkeypatch.setenv("OPENAICOMPATIBLE_API_KEY", "z")
    assert proc.RuntimeEnv.from_environ().openai_compatible_api_key == "z"


def test_worker_count_uses_captured_env_value(monkeypatch):
    monkeypatch.setenv("W", "9")
    assert proc.worker_count(None, "W", env_value="2") == 2
    assert proc.worker_count(None, "W", env_value=None) == 4
    assert proc.worker_count(None, "W") == 9


def _sleeper():
    return subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])


def test_process_group_lifecycle_and_isolation():
    a, b = proc.ProcessGroup(), proc.ProcessGroup()
    pa, pb = _sleeper(), _sleeper()
    try:
        a.add(pa)
        b.add(pb)
        assert len(a) == 1 and len(b) == 1
        a.stop_all()
        assert pa.poll() is not None and pb.poll() is None
        a.discard(pa)
        assert len(a) == 0 and len(b) == 1
    finally:
        pb.kill()
        pb.wait()


def test_process_group_context_exit_stops_children():
    child = _sleeper()
    with proc.ProcessGroup() as group:
        group.add(child)
    assert child.poll() is not None


def test_run_captured_registers_in_its_own_group_only():
    group = proc.ProcessGroup()
    done = proc.run_captured([sys.executable, "-c", "print(1)"], "map", group=group, heartbeat=0)
    assert done.stdout == "1\n" and len(group) == 0 and len(proc.DEFAULT_GROUP) == 0
