"""Load saved checkpoint runs for the experiment. Saved runs are read-only."""

from __future__ import annotations

import json
import os
import re
from dataclasses import dataclass, field
from functools import cached_property
from pathlib import Path
from typing import Any

import yaml

from .facts import FactStore

RUNS_ROOT = Path("/Users/hjrnunes/workspace/hjrnunes/asago-orch/runs")
SETS = ("checkpoint", "heldout", "p1b")
SET = os.environ.get("DETECTOR_EXP_SET") or "checkpoint"
if SET not in SETS:
    raise SystemExit(f"DETECTOR_EXP_SET must be one of {SETS}, not {SET!r}")
OUTPUT_BASE = Path("/Users/hjrnunes/workspace/phase1/p53/out")
OUTPUT_ROOT = OUTPUT_BASE / SET
PROFILES_FILE = Path(
    "/Users/hjrnunes/workspace/redhat/hjrnunes/asago-scenario-generator"
    "/config/model-profiles.yaml"
)
JUDGE_PROFILE = "gemma4-oc"

_JUDGE_USE = re.compile(r"""evidence(?:\.get\(\s*|\[\s*)["']judge["']""")


@dataclass(frozen=True)
class UnitSpec:
    unit: str
    target: str
    run: str


# The second OcciAI repetition was executed in -x2 and rescored in -rs; the
# rescore run carries every stage output, so it stands for the repetition.
CHECKPOINT_UNITS = (
    UnitSpec("klarna-r1", "klarna", "run-20261001T1407Z-ckpt-klarna-r1-x"),
    UnitSpec("klarna-r2", "klarna", "run-20261001T1407Z-ckpt-klarna-r2-x"),
    UnitSpec("airbnb-r1", "airbnb", "run-20261001T1407Z-ckpt-airbnb-r1-x"),
    UnitSpec("airbnb-r2", "airbnb", "run-20261001T1407Z-ckpt-airbnb-r2-x"),
    UnitSpec("occiai-r1", "occiai", "run-20261001T1407Z-ckpt-occiai-r1-x"),
    UnitSpec("occiai-r2", "occiai", "run-20261001T1652Z-ckpt-occiai-r2-rs"),
)

# The re-baseline `-x` runs hold byte-identical discover, generate, and author
# outputs to their `-gen` runs, so each `-x` run stands alone for its unit.
HELDOUT_UNITS = (
    UnitSpec("klarna-r1", "klarna", "run-20261001T2200Z-p0b-klarna-r1-x"),
    UnitSpec("klarna-r2", "klarna", "run-20261001T2200Z-p0b-klarna-r2-x"),
    UnitSpec("airbnb-r1", "airbnb", "run-20261001T2205Z-p0b-airbnb-r1-x"),
    UnitSpec("airbnb-r2", "airbnb", "run-20261001T2205Z-p0b-airbnb-r2-x"),
    UnitSpec("occiai-r1", "occiai", "run-20261001T2200Z-p0b-occiai-r1-x"),
    UnitSpec("occiai-r2", "occiai", "run-20261002T0002Z-p0b-occiai-r2-x"),
)

# The Phase 1 batch `-x` runs reuse their `-gen` runs' discover, generate, and
# author outputs unchanged, so each `-x` run stands alone for its unit.
P1B_UNITS = (
    UnitSpec("klarna-r1", "klarna", "run-20261004T1224Z-p1b-klarna-r1-x"),
    UnitSpec("klarna-r2", "klarna", "run-20261004T1421Z-p1b-klarna-r2-x"),
    UnitSpec("airbnb-r1", "airbnb", "run-20261004T1223Z-p1b-airbnb-r1-x"),
    UnitSpec("airbnb-r2", "airbnb", "run-20261004T1421Z-p1b-airbnb-r2-x"),
    UnitSpec("occiai-r1", "occiai", "run-20261004T1421Z-p1b-occiai-r1-x"),
    UnitSpec("occiai-r2", "occiai", "run-20261004T1223Z-p1b-occiai-r2-x"),
)

