"""Read named model profiles from the producer's model-profile file.

The file maps each profile name to its settings; a nested ``profiles``
mapping is also accepted. The settings carry model endpoints and keys, so
callers keep them out of logs and stdout.
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml

DEFAULT_PROFILE = "gemma4-oc"


def profile_lookup(profiles_file: Path) -> dict[str, Any]:
    """Return the mapping of profile names, flat or nested under ``profiles``."""

    document = yaml.safe_load(profiles_file.read_text(encoding="utf-8"))
    if not isinstance(document, dict):
        raise ValueError(f"{profiles_file} is not a profile mapping")
    nested = document.get("profiles")
    return nested if isinstance(nested, dict) else document


def _require_profiles_file(profiles_file: Path | None) -> Path:
    if profiles_file is None:
        raise ValueError(
            "profiles file is required; pass --profiles-file with the producer "
            "config/model-profiles.yaml path"
        )
    return Path(profiles_file)


def _profile_entry(
    profiles_file: Path | None, profile: str, missing: str
) -> tuple[dict[str, Any], str]:
    """Return a profile's settings and its non-empty ``base_url``.

    ``missing`` names what an absent profile lacks in the error message.
    """
    profiles_file = _require_profiles_file(profiles_file)
    entry = profile_lookup(profiles_file).get(profile)
    if not isinstance(entry, dict):
        raise ValueError(f"profile {profile!r} has no {missing} in {profiles_file}")
    base_url = entry.get("base_url")
    if not isinstance(base_url, str) or not base_url.strip():
        raise ValueError(f"profile {profile!r} base_url is empty")
    return entry, base_url


def read_profile_base_url(
    profiles_file: Path | None = None,
    profile: str = DEFAULT_PROFILE,
) -> str:
    """Return a profile's ``base_url`` without logging it."""

    return _profile_entry(profiles_file, profile, "base_url")[1]


def read_profile_settings(
    profiles_file: Path | None = None,
    profile: str = DEFAULT_PROFILE,
) -> dict[str, str]:
    """Read gateway environment values without returning them to stdout."""

    entry, base_url = _profile_entry(profiles_file, profile, "settings")
    return {
        "base_url": base_url,
        "model": str(entry.get("model") or ""),
        "api_key": str(entry.get("api_key") or "unused"),
    }


__all__ = [
    "DEFAULT_PROFILE",
    "profile_lookup",
    "read_profile_base_url",
    "read_profile_settings",
]
