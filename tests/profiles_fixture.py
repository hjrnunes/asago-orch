"""Write the model-profiles file a test's producer checkout holds.

The producer does not track ``config/model-profiles.yaml``, and a run refuses
to start a stage that reads a missing one, so a test configuration that runs
such a stage writes a small file of its own into its fixture producer root.
A test of the shipped configuration points the stage settings at one instead
(:func:`with_profiles`). No test reads the producer checkout's real file.
"""

from __future__ import annotations

import dataclasses
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml

from asago_orch.run import read_run

# The profiles file the stages default to, relative to the producer checkout.
PROFILES_FILE = "config/model-profiles.yaml"


def write_profiles(producer_root: Path) -> Path:
    """Write a fixture profiles file under ``producer_root`` and return it."""

    path = producer_root / PROFILES_FILE
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        yaml.safe_dump(
            {"gemma4-oc": {"base_url": "http://models.invalid", "model": "m"}}
        ),
        encoding="utf-8",
    )
    return path


def _pointed(settings: Mapping[str, Any], path: Path) -> dict[str, Any]:
    pointed = dict(settings)
    if "profiles_file" in pointed:
        pointed["profiles_file"] = str(path)
    judge = pointed.get("judge")
    if isinstance(judge, Mapping) and "profiles_file" in judge:
        pointed["judge"] = {**judge, "profiles_file": str(path)}
    return pointed


def with_profiles(config: Any, path: Path) -> Any:
    """Return ``config`` with every stage's profiles-file setting naming ``path``.

    That is a stage's own ``profiles_file`` and its judge's.
    """

    stages = tuple(
        dataclasses.replace(stage, settings=_pointed(stage.settings, path))
        for stage in config.stages
    )
    return dataclasses.replace(config, stages=stages)


def missing_profiles_message(stage_id: str, path: Path) -> str:
    """Return the refusal of a run whose in-process stage reads ``path``."""

    return (
        f"stage '{stage_id}' reads model profiles from {path.resolve()}, which "
        f"does not exist; create it, or name another file in the settings of "
        f"stage '{stage_id}' in projects.yaml"
    )


def assert_refused_before_any_stage(ledger: Any, message: str) -> None:
    """Assert the run ended failed on ``message`` with no stage attempted."""

    document = read_run(ledger.path)
    assert document["outcome"] == "failed"
    assert document["notes"][-1] == f"model profiles missing: {message}"
    assert set(document["stages"].values()) <= {"not_attempted", "not_planned"}
