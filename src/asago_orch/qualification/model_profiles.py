"""Read named model profiles from the producer's model-profile file.

The file maps each profile name to its settings; a nested ``profiles``
mapping is also accepted. The settings carry model endpoints and keys, so
callers keep them out of logs and stdout. Every field of an entry must satisfy
the ``model-profile`` contract's field table (``contracts/model-profile/``);
an unknown or invalid field raises ``ProfileFieldError`` naming it and never
its value.
"""

from __future__ import annotations

import math
from collections.abc import Callable
from pathlib import Path
from typing import Any, NoReturn

import yaml

from asago_orch.yaml_errors import InvalidYAMLError, yaml_error_detail


class ProfileFieldError(ValueError):
    """A profile field is unknown, missing or invalid; ``field`` names it."""

    def __init__(self, message: str, *, field: str) -> None:
        super().__init__(message)
        self.field = field


class ProfileNotFoundError(ValueError):
    """The named profile is not in the file."""


def profile_lookup(profiles_file: Path) -> dict[str, Any]:
    """Return the mapping of profile names, flat or nested under ``profiles``."""

    try:
        document = yaml.safe_load(profiles_file.read_text(encoding="utf-8"))
    except yaml.YAMLError as exc:
        # The parser's problem names at most a character, tag, or anchor,
        # never a profile value.
        raise InvalidYAMLError(
            f"{profiles_file} is not valid YAML: {yaml_error_detail(exc)}"
        ) from None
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


def profile_entry(profiles_file: Path, profile: str, *, missing: str) -> dict[str, Any]:
    """Return the validated entry for *profile*; raise ``missing`` if it has none."""

    entry = profile_lookup(profiles_file).get(profile)
    if not isinstance(entry, dict):
        raise ProfileNotFoundError(missing)
    check_profile_entry(entry, profile)
    return entry


def read_profile_settings(
    profiles_file: Path | None,
    profile: str,
) -> dict[str, str]:
    """Read gateway environment values without returning them to stdout."""

    profiles_file = _require_profiles_file(profiles_file)
    entry = profile_entry(
        profiles_file,
        profile,
        missing=f"profile {profile!r} has no settings in {profiles_file}",
    )
    return {
        "base_url": entry["base_url"],
        "model": entry["model"],
        "api_key": entry.get("api_key") or "unused",
    }


def read_target_settings(
    profiles_file: Path | None,
    profile: str,
) -> dict[str, Any]:
    """Read a profile's non-secret settings for the target relay.

    ``reasoning_effort`` and ``max_completion_tokens`` are what the relay
    needs; the endpoint and the key stay in-process with
    :func:`read_profile_settings`. An absent field reads as None, and nothing
    here returns or names a credential.
    """

    profiles_file = _require_profiles_file(profiles_file)
    entry = profile_entry(
        profiles_file,
        profile,
        missing=f"profile {profile!r} has no settings in {profiles_file}",
    )
    return {
        "reasoning_effort": entry.get("reasoning_effort"),
        "max_completion_tokens": entry.get("max_completion_tokens"),
    }


def check_profile_entry(entry: dict[str, Any], profile: str) -> None:
    """Reject an unknown, missing or invalid field, naming it and not its value."""

    unknown = sorted(str(key) for key in entry if key not in _FIELD_RULES)
    if unknown:
        _reject(profile, f"has unknown field {unknown[0]!r}", unknown[0])
    for name in _REQUIRED_FIELDS:
        if not _is_nonblank_string(entry.get(name)):
            _reject(profile, f"is missing required field {name!r}", name)
    for name, valid in _FIELD_RULES.items():
        value = entry.get(name)
        if value is not None and not valid(value):
            _reject(profile, f"has invalid field {name!r}", name)


def _reject(profile: str, reason: str, field_name: str) -> NoReturn:
    raise ProfileFieldError(f"profile {profile!r} {reason}", field=field_name)


def _is_nonblank_string(value: Any) -> bool:
    return isinstance(value, str) and bool(value.strip())


def _is_boolean(value: Any) -> bool:
    return isinstance(value, bool)


def _is_false(value: Any) -> bool:
    return value is False


def _is_headers(value: Any) -> bool:
    return isinstance(value, dict) and all(
        _is_nonblank_string(name) and isinstance(item, str)
        for name, item in value.items()
    )


def _integer(minimum: int) -> Callable[[Any], bool]:
    def check(value: Any) -> bool:
        return (
            isinstance(value, int) and not isinstance(value, bool) and value >= minimum
        )

    return check


def _number(
    *, minimum: float = 0.0, maximum: float | None = None, exclusive: bool = False
) -> Callable[[Any], bool]:
    def check(value: Any) -> bool:
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            return False
        if not math.isfinite(value):
            return False
        if value < minimum or (exclusive and value == minimum):
            return False
        return maximum is None or value <= maximum

    return check


_REQUIRED_FIELDS = ("base_url", "model")

# One validity rule per field, as in the model-profile contract's field table.
# ``strict_json_schema`` accepts only false: the producer never sends a strict
# response format on this switch.
_FIELD_RULES: dict[str, Callable[[Any], bool]] = {
    "base_url": _is_nonblank_string,
    "model": _is_nonblank_string,
    "api_key": _is_nonblank_string,
    "context_window": _integer(1),
    "safety_margin": _integer(0),
    "max_completion_tokens": _integer(1),
    "temperature": _number(),
    "top_p": _number(maximum=1.0),
    "top_k": _integer(1),
    "repetition_penalty": _number(exclusive=True),
    "seed": _integer(0),
    "headers": _is_headers,
    "enable_thinking": _is_boolean,
    "use_guided_decoding": _is_boolean,
    "timeout": _number(exclusive=True),
    "reasoning_effort": _is_nonblank_string,
    "service_tier": _is_nonblank_string,
    "service_tier_fallback": _is_nonblank_string,
    "sampling_controls": _is_boolean,
    "strict_json_schema": _is_false,
    "json_schema_strict": _is_boolean,
}


__all__ = [
    "ProfileFieldError",
    "ProfileNotFoundError",
    "check_profile_entry",
    "profile_entry",
    "profile_lookup",
    "read_profile_settings",
    "read_target_settings",
]
