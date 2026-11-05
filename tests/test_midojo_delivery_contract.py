"""The midojo-delivery contract: its runtime specs, cases, and lock agree.

The consumer is the authority for ``midojo-delivery``, the document orch's MiDojo
episode runner writes as ``delivery.json`` and the consumer's parse reads; orch
mirrors the directory byte-identically. Both versions live side by side:
``midojo-delivery-v1/`` names each placement ``probe_key`` and
``midojo-delivery-v2/`` names it ``slot_key``. Each version directory holds the
runtime spec (``spec.json`` and ``schema.json``), the conformance cases and the
reader's README. Every valid case validates, every invalid case fails first (by
instance path, as the authority orders its errors) at the path and keyword
``expected-violations.json`` names, and the lock lists every file with its digest.

The reader accepts a v1 document without the envelope, because the deliveries
recorded before the spec existed have none; a v2 document always carries the 13c
envelope. Both versions reject an unsupported version, an unknown requirement, a
field the version does not declare, and a draft whose digest does not match.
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
    UnknownFieldError,
    UnknownRequirementError,
    UnsupportedVersionError,
    spec_digest,
    write_envelope,
)
from jsonschema import Draft202012Validator

from asago_orch.contracts import installed_specs
from asago_orch.qualification.midojo_entry import (
    DELIVERY_WRITER,
    DELIVERY_WRITER_VERSION,
    stamp_delivery,
)

_ROOT = Path(__file__).resolve().parents[1] / "contracts" / "midojo-delivery"
_VERSIONS = ("midojo-delivery-v1", "midojo-delivery-v2")
_LATEST = _VERSIONS[-1]
_SPECS = installed_specs()


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _spec(version: str = _LATEST) -> ContractSpec:
    return _SPECS.spec("midojo-delivery", version)


def _spec_root(version: str) -> Path:
    return _ROOT / version


def _validator(version: str) -> Draft202012Validator:
    return Draft202012Validator(_json(_spec_root(version) / "schema.json"))


def _cases(version: str, kind: str) -> list[Path]:
    return sorted((_spec_root(version) / "cases" / kind).glob("*.json"))


def _case(version: str, kind: str = "valid") -> dict[str, Any]:
    return _json(_cases(version, kind)[0])


def _versioned_cases(kind: str) -> list[tuple[str, Path]]:
    return [(version, case) for version in _VERSIONS for case in _cases(version, kind)]


def _ids(value: Any) -> str:
    return value.stem if isinstance(value, Path) else str(value)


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
    schema = _json(_spec_root(version) / "schema.json")

    Draft202012Validator.check_schema(schema)
    assert schema["properties"]["schema_version"] == {"const": version}


@pytest.mark.parametrize("version", _VERSIONS)
def test_the_runtime_spec_identifies_the_version_it_ships(version: str) -> None:
    spec = _spec(version)
    body = _json(_spec_root(version) / "spec.json")

    assert spec.contract == "midojo-delivery"
    assert spec.version == version
    assert spec.status == "published"
    assert spec.envelope == "required" if version == _LATEST else "optional"
    assert (spec.supports, spec.extensions) == ((), ())
    assert body["cases"] == "cases"
    assert body["docs"] == "README.md"
    assert spec.spec_digest == spec_digest(
        body, (_spec_root(version) / "schema.json").read_bytes()
    )


@pytest.mark.parametrize("version", _VERSIONS)
def test_the_contract_has_valid_and_invalid_cases(version: str) -> None:
    assert _cases(version, "valid")
    assert _cases(version, "invalid")


@pytest.mark.parametrize("version,case", _versioned_cases("valid"), ids=_ids)
def test_the_schema_accepts_every_valid_case(version: str, case: Path) -> None:
    assert list(_validator(version).iter_errors(_json(case))) == []


@pytest.mark.parametrize(
    "case", _cases(_VERSIONS[0], "valid"), ids=lambda case: case.stem
)
def test_the_reader_accepts_every_v1_case_as_a_legacy_document(case: Path) -> None:
    assert _SPECS.read(_json(case)).version == _VERSIONS[0]


@pytest.mark.parametrize("version,case", _versioned_cases("valid"), ids=_ids)
def test_the_installed_spec_reads_every_valid_case_with_the_envelope(
    version: str, case: Path
) -> None:
    enveloped = write_envelope(
        _json(case), _spec(version), writer="asago-orch", writer_version="0.1.0"
    )

    assert _SPECS.read(enveloped).version == version


@pytest.mark.parametrize("case", _cases(_LATEST, "valid"), ids=lambda case: case.stem)
def test_a_v2_document_without_the_envelope_is_refused(case: Path) -> None:
    with pytest.raises(MissingEnvelopeError, match="midojo-delivery"):
        _SPECS.read(_json(case))


def test_stamp_delivery_writes_the_v2_envelope(tmp_path: Path) -> None:
    path = tmp_path / "delivery.json"
    path.write_text(json.dumps(_case(_LATEST)), encoding="utf-8")

    stamp_delivery(path)
    document = _json(path)

    assert document[ENVELOPE_FIELD] == {
        "id": "midojo-delivery",
        "version": _LATEST,
        "spec_digest": _spec().spec_digest,
        "requires": [],
        "provenance": {
            "writer": DELIVERY_WRITER,
            "writer_version": DELIVERY_WRITER_VERSION,
            "validator_version": "asago-contracts-core 0.1.0",
        },
    }
    assert _SPECS.read(document).version == _LATEST


def test_the_reader_accepts_both_versions() -> None:
    v1 = _case(_VERSIONS[0])
    v2 = write_envelope(
        _case(_LATEST), _spec(), writer="asago-orch", writer_version="0.1.0"
    )

    assert _SPECS.read(v1).version == _VERSIONS[0]
    assert _SPECS.read(v2).version == _LATEST


@pytest.mark.parametrize("version", _VERSIONS)
def test_an_unsupported_version_names_the_supported_versions(version: str) -> None:
    document = _enveloped(_spec(version), _case(version), version="midojo-delivery-v9")

    with pytest.raises(UnsupportedVersionError) as raised:
        _SPECS.read(document)

    assert "midojo-delivery-v9" in str(raised.value)
    for supported in _VERSIONS:
        assert supported in str(raised.value)


@pytest.mark.parametrize("version", _VERSIONS)
def test_an_unknown_requires_entry_is_rejected(version: str) -> None:
    document = _enveloped(
        _spec(version), _case(version), requires=["midojo-delivery-v9"]
    )

    with pytest.raises(UnknownRequirementError) as raised:
        _SPECS.read(document)

    assert "midojo-delivery-v9" in str(raised.value)


@pytest.mark.parametrize("version", _VERSIONS)
def test_an_unknown_field_outside_an_extension_is_rejected(version: str) -> None:
    old_key = "probe_key" if version == _LATEST else "slot_key"
    document = _enveloped(_spec(version), _case(version))
    document[old_key] = "a field this version does not declare"

    with pytest.raises(UnknownFieldError) as raised:
        _SPECS.read(document)

    assert old_key in str(raised.value)
    assert "declared extensions: none" in str(raised.value)


@pytest.mark.parametrize("version", _VERSIONS)
def test_a_draft_with_a_mismatched_spec_digest_is_rejected(version: str) -> None:
    draft = replace(_spec(version), status="draft")
    other = "sha256:" + "0" * 64
    document = _enveloped(draft, _case(version), spec_digest=other)

    with pytest.raises(SpecDigestMismatchError) as raised:
        SpecSet((draft,)).read(document)

    assert "draft" in str(raised.value)
    assert other in str(raised.value)


@pytest.mark.parametrize("version", _VERSIONS)
def test_every_invalid_case_names_its_violation(version: str) -> None:
    expected = _json(_spec_root(version) / "cases" / "expected-violations.json")

    assert set(expected) == {
        f"invalid/{case.name}" for case in _cases(version, "invalid")
    }


@pytest.mark.parametrize("version,case", _versioned_cases("invalid"), ids=_ids)
def test_the_schema_rejects_every_invalid_case_first_where_it_names(
    version: str, case: Path
) -> None:
    expected = _json(_spec_root(version) / "cases" / "expected-violations.json")[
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
    assert lock["contract"] == "midojo-delivery"
    assert lock["schema_version"] == _LATEST
    assert lock["files"] == files
