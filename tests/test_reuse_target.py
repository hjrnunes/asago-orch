"""A run reuses a saved run only when both name the same target.

Stage copying verifies output digests, which show the files are intact but not
that they belong to the requested target.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from stage_doubles import FunctionStage
from test_cli_target_mode import Pipeline
from test_execute import TARGET
from test_execute_adapt import _score

import asago_orch.__main__ as cli

OTHER = "airbnb"
STAGES = ("author", "adapt", "execute", "score")
TWIN = ("--target-mode", "twin", "--from", "adapt", "--reuse", "src")


class ScoredPipeline(Pipeline):
    """The target-mode pipeline with a score stage and a second target bundle."""

    def __init__(self, tmp_path: Path) -> None:
        super().__init__(tmp_path)
        _copy_bundle(self.config.target_bundle_root, TARGET, OTHER)

    def registry(self, config, bundle, **options: Any):
        registry = super().registry(config, bundle, **options)
        registry["score"] = FunctionStage(_score)
        return registry

    def run_for(self, target: str, run_id: str, *extra: str) -> int:
        return self.run("--run-id", run_id, "--target", target, *extra)


def _copy_bundle(root: Path, source: str, name: str) -> None:
    shutil.copytree(root / source, root / name)
    manifest = root / name / "target.yaml"
    entry = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    entry["target"] = name
    entry["inputs"] = {
        key: value.replace(f"{source}/", f"{name}/")
        for key, value in entry["inputs"].items()
    }
    manifest.write_text(yaml.safe_dump(entry), encoding="utf-8")


@pytest.fixture
def scored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ScoredPipeline:
    built = ScoredPipeline(tmp_path)
    monkeypatch.setattr(cli, "default_registry", built.registry)
    assert built.run_for(TARGET, "src") == 0
    built.calls.clear()
    return built


def _refuse(pipeline: ScoredPipeline, message: str, *extra: str) -> None:
    with pytest.raises(SystemExit, match=message):
        pipeline.run_for(OTHER, "resumed", *extra)

    assert not (pipeline.runs / "resumed").exists()
    assert pipeline.calls == []


@pytest.mark.parametrize("stage", STAGES)
def test_reuse_from_every_boundary_refuses_another_target(
    scored: ScoredPipeline, stage: str
) -> None:
    _refuse(
        scored,
        f"error: cannot reuse run 'src': its target is '{TARGET}' and this run's "
        f"is '{OTHER}'",
        "--from",
        stage,
        "--reuse",
        "src",
    )


@pytest.mark.parametrize("stage", STAGES)
def test_reuse_from_every_boundary_accepts_the_same_target(
    scored: ScoredPipeline, stage: str
) -> None:
    assert scored.run_for(TARGET, "resumed", "--from", stage, "--reuse", "src") == 0

    assert scored.document("resumed")["reused_from"] == "src"


def test_a_twin_run_refuses_a_saved_run_of_another_target(
    scored: ScoredPipeline,
) -> None:
    _refuse(
        scored,
        f"its target is '{TARGET}' and this run's is '{OTHER}'",
        *TWIN,
    )


def test_a_twin_run_reuses_a_saved_run_of_its_target(scored: ScoredPipeline) -> None:
    assert scored.run_for(TARGET, "twin-1", *TWIN) == 0

    assert scored.document("twin-1")["target_mode"] == "twin"


def test_a_source_that_records_no_target_is_refused(scored: ScoredPipeline) -> None:
    path = scored.runs / "src" / "run.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["target"] = None
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(
        SystemExit, match="error: cannot reuse run 'src': it records no target"
    ):
        scored.run_for(TARGET, "resumed", "--from", "adapt", "--reuse", "src")

    assert not (scored.runs / "resumed").exists()
    assert scored.calls == []


# --- the rule on its own ---------------------------------------------------


def _check(run_target: str | None, source_target: str | None) -> None:
    from asago_orch.run.target_mode_policy import check_reuse_target

    check_reuse_target(
        run_target=run_target, source_target=source_target, source_id="s"
    )


def test_the_same_target_passes() -> None:
    _check(TARGET, TARGET)


def test_another_target_names_both() -> None:
    from asago_orch.config import ConfigError

    with pytest.raises(
        ConfigError,
        match=f"cannot reuse run 's': its target is '{TARGET}' and this run's is "
        f"'{OTHER}'",
    ):
        _check(OTHER, TARGET)


def test_a_source_without_a_target_is_refused_for_any_requested_target() -> None:
    from asago_orch.config import ConfigError

    with pytest.raises(ConfigError, match="cannot reuse run 's': it records no target"):
        _check(TARGET, None)


def test_a_run_that_names_no_target_cannot_reuse_a_target_run() -> None:
    from asago_orch.config import ConfigError

    with pytest.raises(
        ConfigError,
        match=f"its target is '{TARGET}' and this run names no target",
    ):
        _check(None, TARGET)
