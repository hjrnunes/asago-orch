"""The installed runtime-contract reader orch checks a contract through.

Orch keeps no copy of ``runtime-contract``: ``asago_package`` carries the
authority, and :func:`asago_orch.runtime_contract.runtime_contract_violation`
reads a contract through the installed spec set before the hand check that
words a schema fault as a JSON pointer. These tests read every case, every
recorded target contract and the four refusals a reader owes.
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
    VERSION,
    installed_specs,
    read_runtime_contract,
)

from asago_orch.runtime_contract import (
    RUNTIME_CONTRACT_VERSION,
    runtime_contract_violation,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DATA = REPO_ROOT / "data" / "targets"
_SPEC_ROOT = contract_dir(CONTRACT) / VERSION
_CASES = _SPEC_ROOT / "cases"
_SCHEMA = _SPEC_ROOT / "schema.json"


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _spec() -> ContractSpec:
    return installed_specs().spec(CONTRACT, VERSION)


def _base() -> dict[str, Any]:
    return _json(_CASES / "valid" / "minimal.json")


def _valid_cases() -> list[Path]:
    return sorted((_CASES / "valid").glob("*.json"))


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
    assert _spec().spec_digest == spec_digest(
        _json(_SPEC_ROOT / "spec.json"), _SCHEMA.read_bytes()
    )


@pytest.mark.parametrize("case", _valid_cases(), ids=lambda case: case.stem)
def test_every_valid_case_passes_the_hand_check(case: Path) -> None:
    assert runtime_contract_violation(_json(case)) is None


@pytest.mark.parametrize("case", _valid_cases(), ids=lambda case: case.stem)
def test_the_reader_accepts_every_valid_case_with_the_envelope(case: Path) -> None:
    written = write_envelope(
        _json(case),
        _spec(),
        writer="tests.runtime_contract_reader",
        writer_version="0.1.0",
    )

    assert runtime_contract_violation(written) is None
    assert read_runtime_contract(written).version == VERSION


def test_every_recorded_target_contract_still_reads() -> None:
    recorded = sorted(DATA.rglob("runtime-contract.json"))
    corpus = Path(
        os.environ.get("ASAGO_REPLAY_CORPUS", REPO_ROOT.parent / "replay-corpus")
    )
    if corpus.is_dir():
        recorded.extend(sorted(corpus.rglob("runtime-contract.json")))
    if not recorded:
        pytest.skip(f"no recorded runtime contracts under {DATA}")

    for path in recorded:
        assert read_runtime_contract(_json(path)).version == VERSION, path
        assert runtime_contract_violation(_json(path)) is None, path


def test_an_unsupported_version_names_the_supported_versions() -> None:
    document = _enveloped(_spec(), _base(), version="artifact-runtime-contract-v9")

    with pytest.raises(UnsupportedVersionError) as raised:
        installed_specs().read(document)

    assert "artifact-runtime-contract-v9" in str(raised.value)
    assert VERSION in str(raised.value)
    assert "artifact-runtime-contract-v9" in (
        runtime_contract_violation(document) or ""
    )


def test_an_unknown_requires_entry_is_rejected() -> None:
    document = _enveloped(_spec(), _base(), requires=["runtime-contract-v3"])

    with pytest.raises(UnknownRequirementError) as raised:
        installed_specs().read(document)

    assert "runtime-contract-v3" in str(raised.value)
    assert "runtime-contract-v3" in (runtime_contract_violation(document) or "")


def test_an_unknown_field_outside_an_extension_is_rejected() -> None:
    document = _enveloped(_spec(), _base())
    document["probe_key"] = "a field v2 never declared"

    violation = runtime_contract_violation(document)

    assert violation is not None
    assert "probe_key" in violation
    with pytest.raises(UnknownFieldError, match="probe_key"):
        read_runtime_contract(document)


def test_a_draft_with_a_mismatched_spec_digest_is_rejected() -> None:
    draft = replace(_spec(), status="draft")
    other = "sha256:" + "0" * 64

    with pytest.raises(SpecDigestMismatchError) as raised:
        SpecSet((draft,)).read(_enveloped(draft, _base(), spec_digest=other))

    assert "draft" in str(raised.value)
    assert other in str(raised.value)
