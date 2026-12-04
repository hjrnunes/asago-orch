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
