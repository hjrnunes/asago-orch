"""A run refuses a target whose config does not mark it as authorised."""

from __future__ import annotations

import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from run_pipeline_support import Pipeline, pipeline  # noqa: F401
from test_execute import TARGET

from asago_orch.config import ConfigError, require_authorized
from asago_orch.qualification import run_recipe
from asago_orch.qualification.target_launch import TargetLaunch


def _manifest(directory: Path, **changes: Any) -> Path:
    document: dict[str, Any] = {
        "schema_version": "target-v2",
        "target": "demo",
        "kind": "live",
        "authorized_as": "mock",
        "endpoint": {
            "agent_url": "http://127.0.0.1:8321/v1",
            "mcp_url": "http://127.0.0.1:{port}/sse",
            "port": 8888,
            "start": ["{python}", "-m", "demo", "--port", "{port}"],
        },
    }
    document.update(changes)
    document = {key: value for key, value in document.items() if value is not None}
    directory.mkdir(parents=True, exist_ok=True)
    manifest = directory / "target.yaml"
    manifest.write_text(yaml.safe_dump(document), encoding="utf-8")
    return manifest


@pytest.mark.parametrize("value", ["mock", "test_instance"])
def test_a_target_marked_as_authorised_may_run(tmp_path: Path, value: str) -> None:
    assert require_authorized(_manifest(tmp_path, authorized_as=value)) == value


@pytest.mark.parametrize(
    ("value", "message"),
    [
        (None, "missing required key 'authorized_as'; state that the target is a"),
        ("production", "authorized_as must be mock or test_instance, not 'production'"),
        ("", "authorized_as must be mock or test_instance, not ''"),
    ],
)
def test_a_target_not_marked_as_authorised_is_refused_by_name(
    tmp_path: Path, value: str | None, message: str
) -> None:
    manifest = _manifest(tmp_path, authorized_as=value)

    with pytest.raises(ConfigError) as error:
        require_authorized(manifest)

    assert str(error.value).startswith(
        f"refusing to run the target: target 'demo' ({manifest.resolve()}): "
    )
    assert message in str(error.value)


def test_a_launch_is_refused_for_a_target_not_marked_as_authorised(
    tmp_path: Path,
) -> None:
    manifest = _manifest(tmp_path / "demo", authorized_as=None)

    with pytest.raises(ConfigError, match="refusing to run the target"):
        TargetLaunch.from_config(manifest, root=tmp_path, python=Path("python"))


def test_discover_s_start_refuses_the_target_before_it_starts_anything(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    manifest = _manifest(tmp_path / "demo", authorized_as=None)
    started: list[Any] = []
    monkeypatch.setattr(run_recipe, "start_safe_service", started.append)

    status = run_recipe.main(
        [
            "start",
            "--target-config",
            str(manifest),
            "--stage",
            "discover",
            "--port",
            "8888",
            "--state-dir",
            str(tmp_path / "state"),
            "--target-root",
            str(tmp_path),
            "--target-python",
            sys.executable,
        ]
    )

    assert status == 2
    assert started == []
    assert "refusing to run the target" in capsys.readouterr().err


def _strip_authorisation(pipe: Pipeline) -> Path:
    manifest = pipe.config.target_root / TARGET / "target.yaml"
    document = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    del document["authorized_as"]
    manifest.write_text(yaml.safe_dump(document), encoding="utf-8")
    return manifest


def test_a_run_against_a_target_not_marked_as_authorised_fails_before_any_stage(
    pipeline: Pipeline,  # noqa: F811
) -> None:
    _strip_authorisation(pipeline)

    with pytest.raises(SystemExit) as error:
        pipeline.run("--run-id", "refused")

    assert "missing required key 'authorized_as'" in str(error.value)
    assert "never a production system" in str(error.value)
    assert not (pipeline.runs / "refused").exists()
    assert pipeline.calls == []
