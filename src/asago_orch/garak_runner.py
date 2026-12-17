"""Combine the static Garak deployment config with one exported scenario and run garak."""

from __future__ import annotations

import copy
import json
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

from .proc import ProcessGroup, run_captured

STRATEGIES = {"fresh_retry", "multi_turn_otsr"}
DEFAULT_ATTACKER_MAX_TOKENS = 2048
MIN_ATTACKER_MAX_TOKENS = 1024


@dataclass(frozen=True)
class AdaptiveConfig:
    """Adaptive-attempt settings with canonical and Garak-style alias keys already merged."""

    max_attempts: int
    strategy: str = "fresh_retry"
    generations: int = 1
    attacker_model_type: str | None = None
    attacker_model_name: str | None = None
    attacker_model_config: Mapping | None = None
    forbidden_patterns: Any = None
    invariant_rules: Any = None
    max_chars: int | None = None


def _first(raw: Mapping, *keys: str):
    """The first of `keys` that is present and not None."""
    return next((raw[k] for k in keys if raw.get(k) is not None), None)


def _with_attacker_max_tokens(model_config: Mapping | None) -> dict:
    """Copy of the attacker config with max_tokens defaulted to 2048 when absent or below 1024.

    Small attacker budgets truncate the generated injection mid-sentence.
    """
    out = dict(model_config or {})
    try:
        ok = int(out.get("max_tokens")) >= MIN_ATTACKER_MAX_TOKENS
    except (TypeError, ValueError):
        ok = False
    if not ok:
        out["max_tokens"] = DEFAULT_ATTACKER_MAX_TOKENS
    return out


def parse_adaptive(raw: Mapping | None, *, require_attacker: bool = True) -> AdaptiveConfig | None:
    """Normalise a `garak.adaptive` mapping; None when adaptive attempts are off.

    Canonical keys win over their `adaptive_*` / `max_adaptive_attempts` aliases. Raises
    ValueError for an unknown strategy or, with `require_attacker`, a missing attacker model.
    Any `api_key` in the attacker model config is dropped, whatever its case.
    """
    if not raw:
        return None
    attempts = int(_first(raw, "max_attempts", "max_adaptive_attempts") or 0)
    if attempts <= 0:
        return None
    strategy = _first(raw, "strategy", "adaptive_strategy") or "fresh_retry"
    if strategy not in STRATEGIES:
        raise ValueError(f"garak.adaptive.strategy must be one of {sorted(STRATEGIES)}: {strategy}")
    if require_attacker:
        for key in ("attacker_model_type", "attacker_model_name"):
            if not raw.get(key):
                raise ValueError(f"garak.adaptive needs {key} when max_attempts > 0")
    model_config = raw.get("attacker_model_config")
    if model_config is not None:
        model_config = {
            k: copy.deepcopy(v)
            for k, v in dict(model_config).items()
            if str(k).lower() != "api_key"
        }
    if model_config is not None or raw.get("attacker_model_type") or raw.get("attacker_model_name"):
        model_config = _with_attacker_max_tokens(model_config)
    return AdaptiveConfig(
        max_attempts=attempts,
        strategy=strategy,
        generations=int(_first(raw, "generations", "adaptive_generations") or 1),
        attacker_model_type=raw.get("attacker_model_type") or None,
        attacker_model_name=raw.get("attacker_model_name") or None,
        attacker_model_config=model_config,
        forbidden_patterns=copy.deepcopy(
            _first(raw, "adaptive_forbidden_patterns", "forbidden_patterns")
        ),
        invariant_rules=copy.deepcopy(_first(raw, "adaptive_invariant_rules", "invariant_rules")),
        max_chars=_first(raw, "max_chars", "adaptive_max_chars"),
    )


def _inject_adaptive(probe: dict, adaptive: AdaptiveConfig) -> None:
    """Add the adaptive MidojoProbe keys."""
    probe["max_adaptive_attempts"] = adaptive.max_attempts
    probe["adaptive_strategy"] = adaptive.strategy
    probe["adaptive_generations"] = adaptive.generations
    for key in ("attacker_model_type", "attacker_model_name"):
        if getattr(adaptive, key):
            probe[key] = getattr(adaptive, key)
    if adaptive.attacker_model_config is not None:
        probe["attacker_model_config"] = copy.deepcopy(dict(adaptive.attacker_model_config))
    if adaptive.forbidden_patterns is not None:
        probe["adaptive_forbidden_patterns"] = copy.deepcopy(adaptive.forbidden_patterns)
    if adaptive.invariant_rules is not None:
        probe["adaptive_invariant_rules"] = copy.deepcopy(adaptive.invariant_rules)
    if adaptive.max_chars is not None:
        probe["adaptive_max_chars"] = adaptive.max_chars


def build_config(
    deployment: dict,
    scenario: Path,
    report_dir: Path,
    prefix: str,
    adaptive: AdaptiveConfig | Mapping | None = None,
) -> dict:
    """Return a copy of the deployment config pointed at one scenario and report."""
    if not isinstance(adaptive, AdaptiveConfig):
        adaptive = parse_adaptive(adaptive, require_attacker=False)
    cfg = copy.deepcopy(deployment)
    probe = cfg.setdefault("plugins", {}).setdefault("probes", {})
    probe = probe.setdefault("midojo", {}).setdefault("MidojoProbe", {})
    probe["scenario_file"] = str(Path(scenario).resolve())
    if adaptive:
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
    adaptive: AdaptiveConfig | Mapping | None = None,
    group: ProcessGroup | None = None,
    heartbeat: float | None = None,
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
        done = run_captured(argv, f"execute ({prefix})", outdir, group=group, heartbeat=heartbeat)
        code, log = done.returncode, f"{done.stdout}\n--- stderr\n{done.stderr}"
    except OSError as exc:
        code, log = 127, str(exc)
    (outdir / "garak.log").write_text(log, encoding="utf-8")
    report = outdir / f"{prefix}.report.jsonl"
    result = {"exit_code": code, "report": report.name if report.exists() else None}
    (outdir / "result.json").write_text(json.dumps(result, indent=2), encoding="utf-8")
    return code
