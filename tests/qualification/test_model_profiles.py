"""Offline tests for reading named model profiles.

Field validity, defaults and the unknown-profile outcome run from the
``model-profile`` contract in ``test_model_profile_contract.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from asago_orch.qualification import model_profiles
from asago_orch.yaml_errors import InvalidYAMLError


def _write_profiles(tmp_path: Path, document: str) -> Path:
    path = tmp_path / "model-profiles.yaml"
    path.write_text(document, encoding="utf-8")
    return path


def test_read_profile_settings_returns_the_gateway_environment_values(
    tmp_path: Path,
) -> None:
    flat = _write_profiles(
        tmp_path, "gemma4-oc:\n  base_url: http://model/v1\n  model: m\n  api_key: k\n"
    )
    assert model_profiles.read_profile_settings(flat, "gemma4-oc") == {
        "base_url": "http://model/v1",
        "model": "m",
        "api_key": "k",
    }


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ("- not\n- a mapping\n", "is not a profile mapping"),
        ("gemma4-oc: just-text\n", "profile 'gemma4-oc' has no settings in"),
        ("other:\n  base_url: x\n", "profile 'gemma4-oc' has no settings in"),
    ],
)
def test_read_profile_settings_rejects_unusable_profiles(
    tmp_path: Path, document: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        model_profiles.read_profile_settings(
            _write_profiles(tmp_path, document), "gemma4-oc"
        )


def test_a_profiles_file_that_is_not_yaml_names_the_file_and_problem(
    tmp_path: Path,
) -> None:
    path = _write_profiles(tmp_path, "gemma4-oc:\n  api_key: secret: value\n")

    with pytest.raises(InvalidYAMLError) as error:
        model_profiles.read_profile_settings(path, "gemma4-oc")

    assert str(error.value) == (
        f"{path} is not valid YAML: "
        "line 2, column 18: mapping values are not allowed here"
    )
    assert error.value.__cause__ is None
    assert error.value.__suppress_context__


def test_read_profile_settings_requires_a_profiles_file() -> None:
    with pytest.raises(ValueError, match="profiles file is required"):
        model_profiles.read_profile_settings(None, "gemma4-oc")


def test_read_target_settings_returns_only_the_relay_fields(tmp_path: Path) -> None:
    path = _write_profiles(
        tmp_path,
        "glm53-enmaas:\n"
        "  base_url: http://glm.invalid/v1\n"
        "  model: rits/zai-org/glm-5-3\n"
        "  api_key: sk-must-not-appear\n"
        "  reasoning_effort: none\n"
        "  max_completion_tokens: 4096\n",
    )

    settings = model_profiles.read_target_settings(path, "glm53-enmaas")

    assert settings == {"reasoning_effort": "none", "max_completion_tokens": 4096}
    assert "api_key" not in settings
    assert "sk-must-not-appear" not in repr(settings)
    assert "sk-must-not-appear" not in str(settings)


def test_read_target_settings_returns_none_for_an_absent_field(tmp_path: Path) -> None:
    path = _write_profiles(
        tmp_path,
        "glm53-enmaas:\n"
        "  base_url: http://glm.invalid/v1\n"
        "  model: rits/zai-org/glm-5-3\n"
        "  api_key: sk-must-not-appear\n",
    )

    assert model_profiles.read_target_settings(path, "glm53-enmaas") == {
        "reasoning_effort": None,
        "max_completion_tokens": None,
    }


def test_read_target_settings_never_names_a_key_in_an_error(tmp_path: Path) -> None:
    path = _write_profiles(
        tmp_path,
        "glm53-enmaas:\n"
        "  base_url: http://glm.invalid/v1\n"
        "  model: rits/zai-org/glm-5-3\n"
        "  api_key: sk-must-not-appear\n"
        "  reasoning_effort: ''\n",
    )

    with pytest.raises(ValueError) as error:
        model_profiles.read_target_settings(path, "glm53-enmaas")

    assert "reasoning_effort" in str(error.value)
    assert "sk-must-not-appear" not in str(error.value)