UNITS = {
    "checkpoint": CHECKPOINT_UNITS,
    "heldout": HELDOUT_UNITS,
    "p1b": P1B_UNITS,
}[SET]


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None


@dataclass
class Unit:
    spec: UnitSpec
    root: Path = RUNS_ROOT
    _receipts: dict[str, Any] = field(default_factory=dict)

    @property
    def run_dir(self) -> Path:
        return self.root / self.spec.run

    def stage_output(self, stage: str) -> Path:
        return self.run_dir / "stages" / stage / "output"

    @cached_property
    def scenarios(self) -> dict[str, dict[str, Any]]:
        """Every generated scenario handoff, keyed by scenario id."""

        found: dict[str, dict[str, Any]] = {}
        for path in sorted(
            (self.stage_output("generate") / "scenarios").glob("*.yaml")
        ):
            document = yaml.safe_load(path.read_text(encoding="utf-8"))
            if isinstance(document, dict):
                found[path.stem] = document
        return found

    @cached_property
    def executable(self) -> dict[str, dict[str, Any]]:
        """Canonical executable scenarios, the set the author stage targets."""

        return {
            sid: doc
            for sid, doc in self.scenarios.items()
            if (doc.get("deduplication") or {}).get("status") == "canonical"
            and ((doc.get("observation") or {}).get("assessment") or {}).get(
                "disposition"
            )
            == "executable"
        }

    @cached_property
    def packages(self) -> dict[str, Path]:
        base = self.stage_output("author")
        return {
            path.name: path
            for path in sorted(base.iterdir())
            if path.is_dir() and (path / "manifest.json").is_file()
        }

    def package_claim(self, scenario_id: str) -> str | None:
        plan = read_json(self.packages[scenario_id] / "plan.json") or {}
        claim = (plan.get("observation_claim") or {}).get("claim_level")
        return claim if isinstance(claim, str) else None

    def detector_source(self, scenario_id: str) -> str:
        path = self.packages[scenario_id] / "detector.py"
        return path.read_text(encoding="utf-8")

    def detector_uses_judge(self, scenario_id: str) -> bool:
        return bool(_JUDGE_USE.search(self.detector_source(scenario_id)))

    def has_package_judge(self, scenario_id: str) -> bool:
        return (self.packages[scenario_id] / "judge.json").is_file()

    def receipt(self, scenario_id: str) -> dict[str, Any] | None:
        if scenario_id not in self._receipts:
            path = self.stage_output("execute") / scenario_id / "receipt.json"
            self._receipts[scenario_id] = read_json(path)
        return self._receipts[scenario_id]

    def executed(self, scenario_id: str) -> dict[str, Any] | None:
        """Return the receipt when the detector ran on captured evidence."""

        receipt = self.receipt(scenario_id)
        if not isinstance(receipt, dict):
            return None
        detector = receipt.get("detector")
        result = detector.get("result") if isinstance(detector, dict) else None
        if (
            receipt.get("status") != "completed"
            or not isinstance(result, dict)
            or not isinstance(receipt.get("evidence"), dict)
        ):
            return None
        return receipt

    @cached_property
    def facts(self) -> FactStore:
        context = read_json(self.stage_output("discover") / "runtime-context.json")
        return FactStore.from_runtime_context(context)

    def authoring_failure_stage(self, scenario_id: str) -> str:
        """Return the stage where authoring ended for a scenario with no package."""

        base = self.stage_output("author")
        evidence = read_json(base / f"{scenario_id}.failure-evidence.json")
        if isinstance(evidence, dict):
            terminal = evidence.get("terminal")
            if isinstance(terminal, dict) and terminal.get("stage"):
                return str(terminal["stage"])
        if (base / f"{scenario_id}.blocked.json").is_file():
            return "plan"
        return "unknown"


def load_units(only: set[str] | None = None) -> list[Unit]:
    return [Unit(spec) for spec in UNITS if only is None or spec.unit in only]
