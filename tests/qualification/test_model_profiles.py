"""Offline tests for reading named model profiles."""

from __future__ import annotations

from pathlib import Path

import pytest

from asago_orch.qualification import model_profiles


def _write_profiles(tmp_path: Path, document: str) -> Path:
    path = tmp_path / "model-profiles.yaml"
    path.write_text(document, encoding="utf-8")
    return path


def test_read_profile_settings_reads_flat_and_nested_profiles(tmp_path: Path) -> None:
    flat = _write_profiles(
        tmp_path, "gemma4-oc:\n  base_url: http://model/v1\n  model: m\n  api_key: k\n"
    )
    assert model_profiles.read_profile_settings(flat, "gemma4-oc") == {
        "base_url": "http://model/v1",
        "model": "m",
        "api_key": "k",
    }

    nested = _write_profiles(
        tmp_path, "profiles:\n  local:\n    base_url: http://nested/v1\n"
    )
    settings = model_profiles.read_profile_settings(nested, "local")
    assert settings["base_url"] == "http://nested/v1"


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ("- not\n- a mapping\n", "is not a profile mapping"),
        ("other:\n  base_url: x\n", "profile 'gemma4-oc' has no settings in"),
        ("gemma4-oc: just-text\n", "profile 'gemma4-oc' has no settings in"),
        ("gemma4-oc:\n  base_url: '  '\n", "profile 'gemma4-oc' base_url is empty"),
        ("gemma4-oc:\n  model: m\n", "profile 'gemma4-oc' base_url is empty"),
    ],
)
def test_read_profile_settings_rejects_unusable_profiles(
    tmp_path: Path, document: str, message: str
) -> None:
    with pytest.raises(ValueError, match=message):
        model_profiles.read_profile_settings(
            _write_profiles(tmp_path, document), "gemma4-oc"
        )


def test_read_profile_settings_requires_a_profiles_file() -> None:
    with pytest.raises(ValueError, match="profiles file is required"):
        model_profiles.read_profile_settings(None, "gemma4-oc")


def test_read_profile_settings_fills_model_and_key_defaults(tmp_path: Path) -> None:
    path = _write_profiles(
        tmp_path, "profiles:\n  local:\n    base_url: http://nested/v1\n"
    )
    assert model_profiles.read_profile_settings(path, "local") == {
        "base_url": "http://nested/v1",
        "model": "",
        "api_key": "unused",
    }
    with pytest.raises(ValueError, match="profile 'gemma4-oc' has no settings in"):
        model_profiles.read_profile_settings(path, "gemma4-oc")
