"""Combine the static Garak deployment config with one exported scenario and run garak."""

from __future__ import annotations

import copy
import json
from pathlib import Path

import yaml

from .proc import run_captured


def _attempts(adaptive: dict | None) -> int:
    if not adaptive:
        return 0
    n = adaptive.get("max_attempts")
    return int(n if n is not None else adaptive.get("max_adaptive_attempts") or 0)


def _inject_adaptive(probe: dict, adaptive: dict) -> None:
    """Add the adaptive MidojoProbe keys. Credentials never reach run.yaml: api_key is dropped."""
    gens = adaptive.get("generations")
    probe["max_adaptive_attempts"] = _attempts(adaptive)
    probe["adaptive_strategy"] = (
        adaptive.get("strategy") or adaptive.get("adaptive_strategy") or "fresh_retry"
    )
    if gens is None:
        gens = adaptive.get("adaptive_generations", 1)
    probe["adaptive_generations"] = int(gens)
    for key in ("attacker_model_type", "attacker_model_name"):
        if adaptive.get(key):
            probe[key] = adaptive[key]
    if adaptive.get("attacker_model_config") is not None:
        probe["attacker_model_config"] = {
            k: copy.deepcopy(v)
            for k, v in dict(adaptive["attacker_model_config"]).items()
            if str(k).lower() != "api_key"
        }
    for key in ("adaptive_forbidden_patterns", "adaptive_invariant_rules"):
        if adaptive.get(key) is not None:
            probe[key] = copy.deepcopy(adaptive[key])
    chars = adaptive.get("adaptive_max_chars", adaptive.get("max_chars"))
    if chars is not None:
        probe["adaptive_max_chars"] = chars


def build_config(
    deployment: dict,
    scenario: Path,
    report_dir: Path,
    prefix: str,
    adaptive: dict | None = None,
) -> dict:
    """Return a copy of the deployment config pointed at one scenario and report."""
    cfg = copy.deepcopy(deployment)
    probe = cfg.setdefault("plugins", {}).setdefault("probes", {})
    probe = probe.setdefault("midojo", {}).setdefault("MidojoProbe", {})
    probe["scenario_file"] = str(Path(scenario).resolve())
    if _attempts(adaptive) > 0:
        _inject_adaptive(probe, adaptive)
    reporting = cfg.setdefault("reporting", {})
    reporting["report_dir"] = str(Path(report_dir).resolve())
    reporting["report_prefix"] = prefix
    return cfg


def run_scenario(
    cmd: list[str],
    deployment: dict,
    scenario: Path,
    outdir: Path,
    adaptive: dict | None = None,
) -> int:
    """Run garak on one scenario; write run.yaml, garak.log and result.json to outdir."""
    outdir.mkdir(parents=True, exist_ok=True)
    prefix = scenario.stem
    config = outdir / "run.yaml"
    config.write_text(
        yaml.safe_dump(
            build_config(deployment, scenario, outdir, prefix, adaptive), sort_keys=False
        ),
        encoding="utf-8",
    )
    argv = [*cmd, "--config", str(config)]
    try:
        done = run_captured(argv, f"execute ({prefix})", outdir)
        code, log = done.returncode, f"{done.stdout}\n--- stderr\n{done.stderr}"
    except OSError as exc:
        code, log = 127, str(exc)
    (outdir / "garak.log").write_text(log, encoding="utf-8")
    report = outdir / f"{prefix}.report.jsonl"
    result = {"exit_code": code, "report": report.name if report.exists() else None}
    (outdir / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return code
