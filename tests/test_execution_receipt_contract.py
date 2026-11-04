"""The execution-receipt contract: its runtime spec, cases, and lock agree.

The consumer is the authority for ``execution-receipt-v1``, the document the tool
adapters write as ``execution-receipt.json`` and orch records for every executed
package; orch mirrors the directory byte-identically. The version directory holds
the runtime spec (``spec.json`` and ``schema.json``), the conformance cases and the
reader's README. Every valid case validates and reads through the installed spec,
every invalid case fails first (by instance path, as the authority orders its
errors) at the path and keyword ``expected-violations.json`` names, and the lock
lists every file with its digest.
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
    SpecDigestMismatchError,
    SpecSet,
    UnknownFieldError,
    UnknownRequirementError,
    UnsupportedVersionError,
    load_specs,
    write_envelope,
)
from jsonschema import Draft202012Validator

_ROOT = Path(__file__).resolve().parents[1] / "contracts" / "execution-receipt"
_VERSION = "execution-receipt-v1"
_SPEC_ROOT = _ROOT / _VERSION
_SPECS = load_specs(_ROOT.parent)
_SPEC = _SPECS.spec("execution-receipt", _VERSION)
_CASES = _SPEC_ROOT / "cases"


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _validator() -> Draft202012Validator:
    return Draft202012Validator(_json(_SPEC_ROOT / "schema.json"))


def _cases(kind: str) -> list[Path]:
    return sorted((_CASES / kind).glob("*.json"))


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


def test_the_schema_is_a_valid_draft_2020_12_schema() -> None:
    schema = _json(_SPEC_ROOT / "schema.json")

    Draft202012Validator.check_schema(schema)
    assert schema["properties"]["schema_version"] == {"const": _VERSION}


def test_the_runtime_spec_identifies_the_version_it_ships() -> None:
    body = _json(_SPEC_ROOT / "spec.json")

    assert _SPEC.contract == "execution-receipt"
    assert _SPEC.version == _VERSION
    assert _SPEC.status == "published"
    assert _SPEC.envelope == "optional"
    assert (_SPEC.supports, _SPEC.extensions) == ((), ())
    assert body["cases"] == "cases"
    assert body["docs"] == "README.md"
    assert _SPEC.spec_digest == body["spec_digest"]
    assert _SPEC.spec_digest.startswith("sha256:")


def test_the_contract_has_valid_and_invalid_cases() -> None:
    assert _cases("valid")
    assert _cases("invalid")


@pytest.mark.parametrize("case", _cases("valid"), ids=lambda case: case.stem)
def test_the_schema_accepts_every_valid_case(case: Path) -> None:
    errors = list(_validator().iter_errors(_json(case)))

    assert errors == []


@pytest.mark.parametrize("case", _cases("valid"), ids=lambda case: case.stem)
def test_every_recorded_document_reads_as_a_legacy_document(case: Path) -> None:
    """The receipts recorded before the spec existed are v1 documents; all read."""

    assert _SPECS.read(_json(case)) == _SPEC


@pytest.mark.parametrize("case", _cases("valid"), ids=lambda case: case.stem)
def test_the_installed_spec_reads_every_valid_case_with_the_envelope(
    case: Path,
) -> None:
    enveloped = write_envelope(
        _json(case), _SPEC, writer="asago-orch", writer_version="0.1.0"
    )

    assert _SPECS.read(enveloped) == _SPEC


def test_an_unsupported_version_names_the_supported_versions() -> None:
    document = _enveloped(
        _SPEC, _json(_cases("valid")[0]), version="execution-receipt-v9"
    )

    with pytest.raises(UnsupportedVersionError) as raised:
        _SPECS.read(document)

    assert "execution-receipt-v9" in str(raised.value)
    assert _VERSION in str(raised.value)


def test_an_unknown_requires_entry_is_rejected() -> None:
    document = _enveloped(
        _SPEC, _json(_cases("valid")[0]), requires=["execution-receipt-v2"]
    )

    with pytest.raises(UnknownRequirementError) as raised:
        _SPECS.read(document)

    assert "execution-receipt-v2" in str(raised.value)


def test_an_unknown_field_outside_an_extension_is_rejected() -> None:
    document = _enveloped(_SPEC, _json(_cases("valid")[0]))
    document["probe_key"] = "a field v1 never declared"

    with pytest.raises(UnknownFieldError) as raised:
        _SPECS.read(document)

    assert "probe_key" in str(raised.value)
    assert "declared extensions: none" in str(raised.value)


def test_a_draft_with_a_mismatched_spec_digest_is_rejected() -> None:
    draft = replace(_SPEC, status="draft")
    other = "sha256:" + "0" * 64
    document = _enveloped(draft, _json(_cases("valid")[0]), spec_digest=other)

    with pytest.raises(SpecDigestMismatchError) as raised:
        SpecSet((draft,)).read(document)

    assert "draft" in str(raised.value)
    assert other in str(raised.value)


def test_every_invalid_case_names_its_violation() -> None:
    expected = _json(_CASES / "expected-violations.json")

    assert set(expected) == {f"invalid/{case.name}" for case in _cases("invalid")}


@pytest.mark.parametrize("case", _cases("invalid"), ids=lambda case: case.stem)
def test_the_schema_rejects_every_invalid_case_first_where_it_names(
    case: Path,
) -> None:
    expected = _json(_CASES / "expected-violations.json")[f"invalid/{case.name}"]

    errors = sorted(
        _validator().iter_errors(_json(case)),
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
    assert lock["contract"] == "execution-receipt"
    assert lock["schema_version"] == _VERSION
    assert lock["files"] == files
