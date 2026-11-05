"""The installed runtime-contract reader orch checks a contract through.

Orch keeps no copy of ``runtime-contract``: ``asago_package`` carries the
authority, and :func:`asago_orch.runtime_contract.runtime_contract_violation`
reads a contract through the installed spec set before the hand check that
words a schema fault as a JSON pointer. These tests read every case, every
recorded target contract and the four refusals a reader owes, for the current
version and the legacy one.
"""

from __future__ import annotations

import json
import os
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
    spec_digest,
    write_envelope,
)
from asago_package.contract_kit import contract_dir
from asago_package.runtime_contract_spec import (
    CONTRACT,
    LEGACY_VERSION,
    VERSION,
    VERSIONS,
    installed_specs,
    read_runtime_contract,
)

from asago_orch.runtime_contract import (
    RUNTIME_CONTRACT_VERSION,
    runtime_contract_violation,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DATA = REPO_ROOT / "data" / "targets"
_ROOTS = {version: contract_dir(CONTRACT) / version for version in VERSIONS}


def _version_id(version: str) -> str:
    return version.rsplit("-", 1)[-1]


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _spec(version: str = VERSION) -> ContractSpec:
    return installed_specs().spec(CONTRACT, version)


def _base() -> dict[str, Any]:
    return _json(_ROOTS[VERSION] / "cases" / "valid" / "minimal.json")


def _cases(version: str, kind: str) -> list[Path]:
    return sorted((_ROOTS[version] / "cases" / kind).glob("*.json"))


_VALID_CASES = [
    pytest.param(version, case, id=f"{version.rsplit('-', 1)[-1]}-{case.stem}")
    for version in VERSIONS
    for case in _cases(version, "valid")
]
_INVALID_CASES = [
    pytest.param(version, case, id=f"{version.rsplit('-', 1)[-1]}-{case.stem}")
    for version in VERSIONS
    for case in _cases(version, "invalid")
]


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
            "writer": "tests.runtime_contract_reader",
            "writer_version": "0.1.0",
            "validator_version": "asago-contracts-core 0.1.0",
        },
        **overrides,
    }
    return {**document, ENVELOPE_FIELD: envelope}


def test_orch_names_the_installed_version() -> None:
    assert (CONTRACT, RUNTIME_CONTRACT_VERSION) == ("runtime-contract", VERSION)
    for version in VERSIONS:
        assert _spec(version).spec_digest == spec_digest(
            _json(_ROOTS[version] / "spec.json"),
            (_ROOTS[version] / "schema.json").read_bytes(),
        )


@pytest.mark.parametrize(
    "case", _cases(LEGACY_VERSION, "valid"), ids=lambda case: case.stem
)
def test_every_v2_case_passes_the_hand_check_as_written(case: Path) -> None:
    assert runtime_contract_violation(_json(case)) is None


@pytest.mark.parametrize(("version", "case"), _VALID_CASES)
def test_every_valid_case_passes_the_hand_check(version: str, case: Path) -> None:
    document = _enveloped(_spec(version), _json(case))

    assert runtime_contract_violation(document) is None


def test_the_hand_check_refuses_a_bare_v3_document() -> None:
    violation = runtime_contract_violation(_base())

    assert violation is not None
    assert "self-identifying envelope" in violation


@pytest.mark.parametrize(("version", "case"), _VALID_CASES)
def test_the_reader_accepts_every_valid_case_with_the_envelope(
    version: str, case: Path
) -> None:
    written = write_envelope(
        _json(case),
        _spec(version),
        writer="tests.runtime_contract_reader",
        writer_version="0.1.0",
    )

    assert runtime_contract_violation(written) is None
    assert read_runtime_contract(written).version == version


@pytest.mark.parametrize(("version", "case"), _INVALID_CASES)
def test_every_invalid_case_fails_the_schema(version: str, case: Path) -> None:
    document = _json(case)
    if _spec(version).envelope == "required":
        document = _enveloped(_spec(version), document)

    violation = runtime_contract_violation(document)

    assert violation is not None
    if version == VERSION:
        # Every v3 invalid case is a schema fault, worded as a JSON pointer.
        assert violation.startswith("/"), violation


