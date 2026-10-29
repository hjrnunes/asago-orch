"""Value-free fingerprints of the model profiles a stage resolves.

A stage attempt depends on the profile entry it reads, not only on the
profile name in its command line. These helpers find the selected profile
names and reduce each resolved entry to a digest, so the loop guard can tell
attempts under different model settings apart. Nothing returned here carries
a profile value: secrets, URLs, and model names stay in the profiles file.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import yaml

# Field names whose values are credentials. They are left out of the digest so
# rotating a key does not make an otherwise identical attempt look new.
_SECRET_MARKERS = ("key", "token", "secret", "password", "auth", "cookie")

# The credential fields of a profile entry: the only one the model-profile
# contract's field table (model-profile-v1/fields.json) defines.
CREDENTIAL_FIELDS = frozenset({"api_key"})

# Flags that end in "profile" but select something other than a model profile.
_NON_MODEL_PROFILE_FLAGS = frozenset({"--target-profile"})
PROFILES_FILE_FLAGS = frozenset({"--profiles-file", "--profiles"})

ProfileSelection = tuple[str, Path]


def is_model_profile_flag(flag: str) -> bool:
    """Return whether a command-line flag selects a named model profile."""

    if flag in _NON_MODEL_PROFILE_FLAGS:
        return False
    return flag == "--profile" or (flag.startswith("--") and flag.endswith("-profile"))


def argv_profile_names(argv: Sequence[str]) -> dict[str, str]:
    """Return the last value of every model-profile flag in ``argv``.

    The last occurrence wins because argparse keeps the last value of a
    repeated option, which is how ``--profile`` overrides the configured one.
    """

    names: dict[str, str] = {}
    for index, flag in enumerate(argv[:-1]):
        if is_model_profile_flag(str(flag)):
            names[str(flag)] = str(argv[index + 1])
    return names


def argv_profiles_files(argv: Sequence[str]) -> list[str]:
    """Return every profiles-file value in ``argv``, in argument order.

    Both ``--profiles-file VALUE`` and ``--profiles-file=VALUE`` count, for
    each flag of :data:`PROFILES_FILE_FLAGS`.
    """

    found: list[str] = []
    previous: str | None = None
    for part in (str(value) for value in argv):
        flag, equals, value = part.partition("=")
        if equals and flag in PROFILES_FILE_FLAGS:
            found.append(value)
        elif previous in PROFILES_FILE_FLAGS:
            found.append(part)
        previous = part
    return found


def argv_profiles_file(argv: Sequence[str]) -> str | None:
    """Return the last profiles-file value in ``argv``, in either form, if any.

    The last one wins because argparse keeps the last value of a repeated
    option, whichever form each occurrence takes.
    """

    found = argv_profiles_files(argv)
    return found[-1] if found else None


def _is_secret(name: Any) -> bool:
    lowered = str(name).lower()
    return any(marker in lowered for marker in _SECRET_MARKERS)


def _without_secrets(value: Any) -> Any:
    if isinstance(value, Mapping):
        return {
            str(key): _without_secrets(item)
            for key, item in value.items()
            if not _is_secret(key)
        }
    if isinstance(value, list):
        return [_without_secrets(item) for item in value]
    return value


def _load(path: Path, cache: dict[Path, Any]) -> Any:
    if path not in cache:
        try:
            cache[path] = yaml.safe_load(path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            cache[path] = FileNotFoundError
        except (OSError, UnicodeError, yaml.YAMLError):
            cache[path] = ValueError
    return cache[path]


def profile_entry_fingerprint(
    name: str,
    path: Path,
    cache: dict[Path, Any] | None = None,
) -> dict[str, Any]:
    """Return the profile name and a digest of its entry without secrets."""

    raw = _load(Path(path), {} if cache is None else cache)
    if raw is FileNotFoundError:
        return {"name": name, "entry_sha256": None, "status": "missing_file"}
    if raw is ValueError or not isinstance(raw, Mapping):
        return {"name": name, "entry_sha256": None, "status": "invalid_file"}
    entry = raw.get(name)
    if entry is None:
        return {"name": name, "entry_sha256": None, "status": "missing_entry"}
    canonical = json.dumps(
        _without_secrets(entry),
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return {"name": name, "entry_sha256": hashlib.sha256(canonical).hexdigest()}


def _entry_without_credentials(entry: Any) -> Any:
    """Return one profile entry less its credential fields; a non-entry as is."""

    if not isinstance(entry, Mapping):
        return entry
    return {
        str(field): value
        for field, value in entry.items()
        if field not in CREDENTIAL_FIELDS
    }


def _profiles_without_credentials(document: Mapping[Any, Any]) -> dict[str, Any]:
    """Return a profiles document with credentials stripped per file shape.

    Credentials are fields of a profile entry, so only entries are stripped,
    never a container of entries. Every top-level key but ``profiles`` is a
    flat entry (the producer reads the file flat). A ``profiles`` mapping
    holds the nested entries the consumer and orch read; each keeps its name,
    ``api_key`` included, and loses only its own credential fields. A scalar
    credential beside them is dropped too: the producer reads ``profiles`` as
    one more flat entry, whose scalar ``api_key`` is a credential, while no
    nested reader takes a scalar for a profile.
    """

    stripped = {
        str(name): _entry_without_credentials(entry) for name, entry in document.items()
    }
    nested = document.get("profiles")
    if isinstance(nested, Mapping):
        stripped["profiles"] = {
            str(name): _entry_without_credentials(entry)
            for name, entry in nested.items()
            if isinstance(entry, Mapping) or name not in CREDENTIAL_FIELDS
        }
    return stripped


def profiles_file_digest(path: Path) -> str:
    """Return a digest of a whole profiles file without its credentials.

    Every profile and every field counts except each profile entry's
    credential fields (:data:`CREDENTIAL_FIELDS`, matched by exact name), in
    the flat shape and in the one nested under ``profiles``
    (:func:`_profiles_without_credentials`), so any change to a model
    setting changes the digest while a rotated key does not. Profile names
    are never dropped, ``api_key`` included. A file that is not a YAML
    mapping is digested as bytes; a missing or unreadable file raises
    :class:`OSError`.
    """

    raw = Path(path).read_bytes()
    try:
        document = yaml.safe_load(raw.decode("utf-8"))
    except (UnicodeError, yaml.YAMLError):
        document = None
    if not isinstance(document, Mapping):
        return hashlib.sha256(raw).hexdigest()
    canonical = json.dumps(
        _profiles_without_credentials(document),
        ensure_ascii=True,
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    ).encode("utf-8")
    return hashlib.sha256(canonical).hexdigest()


def profile_fingerprint(
    selections: Mapping[str, ProfileSelection],
) -> dict[str, dict[str, Any]]:
    """Fingerprint every selected profile, keyed by its selecting role."""

    cache: dict[Path, Any] = {}
    return {
        role: profile_entry_fingerprint(name, path, cache)
        for role, (name, path) in sorted(selections.items())
    }


__all__ = [
    "CREDENTIAL_FIELDS",
    "PROFILES_FILE_FLAGS",
    "ProfileSelection",
    "argv_profile_names",
    "argv_profiles_file",
    "argv_profiles_files",
    "is_model_profile_flag",
    "profile_entry_fingerprint",
    "profile_fingerprint",
    "profiles_file_digest",
]
