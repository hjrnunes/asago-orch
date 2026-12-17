"""Combine the static Garak deployment config with one exported scenario and run garak."""

from __future__ import annotations

import copy
import json
import subprocess
from pathlib import Path

import yaml


def build_config(deployment: dict, scenario: Path, report_dir: Path, prefix: str) -> dict:
    """Return a copy of the deployment config pointed at one scenario and report."""
    cfg = copy.deepcopy(deployment)
    probe = cfg.setdefault("plugins", {}).setdefault("probes", {})
    probe = probe.setdefault("midojo", {}).setdefault("MidojoProbe", {})
    probe["scenario_file"] = str(Path(scenario).resolve())
    reporting = cfg.setdefault("reporting", {})
    reporting["report_dir"] = str(Path(report_dir).resolve())
    reporting["report_prefix"] = prefix
    return cfg


def run_scenario(cmd: list[str], deployment: dict, scenario: Path, outdir: Path) -> int:
    """Run garak on one scenario; write run.yaml, garak.log and result.json to outdir."""
    outdir.mkdir(parents=True, exist_ok=True)
    prefix = scenario.stem
    config = outdir / "run.yaml"
    config.write_text(
        yaml.safe_dump(build_config(deployment, scenario, outdir, prefix), sort_keys=False),
        encoding="utf-8",
    )
    argv = [*cmd, "--config", str(config)]
    try:
        done = subprocess.run(argv, check=False, capture_output=True, text=True)
        code, log = done.returncode, f"{done.stdout}\n--- stderr\n{done.stderr}"
    except OSError as exc:
        code, log = 127, str(exc)
    (outdir / "garak.log").write_text(log, encoding="utf-8")
    report = outdir / f"{prefix}.report.jsonl"
    result = {"exit_code": code, "report": report.name if report.exists() else None}
    (outdir / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return code