def test_a_v2_slot_fault_is_worded_against_v2() -> None:
    # A v2 contract takes the v2 schema's words. Worded against v3, the fault
    # would name the schema_version const or the missing writable_by instead.
    document = _json(
        _ROOTS[LEGACY_VERSION] / "cases" / "valid" / "slot-without-records.json"
    )
    document["seed_slots"][0]["controller"] = ""

    violation = runtime_contract_violation(document)

    assert violation is not None
    assert violation.startswith("/seed_slots/0/controller fails minLength:"), violation


def test_a_v3_slot_fault_is_worded_against_v3() -> None:
    document = _enveloped(
        _spec(VERSION),
        _json(_ROOTS[VERSION] / "cases" / "valid" / "slot-with-several-writers.json"),
    )
    document["seed_slots"][0]["writable_by"] = []

    violation = runtime_contract_violation(document)

    assert violation is not None
    assert violation.startswith("/seed_slots/0/writable_by fails minItems:"), violation


def test_every_recorded_target_contract_still_reads() -> None:
    # The shared base is the builder's input, not a contract document.
    recorded = sorted(
        path
        for path in DATA.rglob("runtime-contract.json")
        if path.parent.name != "shared"
    )
    corpus = Path(
        os.environ.get("ASAGO_REPLAY_CORPUS", REPO_ROOT.parent / "replay-corpus")
    )
    if corpus.is_dir():
        recorded.extend(sorted(corpus.rglob("runtime-contract.json")))
    if not recorded:
        pytest.skip(f"no recorded runtime contracts under {DATA}")

    for path in recorded:
        assert read_runtime_contract(_json(path)).version in VERSIONS, path
        assert runtime_contract_violation(_json(path)) is None, path


@pytest.mark.parametrize("version", VERSIONS, ids=_version_id)
def test_an_unsupported_version_names_the_supported_versions(version: str) -> None:
    document = _enveloped(
        _spec(version),
        _json(_cases(version, "valid")[0]),
        version="artifact-runtime-contract-v9",
    )

    with pytest.raises(UnsupportedVersionError) as raised:
        installed_specs().read(document)

    assert "artifact-runtime-contract-v9" in str(raised.value)
    assert VERSION in str(raised.value)
    assert "artifact-runtime-contract-v9" in (
        runtime_contract_violation(document) or ""
    )


@pytest.mark.parametrize("version", VERSIONS, ids=_version_id)
def test_an_unknown_requires_entry_is_rejected(version: str) -> None:
    document = _enveloped(
        _spec(version),
        _json(_cases(version, "valid")[0]),
        requires=["runtime-contract-v3"],
    )

    with pytest.raises(UnknownRequirementError) as raised:
        installed_specs().read(document)

    assert "runtime-contract-v3" in str(raised.value)
    assert "runtime-contract-v3" in (runtime_contract_violation(document) or "")


@pytest.mark.parametrize("version", VERSIONS, ids=_version_id)
def test_an_unknown_field_outside_an_extension_is_rejected(version: str) -> None:
    document = _enveloped(_spec(version), _json(_cases(version, "valid")[0]))
    document["probe_key"] = "a field the contract never declared"

    violation = runtime_contract_violation(document)

    assert violation is not None
    assert "probe_key" in violation
    with pytest.raises(UnknownFieldError, match="probe_key"):
        read_runtime_contract(document)


@pytest.mark.parametrize("version", VERSIONS, ids=_version_id)
def test_a_draft_with_a_mismatched_spec_digest_is_rejected(version: str) -> None:
    case = _json(_cases(version, "valid")[0])
    draft = replace(_spec(version), status="draft")
    other = "sha256:" + "0" * 64

    document = _enveloped(draft, case, spec_digest=other)
    with pytest.raises(SpecDigestMismatchError) as raised:
        SpecSet((draft,)).read(document)

    assert "draft" in str(raised.value)
    assert other in str(raised.value)
