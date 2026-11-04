"""The midojo-delivery contract: its runtime spec, cases, and lock agree.

The consumer is the authority for ``midojo-delivery-v1``, the document orch's
MiDojo episode runner writes as ``delivery.json`` and the consumer's parse
reads; orch mirrors the directory byte-identically. The version directory holds
the runtime spec (``spec.json`` and ``schema.json``), the conformance cases and
the reader's README. Every valid case validates, every invalid case fails first
(by instance path, as the authority orders its errors) at the path and keyword
``expected-violations.json`` names, and the lock lists every file with its
digest.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from asago_contracts_core import (
    UnsupportedVersionError,
    load_specs,
    write_envelope,
)
from jsonschema import Draft202012Validator

_ROOT = Path(__file__).resolve().parents[1] / "contracts" / "midojo-delivery"
_VERSION = "midojo-delivery-v1"
_SPECS = load_specs(_ROOT.parent)
_SPEC = _SPECS.spec("midojo-delivery", _VERSION)
_CASES = _ROOT / _VERSION / "cases"


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _validator() -> Draft202012Validator:
    return Draft202012Validator(_json(_ROOT / _VERSION / "schema.json"))


def _cases(kind: str) -> list[Path]:
    return sorted((_CASES / kind).glob("*.json"))


def test_the_schema_is_a_valid_draft_2020_12_schema() -> None:
    schema = _json(_ROOT / _VERSION / "schema.json")

    Draft202012Validator.check_schema(schema)
    assert schema["properties"]["schema_version"] == {"const": _VERSION}


def test_the_runtime_spec_identifies_the_version_it_ships() -> None:
    spec = _json(_ROOT / _VERSION / "spec.json")

    assert _SPEC.contract == "midojo-delivery"
    assert _SPEC.version == _VERSION
    assert _SPEC.status == "published"
    assert _SPEC.envelope == "optional"
    assert (_SPEC.supports, _SPEC.extensions) == ((), ())
    assert (_SPEC.schema, _SPEC.cases, _SPEC.docs) == (
        _json(_ROOT / _VERSION / "schema.json"),
        "cases",
        "README.md",
    )
    assert _SPEC.spec_digest == spec["spec_digest"]
    assert _SPEC.spec_digest.startswith("sha256:")


def test_the_contract_has_valid_and_invalid_cases() -> None:
    assert _cases("valid")
    assert _cases("invalid")


@pytest.mark.parametrize("case", _cases("valid"), ids=lambda case: case.stem)
def test_the_schema_accepts_every_valid_case(case: Path) -> None:
    errors = list(_validator().iter_errors(_json(case)))

    assert errors == []


@pytest.mark.parametrize("case", _cases("valid"), ids=lambda case: case.stem)
def test_the_installed_spec_reads_every_valid_case(case: Path) -> None:
    document = _json(case)

    assert _SPECS.read(document) == _SPEC
    enveloped = write_envelope(
        document, _SPEC, writer="asago-orch", writer_version="0.1.0"
    )
    assert _SPECS.read(enveloped) == _SPEC


def test_the_installed_spec_refuses_an_uninstalled_version() -> None:
    document = write_envelope(
        _json(_cases("valid")[0]), _SPEC, writer="asago-orch", writer_version="0.1.0"
    )
    document["contract"]["version"] = "midojo-delivery-v9"

    with pytest.raises(UnsupportedVersionError) as raised:
        _SPECS.read(document)
    assert _VERSION in str(raised.value)
    assert "midojo-delivery-v9" in str(raised.value)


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
    assert lock["contract"] == "midojo-delivery"
    assert lock["schema_version"] == _VERSION
    assert lock["files"] == files
