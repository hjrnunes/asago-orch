"""Orch stamps the runner's delivery document through the consumer's installed spec.

MiDojo's interpreter writes ``delivery.json`` and carries no Asago package, so
orch stamps the v2 envelope before the adapter reads the document. The spec comes
from ``asago_injection_spec``'s package data: orch keeps no copy of the contract.
"""

from __future__ import annotations

import json
from pathlib import Path

from asago_contracts_core import ENVELOPE_FIELD
from asago_injection_spec.delivery_contract import (
    CONTRACTS_DIR,
    installed_specs,
    read_delivery,
)

from asago_orch.qualification.midojo_entry import (
    DELIVERY_WRITER,
    DELIVERY_WRITER_VERSION,
    stamp_delivery,
)

_VERSION = "midojo-delivery-v2"
_LEGACY = "midojo-delivery-v1"
_CASES = CONTRACTS_DIR / "midojo-delivery"


def _case(version: str, name: str) -> dict[str, object]:
    return json.loads(
        (_CASES / version / "cases" / "valid" / f"{name}.json").read_text("utf-8")
    )


def _write(tmp_path: Path, document: dict[str, object]) -> Path:
    path = tmp_path / "delivery.json"
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_stamp_delivery_writes_the_v2_envelope(tmp_path: Path) -> None:
    path = _write(tmp_path, _case(_VERSION, "placed"))

    stamp_delivery(path)
    document = json.loads(path.read_text(encoding="utf-8"))

    assert document[ENVELOPE_FIELD] == {
        "id": "midojo-delivery",
        "version": _VERSION,
        "spec_digest": installed_specs().spec("midojo-delivery", _VERSION).spec_digest,
        "requires": [],
        "provenance": {
            "writer": DELIVERY_WRITER,
            "writer_version": DELIVERY_WRITER_VERSION,
            "validator_version": "asago-contracts-core 0.1.0",
        },
    }
    assert read_delivery(document).version == _VERSION


def test_stamp_delivery_leaves_a_v1_document_without_an_envelope(
    tmp_path: Path,
) -> None:
    path = _write(tmp_path, _case(_LEGACY, "placed"))
    before = path.read_bytes()

    stamp_delivery(path)

    assert path.read_bytes() == before
    assert (
        read_delivery(json.loads(path.read_text(encoding="utf-8"))).version == _LEGACY
    )


def test_stamp_delivery_leaves_a_stamped_document_alone(tmp_path: Path) -> None:
    path = _write(tmp_path, _case(_VERSION, "placed"))
    stamp_delivery(path)
    once = path.read_bytes()

    stamp_delivery(path)

    assert path.read_bytes() == once
