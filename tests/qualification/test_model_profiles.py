"""Offline tests for reading named model profiles.

Field validity, defaults and the unknown-profile outcome run from the
``model-profile`` contract in ``test_model_profile_contract.py``.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from asago_orch.qualification import model_profiles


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


def test_read_profile_settings_requires_a_profiles_file() -> None:
    with pytest.raises(ValueError, match="profiles file is required"):
        model_profiles.read_profile_settings(None, "gemma4-oc")
