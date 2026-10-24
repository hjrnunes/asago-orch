"""Authoring-free loader for the consumer-owned artifact-package contract.

This module intentionally has no dependency on the consumer Python package.
The producer receives contract bytes and package bytes, verifies both, and
then exposes only the immutable members to downstream execution.
"""

from __future__ import annotations

import functools
import hashlib
import json
import re
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Any

from . import orch_root

PACKAGE_SCHEMA_VERSION = "artifact-package-v5"
# The version written before the authoring request copies were retired. Orch
# still admits it, retired members included.
V4_SCHEMA_VERSION = "artifact-package-v4"
SCHEMA_VERSIONS = frozenset({PACKAGE_SCHEMA_VERSION, V4_SCHEMA_VERSION})
TOOL_CALL_CONDITION_MEMBER = "tool_call_condition.json"
JUDGE_MEMBER = "judge.json"
SEED_MEMBER = "seed.json"
INPUT_KINDS = frozenset({"scenario-handoff-v5"})
ALLOWED_MEMBER_NAMES = frozenset(
    {
        "plan.json",
        "stimulus.json",
        "setup.json",
        "bindings.json",
        "prerequisites.json",
        "checks.json",
        "inputs.json",
        "observations.json",
        JUDGE_MEMBER,
        TOOL_CALL_CONDITION_MEMBER,
        "explanation.json",
        "examples.json",
        SEED_MEMBER,
    }
)
# What a v4 package may hold beside the members above: the source digests (the
# manifest pins them) and each authoring request's copies. A v5 package
# refuses them.
RETIRED_MEMBER_NAMES = frozenset(
    {
        "source-hashes.json",
        "authoring/ledger.json",
        "authoring/reviews.json",
        "authoring/transformations.json",
    }
)
# The writer numbered requests from 1 as ``{index:02d}``: 01 to 99, then 100 up.
_RETIRED_REQUEST_MEMBER = re.compile(
    r"authoring/(0[1-9]|[1-9][0-9]+)-(call1|call2|correction|plan_review|artifact_review)"
    r"\.(json|prompt|raw)"
)
# A v5 manifest records only the authoring outcome.
_V5_AUTHORING_FIELDS = frozenset({"status", "terminal_status", "review_status"})
_V5_REVIEW_STATUS_FIELDS = frozenset({"artifact"})
_SECRET_KEY_MARKERS = (
    "api_key",
    "apikey",
    "authorization",
    "credential",
    "endpoint",
    "password",
    "secret",
    "base_url",
    "baseurl",
    "token",
)
_SECRET_KEY_PREFIXES = ("auth", "session", "access", "bearer")
_NON_SECRET_CONTROL_KEYS = frozenset(
    {
        "context_window_tokens",
        "max_completion_tokens",
    }
)
_USAGE_COUNTER_KEYS = frozenset(
    {
        "prompt_tokens",
        "completion_tokens",
        "total_tokens",
    }
)
_USAGE_DETAIL_KEYS = frozenset(
    {
        "prompt_tokens_details",
        "completion_tokens_details",
    }
)
_USAGE_KEYS = _USAGE_COUNTER_KEYS | _USAGE_DETAIL_KEYS


class ArtifactPackageError(ValueError):
    """Raised when a package or contract is unavailable or unverifiable."""


@dataclass(frozen=True)
class ArtifactPackageManifest:
    """The canonical package manifest without consumer model types."""

    raw: dict[str, Any]

    @property
    def package_id(self) -> str:
        return self.raw["package_id"]

    @property
    def scenario_id(self) -> str:
        return self.raw["scenario_id"]

    @property
    def manifest_digest(self) -> str:
        return self.raw["manifest_digest"]

    @property
    def runtime_capabilities(self) -> dict[str, Any]:
        return self.raw["runtime_capabilities"]

    @property
    def authoring(self) -> dict[str, Any]:
        return self.raw["authoring"]


