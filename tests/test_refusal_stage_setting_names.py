"""The loader refuses stage settings that name an older setting name.

Stage settings once had other names, and the stage that read one noticed it
only when it ran. The loader now refuses every older name at load, naming it,
its stage and its current key, so a configuration that carries one fails
before any stage runs. One cell covers each older name: the five of the
discover stage, the profiles-file name of the execute stage (its own settings
and its nested judge mapping) and of a third stage, and the local overlay,
which merges into the base document before the loader parses it.
"""

from __future__ import annotations

from pathlib import Path

import pytest
from config_keys import CONFIG_KEYS_YAML

from asago_orch.config import ConfigError, load_config

_STAGE_DOCUMENT = (
    """
version: 1
"""
    + CONFIG_KEYS_YAML
    + """repositories:
  producer:
    package: p
    path: ../p
    interpreter: .venv/bin/python
  consumer:
    package: c
    path: ../c
    interpreter: .venv/bin/python
  target:
    package: t
    path: ../t
    interpreter: .venv/bin/python
stages:
  - id: {stage_id}
    owner: producer
    mode: subprocess
    argv: ["{{python:producer}}", "-m", "p"]
{settings}"""
)


def _write(tmp_path: Path, stage_id: str, settings: str) -> Path:
    directory = tmp_path / "config"
    directory.mkdir(parents=True, exist_ok=True)
    path = directory / "projects.yaml"
    path.write_text(
        _STAGE_DOCUMENT.format(stage_id=stage_id, settings=settings),
        encoding="utf-8",
    )
    return path


def _judge_settings() -> str:
    return (
        "    settings:\n"
        "      judge:\n"
        "        profile: luna\n"
        "        model_profiles_file: p.yaml\n"
    )


@pytest.mark.parametrize(
    ("stage_id", "settings", "message"),
    [
        (
            "discover",
            "    settings:\n      query_profile: luna\n",
            "stage 'discover' setting 'query_profile' is no longer read; "
            "use 'capture_query_profile'",
        ),
        (
            "discover",
            "    settings:\n      target_model_profile: luna\n",
            "stage 'discover' setting 'target_model_profile' is no longer "
            "read; use 'gateway_profile'",
        ),
        (
            "discover",
            "    settings:\n      profile: luna\n",
            "stage 'discover' setting 'profile' is no longer read; "
            "use 'discovery_profile'",
        ),
        (
            "discover",
            "    settings:\n      model_profiles_file: p.yaml\n",
            "stage 'discover' setting 'model_profiles_file' is no longer "
            "read; use 'profiles_file'",
        ),
        (
            "discover",
            "    settings:\n      mode: full\n",
            "stage 'discover' setting 'mode' is no longer read; use 'discovery_mode'",
        ),
        (
            "execute",
            "    settings:\n      model_profiles_file: p.yaml\n",
            "stage 'execute' setting 'model_profiles_file' is no longer "
            "read; use 'profiles_file'",
        ),
        (
            "execute",
            _judge_settings(),
            "stage 'execute judge' setting 'model_profiles_file' is no "
            "longer read; use 'profiles_file'",
        ),
        (
            "generate",
            "    settings:\n      model_profiles_file: p.yaml\n",
            "stage 'generate' setting 'model_profiles_file' is no longer "
            "read; use 'profiles_file'",
        ),
    ],
)
def test_a_stage_setting_with_an_older_name_is_refused(
    tmp_path: Path, stage_id: str, settings: str, message: str
) -> None:
    config_path = _write(tmp_path, stage_id, settings)

    with pytest.raises(ConfigError) as caught:
        load_config(config_path)

    assert str(caught.value) == message


def test_a_local_overlay_cannot_add_an_older_setting_name(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config_path = _write(tmp_path, "discover", "")
    (config_path.parent / "projects.local.yaml").write_text(
        "stages:\n"
        "  - id: discover\n"
        "    owner: producer\n"
        "    mode: subprocess\n"
        '    argv: ["python"]\n'
        "    settings:\n"
        "      query_profile: luna\n",
        encoding="utf-8",
    )
    monkeypatch.setattr("asago_orch.config.default_config_path", lambda: config_path)

    with pytest.raises(ConfigError) as caught:
        load_config()

    assert str(caught.value) == (
        "stage 'discover' setting 'query_profile' is no longer read; "
        "use 'capture_query_profile'"
    )


def test_the_current_discover_setting_names_still_load(tmp_path: Path) -> None:
    settings = (
        "    settings:\n"
        "      discovery_profile: luna\n"
        "      capture_query_profile: luna\n"
        "      gateway_profile: gemma4-oc\n"
        "      profiles_file: p.yaml\n"
        "      discovery_mode: full\n"
    )
    config_path = _write(tmp_path, "discover", settings)

    config = load_config(config_path)

    assert config.stage("discover").settings == {
        "discovery_profile": "luna",
        "capture_query_profile": "luna",
        "gateway_profile": "gemma4-oc",
        "profiles_file": "p.yaml",
        "discovery_mode": "full",
    }


def test_the_current_judge_profiles_file_still_loads(tmp_path: Path) -> None:
    settings = (
        "    settings:\n"
        "      profile: luna\n"
        "      profiles_file: p.yaml\n"
        "      judge:\n"
        "        profile: luna\n"
        "        profiles_file: judge.yaml\n"
    )
    config_path = _write(tmp_path, "execute", settings)

    config = load_config(config_path)

    assert config.stage("execute").settings["judge"] == {
        "profile": "luna",
        "profiles_file": "judge.yaml",
    }
