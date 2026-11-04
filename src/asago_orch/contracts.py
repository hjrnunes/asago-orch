"""Write orch's own contract documents through their installed specs.

Orch mirrors the consumer's authority copies of ``execution-receipt`` and
``midojo-delivery`` under ``contracts/`` byte for byte; ``asago-orch doctor``
checks them. This module is the one place orch selects a spec from those
mirrors: :func:`write_document` stamps a document with the 13c envelope of the
version its writer emits. A version whose spec requires the envelope is refused
by every reader without one, and a ``requires`` entry the spec does not support
is refused as the document is composed.

Both installed versions stay readable. A v1 receipt or delivery has no envelope
(the documents recorded before the spec existed have none) and names the renamed
fields ``episode``, ``route`` and ``probe_key``; a v2 document carries the
envelope and names them ``evaluation``, ``driver`` and ``slot_key``. The runtime
readers read both field by field (``asago_orch.run.execution_receipt`` and the
MiDojo delivery reader), and the contract tests read every case through
``SpecSet``.

Nothing here fetches or trusts a schema a document points to: ``spec.json``
names ``schema.json`` beside it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from functools import cache
from pathlib import Path
from typing import Any

from asago_contracts_core import ContractSpec, SpecSet, load_specs, write_envelope

CONTRACTS_DIR = Path(__file__).resolve().parents[2] / "contracts"


@cache
def installed_specs() -> SpecSet:
    """Return every contract spec orch mirrors."""

    return load_specs(CONTRACTS_DIR)


def spec(contract: str, version: str) -> ContractSpec:
    """Return the installed spec of ``contract`` at ``version``."""

    return installed_specs().spec(contract, version)


def write_document(
    document: Mapping[str, Any],
    *,
    contract: str,
    version: str,
    writer: str,
    writer_version: str,
    requires: Iterable[str] = (),
) -> dict[str, Any]:
    """Return ``document`` with the envelope ``version`` requires.

    The document is stamped before it is handed on.

    The envelope names ``writer`` (the module that composed the document) and
    ``writer_version``, its package's version.
    """

    return write_envelope(
        document,
        spec(contract, version),
        writer=writer,
        writer_version=writer_version,
        requires=requires,
    )


__all__ = [
    "CONTRACTS_DIR",
    "installed_specs",
    "spec",
    "write_document",
]