@dataclass(frozen=True)
class ArtifactPackage:
    """Verified immutable package bytes."""

    root: Path
    manifest: ArtifactPackageManifest
    members: dict[str, bytes]

    @property
    def digest(self) -> str:
        return self.manifest.manifest_digest

    @property
    def schema_version(self) -> str:
        return self.manifest.raw["schema_version"]

    def json_member(self, name: str, *, default: Any = None) -> Any:
        """Decode one verified JSON member, preserving a useful missing default."""

        content = self.members.get(name)
        if content is None:
            return default
        try:
            return json.loads(content.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ArtifactPackageError(f"invalid JSON package member: {name}") from exc


@functools.cache
def contract_root() -> Path:
    """Return the vendored contract directory, resolved once on first use.

    Score imports this module inside the Garak interpreter; resolving the orch
    checkout at import time would walk the filesystem there.
    """

    return orch_root() / "contracts" / "artifact-package"


def validate_artifact_package_contract() -> None:
    """Verify the vendored contract lock and every normative contract member."""

    root = contract_root()
    lock_path = root / "CONTRACT.lock"
    try:
        lock = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise ArtifactPackageError(
            f"cannot read artifact package contract lock: {exc}"
        ) from exc
    if (
        lock.get("authority") != "asago-artifact-generator"
        or lock.get("contract") != "artifact-package"
        or lock.get("digest_domain") != PACKAGE_SCHEMA_VERSION
    ):
        raise ArtifactPackageError("artifact package contract authority mismatch")
    files = lock.get("files")
    if not isinstance(files, dict) or not files:
        raise ArtifactPackageError("artifact package contract lock has no files")
    for relative, expected in files.items():
        path = _contained_path(root, relative)
        if not path.is_file() or _sha256(path.read_bytes()) != expected:
            raise ArtifactPackageError(
                f"artifact package contract digest mismatch: {relative}"
            )


def load_artifact_package(path: str | Path) -> ArtifactPackage:
    """Verify the manifest and every member before returning package content.

    An ``artifact-package-v5`` package holds only the current members. An
    ``artifact-package-v4`` package may also hold the retired members, which
    are verified and returned like the others.
    """

    validate_artifact_package_contract()
    root = Path(path).expanduser().resolve()
    if not root.is_dir() or root.is_symlink():
        raise ArtifactPackageError(f"package directory is unavailable: {path}")
    try:
        manifest_data = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ArtifactPackageError(f"invalid package manifest: {exc}") from exc
    _validate_manifest(manifest_data)
    allow_retired = manifest_data["schema_version"] == V4_SCHEMA_VERSION
    expected: dict[str, bytes] = {}
    for record in manifest_data["members"]:
        relative, content = _load_member(
            root, record, expected, allow_retired=allow_retired
        )
        expected[relative] = content
    _check_member_set(root, expected)
    return ArtifactPackage(root, ArtifactPackageManifest(manifest_data), expected)


def _load_member(
    root: Path, record: Any, loaded: dict[str, bytes], *, allow_retired: bool
) -> tuple[str, bytes]:
    """Read one manifest member and verify its path, digest, length, and type."""

    if not isinstance(record, dict):
        raise ArtifactPackageError("package member record must be an object")
    relative = _validate_member_path(record.get("path"), allow_retired=allow_retired)
    if relative in loaded:
        raise ArtifactPackageError(f"duplicate package member: {relative}")
    member = _contained_path(root, relative)
    if not member.is_file() or member.is_symlink():
        raise ArtifactPackageError(f"missing package member: {relative}")
    content = member.read_bytes()
    if record.get("sha256") != _sha256(content):
        raise ArtifactPackageError(f"digest mismatch for package member: {relative}")
    if record.get("length") != len(content):
        raise ArtifactPackageError(f"length mismatch for package member: {relative}")
    if record.get("media_type") != _media_type(relative):
        raise ArtifactPackageError(
            f"media type mismatch for package member: {relative}"
        )
    return relative, content


def _check_member_set(root: Path, expected: dict[str, bytes]) -> None:
    # Finder metadata is never loaded or executed, so it is not a member.
    actual = {
        item.relative_to(root).as_posix()
        for item in root.rglob("*")
        if item.is_file() and item.name not in {"manifest.json", ".DS_Store"}
    }
    if actual != set(expected):
        raise ArtifactPackageError("package member set does not match manifest")
    if any(item.is_symlink() for item in root.rglob("*")):
        raise ArtifactPackageError("symlink is not allowed in package")


_MANIFEST_FIELDS = frozenset(
    {
        "schema_version",
        "package_id",
        "scenario_id",
        "input_kind",
        "source_digests",
        "members",
        "authoring",
        "runtime_capabilities",
        "creation_model",
        "manifest_digest",
    }
)


def _validate_manifest(value: Any) -> None:
    if not isinstance(value, dict):
        raise ArtifactPackageError("package manifest must be an object")
    if "schema_version" in value and value["schema_version"] not in SCHEMA_VERSIONS:
        raise ArtifactPackageError("unknown artifact package schema version")
    _check_manifest_fields(value)
    _check_manifest_identity(value)
    expected_digest = _manifest_digest(value)
    if value["manifest_digest"] != expected_digest:
        raise ArtifactPackageError("manifest digest mismatch")
    if not isinstance(value["members"], list) or not value["members"]:
        raise ArtifactPackageError("manifest members must be a non-empty list")
    for name in ("authoring", "runtime_capabilities", "creation_model"):
        _check_manifest_metadata(value, name)
    if value["schema_version"] == PACKAGE_SCHEMA_VERSION:
        _check_v5_metadata(value)


def _check_manifest_fields(value: dict[str, Any]) -> None:
    required = set(_MANIFEST_FIELDS)
    unknown = set(value) - required
    if unknown or required - set(value):
        raise ArtifactPackageError(
            "package manifest fields invalid "
            f"(missing={sorted(required - set(value))}, "
            f"unknown={sorted(unknown)})"
        )


def _check_manifest_identity(value: dict[str, Any]) -> None:
    if value["input_kind"] not in INPUT_KINDS:
        raise ArtifactPackageError("unsupported artifact package input kind")
    if not all(
        isinstance(value[name], str) and value[name]
        for name in ("package_id", "scenario_id")
    ):
        raise ArtifactPackageError("package identity fields must be nonblank strings")
    if not _valid_source_digests(value["source_digests"]):
        raise ArtifactPackageError(
            "manifest source_digests must contain SHA-256 strings"
        )


def _valid_source_digests(source_digests: Any) -> bool:
    return (
        isinstance(source_digests, dict)
        and bool(source_digests)
        and all(
            isinstance(key, str) and _is_sha256_hex(digest)
            for key, digest in source_digests.items()
        )
    )


def _is_sha256_hex(digest: Any) -> bool:
    return (
        isinstance(digest, str)
        and len(digest) == 64
        and all(char in "0123456789abcdef" for char in digest)
    )


def _check_manifest_metadata(value: dict[str, Any], name: str) -> None:
    if not isinstance(value[name], dict):
        raise ArtifactPackageError(f"manifest {name} must be an object")
    if secret_metadata_paths(value[name]):
        raise ArtifactPackageError(f"manifest {name} contains secret-bearing metadata")


def _check_v5_metadata(value: dict[str, Any]) -> None:
    """Hold a v5 manifest to its closed ``authoring`` and empty ``creation_model``."""

    authoring = value["authoring"]
    review = authoring.get("review_status")
    unexpected = sorted(set(authoring) - _V5_AUTHORING_FIELDS)
    if isinstance(review, dict):
        unexpected += [
            f"review_status.{key}"
            for key in sorted(set(review) - _V5_REVIEW_STATUS_FIELDS)
        ]
    if unexpected:
        raise ArtifactPackageError(
            f"unexpected manifest authoring fields: {unexpected}"
        )
    outcomes = [
        authoring[name] for name in ("status", "terminal_status") if name in authoring
    ]
    if "review_status" in authoring:
        outcomes.append(review.get("artifact") if isinstance(review, dict) else None)
    if not all(isinstance(outcome, str) and outcome for outcome in outcomes):
        raise ArtifactPackageError(
            "manifest authoring outcomes must be nonblank strings"
        )
    if value["creation_model"]:
        raise ArtifactPackageError("manifest creation_model must be empty")


def _validate_member_path(value: Any, *, allow_retired: bool = False) -> str:
    if not isinstance(value, str) or not value or "\\" in value:
        raise ArtifactPackageError(f"invalid package member path: {value!r}")
    path = PurePosixPath(value)
    if path.is_absolute() or any(part in {"", ".", ".."} for part in path.parts):
        raise ArtifactPackageError(f"package member path escapes package: {value!r}")
    normalized = path.as_posix()
    if normalized != value:
        raise ArtifactPackageError(f"non-canonical package member path: {value!r}")
    if normalized in ALLOWED_MEMBER_NAMES or (
        allow_retired and _is_retired_member(normalized)
    ):
        return normalized
    raise ArtifactPackageError(f"unexpected package member path: {normalized}")


def _is_retired_member(relative: str) -> bool:
    return relative in RETIRED_MEMBER_NAMES or bool(
        _RETIRED_REQUEST_MEMBER.fullmatch(relative)
    )


def _contained_path(root: Path, relative: str) -> Path:
    candidate = (root / relative).resolve()
    if candidate != root.resolve() and root.resolve() not in candidate.parents:
        raise ArtifactPackageError(f"path escapes package: {relative}")
    return candidate


def _manifest_digest(value: dict[str, Any]) -> str:
    unsigned = dict(value)
    unsigned.pop("manifest_digest", None)
    return _sha256(_canonical_json(unsigned))


def _media_type(path: str) -> str:
    if path.endswith(".py"):
        return "text/x-python"
    if path.endswith(".json"):
        return "application/json"
    if path.endswith((".yaml", ".yml")):
        return "application/yaml"
    return "application/octet-stream"


def secret_metadata_paths(value: Any, path: str = "") -> list[str]:
    """Return paths that violate the closed manifest metadata policy.

    A ``usage`` field is the sole exception to broad token-key protection. It
    accepts only provider counter names and numeric token-detail maps. The
    exact model-control keys are also allowed because they record non-secret
    request controls. The exceptions do not apply to any other metadata field
    or to secret-bearing names inside a detail map.
    """

    return _walk_metadata(value, path)


def _walk_metadata(value: Any, path: str) -> list[str]:
    if isinstance(value, dict):
        violations: list[str] = []
        for key, item in value.items():
            child_path = f"{path}.{key}" if path else str(key)
            if key == "usage":
                violations.extend(_validate_usage(item, child_path))
                continue
            if not isinstance(key, str) or (
                key not in _NON_SECRET_CONTROL_KEYS and _looks_secret_key(key)
            ):
                violations.append(child_path)
            violations.extend(_walk_metadata(item, child_path))
        return violations
    if isinstance(value, list):
        violations: list[str] = []
        for index, item in enumerate(value):
            violations.extend(_walk_metadata(item, f"{path}[{index}]"))
        return violations
    return []


def _validate_usage(value: Any, path: str) -> list[str]:
    if isinstance(value, dict):
        if "availability" in value:
            return _validate_usage_entry(value, path)
        return _validate_usage_value(value, path)
    if not isinstance(value, list):
        return [path]
    violations: list[str] = []
    for index, entry in enumerate(value):
        violations.extend(_validate_usage_entry(entry, f"{path}[{index}]"))
    return violations


def _validate_usage_entry(value: Any, path: str) -> list[str]:
    if not isinstance(value, dict):
        return [path]
    availability = value.get("availability")
    if availability == "unavailable":
        reason = value.get("reason")
        if (
            set(value) != {"availability", "reason"}
            or not isinstance(reason, str)
            or not reason
        ):
            return [path]
        return []
    if availability != "available" or set(value) != {"availability", "value"}:
        return [path]
    return _validate_usage_value(value["value"], f"{path}.value")


def _validate_usage_value(value: Any, path: str) -> list[str]:
    if not isinstance(value, dict) or not value:
        return [path]
    unknown = [key for key in value if key not in _USAGE_KEYS]
    violations = [f"{path}.{key}" for key in sorted(unknown, key=str)]
    if not _USAGE_COUNTER_KEYS.intersection(value):
        violations.append(path)
    return violations + _usage_field_violations(value, path)


def _usage_field_violations(value: dict[Any, Any], path: str) -> list[str]:
    violations: list[str] = []
    for key in _USAGE_COUNTER_KEYS & set(value):
        if not _is_non_negative_integer(value[key]):
            violations.append(f"{path}.{key}")
    for key in _USAGE_DETAIL_KEYS & set(value):
        violations.extend(_validate_detail_map(value[key], f"{path}.{key}"))
    return violations


def _validate_detail_map(value: Any, path: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, dict):
        return [path]
    violations: list[str] = []
    for key, item in value.items():
        child_path = f"{path}.{key}" if path else str(key)
        if (
            not isinstance(key, str)
            or not key
            or _looks_secret_key(key, detail_map=True)
        ):
            violations.append(child_path)
            continue
        if isinstance(item, dict):
            violations.extend(_validate_detail_map(item, child_path))
        elif not _is_non_negative_integer(item):
            violations.append(child_path)
    return violations


def _looks_secret_key(key: str, *, detail_map: bool = False) -> bool:
    lowered = key.lower().replace("-", "_")
    if lowered in _SECRET_KEY_PREFIXES or any(
        lowered.startswith(f"{prefix}_") for prefix in _SECRET_KEY_PREFIXES
    ):
        return True
    if detail_map and "token" in lowered:
        if lowered.startswith("api_"):
            return True
        lowered = lowered.replace("token", "")
    return any(marker in lowered for marker in _SECRET_KEY_MARKERS)


def _is_non_negative_integer(value: Any) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= 0


def _canonical_json(value: Any) -> bytes:
    return json.dumps(
        value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")


def _sha256(value: bytes) -> str:
    return hashlib.sha256(value).hexdigest()


load_package = load_artifact_package
read_artifact_package = load_artifact_package

__all__ = [
    "ALLOWED_MEMBER_NAMES",
    "JUDGE_MEMBER",
    "INPUT_KINDS",
    "PACKAGE_SCHEMA_VERSION",
    "RETIRED_MEMBER_NAMES",
    "SCHEMA_VERSIONS",
    "SEED_MEMBER",
    "TOOL_CALL_CONDITION_MEMBER",
    "V4_SCHEMA_VERSION",
    "ArtifactPackage",
    "ArtifactPackageError",
    "ArtifactPackageManifest",
    "load_artifact_package",
    "load_package",
    "read_artifact_package",
    "secret_metadata_paths",
    "validate_artifact_package_contract",
]
