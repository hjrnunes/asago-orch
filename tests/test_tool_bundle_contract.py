"""The tool-bundle contract: its runtime specs, cases, and lock agree.

The consumer is the authority for the ``tool-bundle`` contract, the manifest its
Garak and MiDojo adapters write as ``bundle.json`` and orch runs; orch mirrors the
directory byte-identically. Each version directory holds the runtime spec
(``spec.json`` and ``schema.json``), the conformance cases and the reader's
README. Every valid case validates, every invalid case fails first (by instance
path, as the authority orders its errors) at the path and keyword
``expected-violations.json`` names, and the lock lists every file with its
digest. The reader accepts both versions: ``tool-bundle-v1`` is a legacy
document without an envelope, ``tool-bundle-v2`` requires one. The reader
refuses an unsupported version, an unknown ``requires`` entry, an unknown
top-level field and a draft's mismatched ``spec_digest``.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from asago_contracts_core import (
    ENVELOPE_FIELD,
    ContractSpec,
    MissingEnvelopeError,
    SpecDigestMismatchError,
    SpecSet,
    UnknownContractError,
    UnknownFieldError,
    UnknownRequirementError,
    UnsupportedVersionError,
    load_specs,
    spec_digest,
    write_envelope,
)
from jsonschema import Draft202012Validator

_ROOT = Path(__file__).resolve().parents[1] / "contracts" / "tool-bundle"
_VERSIONS = ("tool-bundle-v1", "tool-bundle-v2")
_VERSION = "tool-bundle-v2"
_SPECS = load_specs(_ROOT.parent)


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _spec(version: str = _VERSION) -> ContractSpec:
    return _SPECS.spec("tool-bundle", version)


def _validator(version: str = _VERSION) -> Draft202012Validator:
    return Draft202012Validator(_json(_ROOT / version / "schema.json"))


def _cases(version: str, kind: str) -> list[Path]:
    return sorted((_ROOT / version / "cases" / kind).glob("*.json"))


def _enveloped(
    spec: ContractSpec, document: dict[str, Any], **overrides: Any
) -> dict[str, Any]:
    """Return a case document with the envelope, overriding envelope fields."""

    envelope = {
        "id": spec.contract,
        "version": spec.version,
        "spec_digest": spec.spec_digest,
        "requires": [],
        "provenance": {
            "writer": "asago-orch",
            "writer_version": "0.1.0",
            "validator_version": "asago-contracts-core 0.1.0",
        },
        **overrides,
    }
    return {**document, ENVELOPE_FIELD: envelope}


@pytest.mark.parametrize("version", _VERSIONS)
def test_the_schema_is_a_valid_draft_2020_12_schema(version: str) -> None:
    schema = _json(_ROOT / version / "schema.json")

    Draft202012Validator.check_schema(schema)
    assert schema["properties"]["schema_version"] == {"const": version}


@pytest.mark.parametrize("version", _VERSIONS)
def test_the_runtime_spec_identifies_the_version_it_ships(version: str) -> None:
    spec = _spec(version)
    body = _json(_ROOT / version / "spec.json")

    assert spec.contract == "tool-bundle"
    assert spec.version == version
    assert spec.status == "published"
    assert spec.envelope == ("required" if version == _VERSION else "optional")
    assert (spec.supports, spec.extensions) == ((), ())
    assert (spec.schema, spec.cases, spec.docs) == (
        _json(_ROOT / version / "schema.json"),
        "cases",
        "README.md",
    )
    assert spec.spec_digest == spec_digest(
        body, (_ROOT / version / "schema.json").read_bytes()
    )
    assert spec.spec_digest.startswith("sha256:")


@pytest.mark.parametrize("version", _VERSIONS)
def test_the_contract_has_valid_and_invalid_cases(version: str) -> None:
    assert _cases(version, "valid")
    assert _cases(version, "invalid")


@pytest.mark.parametrize(
    ("version", "case"),
    [(version, case) for version in _VERSIONS for case in _cases(version, "valid")],
    ids=lambda value: value.name if isinstance(value, Path) else value,
)
def test_the_schema_accepts_every_valid_case(version: str, case: Path) -> None:
    errors = list(_validator(version).iter_errors(_json(case)))

    assert errors == []


@pytest.mark.parametrize(
    ("version", "case"),
    [(version, case) for version in _VERSIONS for case in _cases(version, "valid")],
    ids=lambda value: value.name if isinstance(value, Path) else value,
)
def test_the_reader_accepts_every_valid_case_with_its_version(
    version: str, case: Path
) -> None:
    spec = _spec(version)
    document = _json(case)
    written = write_envelope(
        document, spec, writer="asago-orch", writer_version="0.1.0"
    )

    assert _SPECS.read(written) == spec
    if spec.envelope == "optional":
        assert _SPECS.read(document) == spec
    else:
        with pytest.raises(MissingEnvelopeError):
            _SPECS.read(document)


def test_the_reader_accepts_both_versions() -> None:
    legacy = _spec("tool-bundle-v1")
    current = _spec(_VERSION)
    v1_case = _json(_cases("tool-bundle-v1", "valid")[0])
    v2_case = _json(_cases(_VERSION, "valid")[0])

    assert _SPECS.read(v1_case) == legacy
    assert _SPECS.read(_enveloped(legacy, v1_case)) == legacy
    assert _SPECS.read(_enveloped(current, v2_case)) == current
    with pytest.raises(MissingEnvelopeError):
        _SPECS.read(v2_case)


@pytest.mark.parametrize("version", _VERSIONS)
def test_the_installed_spec_refuses_an_uninstalled_version(version: str) -> None:
    case = _json(_cases(version, "valid")[0])
    document = _enveloped(_spec(version), case, version="tool-bundle-v9")

    with pytest.raises(UnsupportedVersionError) as raised:
        _SPECS.read(document)
    assert version in str(raised.value)
    assert "tool-bundle-v9" in str(raised.value)


@pytest.mark.parametrize("version", _VERSIONS)
def test_the_installed_spec_refuses_an_unknown_contract(version: str) -> None:
    case = _json(_cases(version, "valid")[0])
    document = _enveloped(_spec(version), case, id="not-a-contract")

    with pytest.raises(UnknownContractError) as raised:
        _SPECS.read(document)
    assert "tool-bundle" in str(raised.value)


@pytest.mark.parametrize("version", _VERSIONS)
def test_the_installed_spec_refuses_an_unknown_requires_entry(version: str) -> None:
    case = _json(_cases(version, "valid")[0])
    document = _enveloped(_spec(version), case, requires=["tool-bundle-v2"])

    with pytest.raises(UnknownRequirementError) as raised:
        _SPECS.read(document)
    assert "tool-bundle-v2" in str(raised.value)


@pytest.mark.parametrize("version", _VERSIONS)
def test_the_installed_spec_refuses_an_unknown_field_outside_an_extension(
    version: str,
) -> None:
    case = _json(_cases(version, "valid")[0])
    document = _enveloped(_spec(version), case)
    document["probe_key"] = "a field no version declared"

    with pytest.raises(UnknownFieldError) as raised:
        _SPECS.read(document)
    assert "probe_key" in str(raised.value)
    assert "declared extensions: none" in str(raised.value)


@pytest.mark.parametrize("version", _VERSIONS)
def test_the_installed_spec_refuses_a_draft_with_a_mismatched_spec_digest(
    version: str,
) -> None:
    draft = replace(_spec(version), status="draft")
    other = "sha256:" + "0" * 64
    document = _enveloped(draft, _json(_cases(version, "valid")[0]), spec_digest=other)

    with pytest.raises(SpecDigestMismatchError) as raised:
        SpecSet((draft,)).read(document)
    assert "draft" in str(raised.value)
    assert other in str(raised.value)


@pytest.mark.parametrize("version", _VERSIONS)
def test_every_invalid_case_names_its_violation(version: str) -> None:
    expected = _json(_ROOT / version / "cases" / "expected-violations.json")

    assert set(expected) == {
        f"invalid/{case.name}" for case in _cases(version, "invalid")
    }


@pytest.mark.parametrize(
    ("version", "case"),
    [(version, case) for version in _VERSIONS for case in _cases(version, "invalid")],
    ids=lambda value: value.name if isinstance(value, Path) else value,
)
def test_the_schema_rejects_every_invalid_case_first_where_it_names(
    version: str,
    case: Path,
) -> None:
    expected = _json(_ROOT / version / "cases" / "expected-violations.json")[
        f"invalid/{case.name}"
    ]

    errors = sorted(
        _validator(version).iter_errors(_json(case)),
        key=lambda error: [str(part) for part in error.absolute_path],
    )

    assert errors
    first = errors[0]
    assert {
        "path": "/" + "/".join(str(part) for part in first.absolute_path),
        "keyword": first.validator,
    } == expected


def test_the_lock_names_the_authority_and_every_file_digest() -> None:
    lock = _json(_ROOT / "CONTRACT.lock")
    files = {
        path.relative_to(_ROOT).as_posix(): hashlib.sha256(
            path.read_bytes()
        ).hexdigest()
        for path in sorted(_ROOT.rglob("*"))
        if path.is_file() and path.name != "CONTRACT.lock"
    }

    assert lock["authority"] == "asago-artifact-generator"
    assert lock["contract"] == "tool-bundle"
    assert lock["schema_version"] == _VERSION
    assert lock["files"] == files
