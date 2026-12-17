import copy
from pathlib import Path

from asago_orch import garak_runner


def test_build_config_wires_scenario_and_report_without_mutating_deployment(tmp_path):
    deployment = {
        "plugins": {"probes": {"midojo": {"MidojoProbe": {"x": 1}}}},
        "run": {"generations": 3},
    }
    original = copy.deepcopy(deployment)
    cfg = garak_runner.build_config(deployment, tmp_path / "SCN-1.yaml", tmp_path / "r", "SCN-1")
    probe = cfg["plugins"]["probes"]["midojo"]["MidojoProbe"]
    assert probe == {"x": 1, "scenario_file": str((tmp_path / "SCN-1.yaml").resolve())}
    assert cfg["reporting"] == {
        "report_dir": str((tmp_path / "r").resolve()),
        "report_prefix": "SCN-1",
    }
    assert cfg["run"] == {"generations": 3}
    assert deployment == original


def test_build_config_adds_missing_sections(tmp_path):
    cfg = garak_runner.build_config({}, Path("s.yaml"), tmp_path, "s")
    assert "scenario_file" in cfg["plugins"]["probes"]["midojo"]["MidojoProbe"]


def test_missing_garak_binary_is_recorded_as_exit_127(tmp_path):
    scenario = tmp_path / "SCN-1.yaml"
    scenario.write_text("x: 1\n")
    code = garak_runner.run_scenario(["/nonexistent-garak"], {}, scenario, tmp_path / "out")
    assert code == 127
    assert (tmp_path / "out/result.json").exists() and (tmp_path / "out/run.yaml").exists()


ADAPTIVE = {
    "max_attempts": 3,
    "strategy": "multi_turn_otsr",
    "generations": 1,
    "attacker_model_type": "openai.OpenAICompatible",
    "attacker_model_name": "atk",
    "attacker_model_config": {"uri": "http://x/v1", "API_KEY": "sekret", "temperature": 0.5},
    "adaptive_max_chars": 900,
}


def test_build_config_without_adaptive_or_zero_attempts_is_unchanged(tmp_path):
    base = garak_runner.build_config({}, Path("s.yaml"), tmp_path, "s")
    assert garak_runner.build_config({}, Path("s.yaml"), tmp_path, "s", None) == base
    assert garak_runner.build_config({}, Path("s.yaml"), tmp_path, "s", {}) == base
    off = {**ADAPTIVE, "max_attempts": 0}
    assert garak_runner.build_config({}, Path("s.yaml"), tmp_path, "s", off) == base


def test_build_config_adaptive_keys_and_api_key_never_written(tmp_path):
    scenario = tmp_path / "SCN-1.yaml"
    scenario.write_text("x: 1\n")
    cfg = garak_runner.build_config({}, scenario, tmp_path, "SCN-1", ADAPTIVE)
    probe = cfg["plugins"]["probes"]["midojo"]["MidojoProbe"]
    assert probe["max_adaptive_attempts"] == 3
    assert probe["adaptive_strategy"] == "multi_turn_otsr"
    assert probe["adaptive_generations"] == 1
    assert probe["attacker_model_type"] == "openai.OpenAICompatible"
    assert probe["attacker_model_name"] == "atk"
    assert probe["attacker_model_config"] == {
        "uri": "http://x/v1",
        "temperature": 0.5,
        "max_tokens": 2048,
    }
    assert probe["adaptive_max_chars"] == 900
    assert (
        "api_key" in ADAPTIVE["attacker_model_config"]
        or "API_KEY" in ADAPTIVE["attacker_model_config"]
    )
    code = garak_runner.run_scenario(["/nonexistent-garak"], {}, scenario, tmp_path / "o", ADAPTIVE)
    assert code == 127
    written = (tmp_path / "o/run.yaml").read_text()
    assert "sekret" not in written and "max_adaptive_attempts: 3" in written


def test_build_config_adaptive_defaults(tmp_path):
    adaptive = {"max_adaptive_attempts": 2}
    cfg = garak_runner.build_config({}, Path("s.yaml"), tmp_path, "s", adaptive)
    probe = cfg["plugins"]["probes"]["midojo"]["MidojoProbe"]
    assert probe["max_adaptive_attempts"] == 2
    assert probe["adaptive_strategy"] == "fresh_retry" and probe["adaptive_generations"] == 1
    assert "attacker_model_type" not in probe


def _atk(config):
    return {
        "max_attempts": 2,
        "attacker_model_type": "openai.OpenAICompatible",
        "attacker_model_name": "atk",
        "attacker_model_config": config,
    }


def _atk_probe(adaptive, tmp_path):
    cfg = garak_runner.build_config({}, Path("s.yaml"), tmp_path, "s", adaptive)
    return cfg["plugins"]["probes"]["midojo"]["MidojoProbe"]["attacker_model_config"]


def test_attacker_max_tokens_defaults_when_config_empty_or_missing(tmp_path):
    assert _atk_probe(_atk({}), tmp_path) == {"max_tokens": 2048}
    no_cfg = {k: v for k, v in _atk(None).items() if k != "attacker_model_config"}
    assert _atk_probe(no_cfg, tmp_path) == {"max_tokens": 2048}
    assert _atk_probe(_atk({"uri": "http://x/v1"}), tmp_path) == {
        "uri": "http://x/v1",
        "max_tokens": 2048,
    }
    assert _atk_probe(_atk({"max_tokens": None}), tmp_path) == {"max_tokens": 2048}


def test_attacker_max_tokens_below_floor_is_raised(tmp_path):
    assert _atk_probe(_atk({"max_tokens": 150}), tmp_path) == {"max_tokens": 2048}
    assert _atk_probe(_atk({"max_tokens": 1023}), tmp_path) == {"max_tokens": 2048}


def test_attacker_max_tokens_explicit_floor_or_above_is_kept(tmp_path):
    assert _atk_probe(_atk({"max_tokens": 4096}), tmp_path)["max_tokens"] == 4096
    assert _atk_probe(_atk({"max_tokens": 1024}), tmp_path)["max_tokens"] == 1024


def test_attacker_max_tokens_default_does_not_mutate_input(tmp_path):
    raw = _atk({"uri": "http://x/v1", "max_tokens": 150, "stop": ["a"]})
    original = copy.deepcopy(raw)
    parsed = garak_runner.parse_adaptive(raw)
    assert raw == original
    parsed.attacker_model_config["stop"].append("b")
    assert raw == original
    probe_cfg = _atk_probe(raw, tmp_path)
    probe_cfg["stop"].append("c")
    assert raw == original


def test_no_attacker_means_no_attacker_config(tmp_path):
    parsed = garak_runner.parse_adaptive({"max_attempts": 2}, require_attacker=False)
    assert parsed.attacker_model_config is None
