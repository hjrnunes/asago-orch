"""Orch's package loader runs every artifact-package contract case.

The consumer writes the cases; orch mirrors them byte-identically. Each invalid
case names a stable code, and ``_MESSAGES`` maps the code to this loader's
error wording. The wording does not depend on the version: this loader checks a
member path's form before it checks the name, so a v5 case gives the same
``member_path_*`` wording as its v4 counterpart.
"""

from __future__ import annotations

import hashlib
import json
import re
from pathlib import Path
from typing import Any

import pytest

from asago_orch.qualification.artifact_package_runtime import (
    ArtifactPackageError,
    contract_root,
    load_artifact_package,
    secret_metadata_paths,
)

_ROOT = Path(__file__).resolve().parents[2] / "contracts" / "artifact-package"
_VERSIONS = ("artifact-package-v4", "artifact-package-v5")
_MESSAGES = {
    "manifest_not_object": r"^package manifest must be an object$",
    "manifest_fields_invalid": r"^package manifest fields invalid ",
    "identity_blank": r"^package identity fields must be nonblank strings$",
    "source_digests_invalid": r"^manifest source_digests must contain SHA-256 strings$",
    "manifest_digest_mismatch": r"^manifest digest mismatch$",
    "members_empty": r"^manifest members must be a non-empty list$",
    "metadata_not_object": r"^manifest \w+ must be an object$",
    "metadata_secret": r"^manifest \w+ contains secret-bearing metadata$",
    "input_kind_unsupported": r"^unsupported artifact package input kind$",
    "schema_version_unknown": r"^unknown artifact package schema version$",
    "member_length_mismatch": r"^length mismatch for package member: ",
    "member_media_type_mismatch": r"^media type mismatch for package member: ",
    "member_path_invalid": r"^invalid package member path: ",
    "member_path_escapes": r"^package member path escapes package: ",
    "member_path_non_canonical": r"^non-canonical package member path: ",
    "member_path_unexpected": r"^unexpected package member path: ",
    "member_duplicate": r"^duplicate package member: ",
    "member_set_mismatch": r"^package member set does not match manifest$",
    "member_digest_mismatch": r"^digest mismatch for package member: ",
    "authoring_field_unexpected": r"^unexpected manifest authoring fields: ",
    "creation_model_not_empty": r"^manifest creation_model must be empty$",
}


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _cases(version: str, kind: str) -> list[Path]:
    return sorted((_ROOT / version / kind).glob("*.json"))


def _materialize(data: dict[str, Any], destination: Path) -> Path:
    destination.mkdir()
    for name, text in data["files"].items():
        (destination / name).parent.mkdir(parents=True, exist_ok=True)
        (destination / name).write_text(text, encoding="utf-8")
    (destination / "manifest.json").write_text(
        json.dumps(data["manifest"]), encoding="utf-8"
    )
    return destination


def test_the_cases_are_read_from_the_loaders_contract_root() -> None:
    assert contract_root().resolve() == _ROOT.resolve()


@pytest.mark.parametrize("version", _VERSIONS)
def test_every_invalid_case_names_a_code_this_loader_maps(version: str) -> None:
    expected = _json(_ROOT / version / "expected-violations.json")

    assert set(expected) == {
        f"invalid/{case.name}" for case in _cases(version, "invalid")
    }
    assert set(expected.values()) <= set(_MESSAGES)


def test_every_mapped_code_has_a_case() -> None:
    codes = {
        code
        for version in _VERSIONS
        for code in _json(_ROOT / version / "expected-violations.json").values()
    }

    assert codes == set(_MESSAGES)


@pytest.mark.parametrize(
    "case",
    [case for version in _VERSIONS for case in _cases(version, "valid")],
    ids=lambda case: f"{case.parent.parent.name}/{case.stem}",
)
def test_the_loader_reads_every_valid_case(tmp_path: Path, case: Path) -> None:
    data = _json(case)

    package = load_artifact_package(_materialize(data, tmp_path / "package"))

    assert package.manifest.raw == data["manifest"]
    assert package.schema_version == case.parent.parent.name
    assert {
        name: content.decode() for name, content in package.members.items()
    } == data["files"]


@pytest.mark.parametrize(
    "case",
    [case for version in _VERSIONS for case in _cases(version, "invalid")],
    ids=lambda case: f"{case.parent.parent.name}/{case.stem}",
)
def test_the_loader_rejects_every_invalid_case_with_its_code(
    tmp_path: Path, case: Path
) -> None:
    code = _json(case.parents[1] / "expected-violations.json")[f"invalid/{case.name}"]

    with pytest.raises(ArtifactPackageError) as raised:
        load_artifact_package(_materialize(_json(case), tmp_path / "package"))

    assert re.search(_MESSAGES[code], str(raised.value)), (code, str(raised.value))


_POLICY = _json(_ROOT / "metadata-policy.json")


def _with_authoring(authoring: dict[str, Any]) -> dict[str, Any]:
    """Return the v4 valid case re-signed with ``authoring`` as its metadata."""

    data = _json(_ROOT / "artifact-package-v4" / "valid" / "minimal.json")
    manifest = {**data["manifest"], "authoring": authoring}
    manifest.pop("manifest_digest")
    canonical = json.dumps(
        manifest, sort_keys=True, separators=(",", ":"), ensure_ascii=False
    ).encode("utf-8")
    manifest["manifest_digest"] = hashlib.sha256(canonical).hexdigest()
    return {**data, "manifest": manifest}


@pytest.mark.parametrize("entry", _POLICY["allowed"], ids=lambda entry: entry["name"])
def test_the_metadata_policy_accepts_every_allowed_case(
    tmp_path: Path, entry: dict[str, Any]
) -> None:
    metadata = entry["metadata"]

    assert secret_metadata_paths(metadata) == []
    package = load_artifact_package(
        _materialize(_with_authoring(metadata), tmp_path / "package")
    )
    assert package.manifest.authoring == metadata


@pytest.mark.parametrize("entry", _POLICY["rejected"], ids=lambda entry: entry["name"])
def test_the_metadata_policy_rejects_every_rejected_case_at_its_paths(
    tmp_path: Path, entry: dict[str, Any]
) -> None:
    metadata = entry["metadata"]

    assert secret_metadata_paths(metadata) == entry["paths"]
    with pytest.raises(ArtifactPackageError, match=_MESSAGES["metadata_secret"]):
        load_artifact_package(
            _materialize(_with_authoring(metadata), tmp_path / "package")
        )


def test_the_metadata_policy_rejects_a_non_string_usage_key() -> None:
    # JSON cannot carry a non-string key, so this rule has no case file.
    assert secret_metadata_paths({"usage": {1: 1}}) == ["usage.1", "usage"]
