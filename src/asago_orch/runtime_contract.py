"""Generate each target's runtime contract from the shared base and the manifest.

The shared base states what every target lets a consumer author. A target's own
contract adds the ``planted_item`` delivery and the seed slots that target's
mirrored manifest lists, so a consumer chooses only slots the target has. Each
slot also states ``max_chars``, the limit the target's seed schema puts on one
seed item's content, and ``mode``, how the planted text is written into the
field. The per-target files are generated, never typed by hand;
``runtime_contract_drift`` is the check that fails when one differs from what
the manifest and the seed schema produce.

A declared target has no manifest: ``declared_runtime_contract`` builds its
contract from the same base and the seed slots, deliveries and limits its
``runtime-spec.yaml`` states (``asago_orch.declared_target``), and
``runtime_contract_violation`` checks the result against orch's mirror of the
consumer-owned schema.
"""

from __future__ import annotations

import functools
import json
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator
from jsonschema.exceptions import best_match

from asago_orch.qualification import orch_root
from asago_orch.target_manifest import TargetEntry, TargetManifest

PLANTED_ITEM = "planted_item"
# The manifest's slot fields a contract copies. ``unsafe_records`` and the
# state-summary exposure stay out: orch runs only the safe target, and a summary
# tool is not a carrier.
SEED_SLOT_FIELDS = (
    "id",
    "carrier_operation",
    "field",
    "controller",
    "content_kind",
    "records",
)
# The carrier finds a policy document by words in its body, so planted text is
# appended to the body; replacing the body could stop the carrier returning it.
APPEND_CONTENT_KINDS = frozenset({"policy_document"})
RUNTIME_CONTRACT_VERSION = "artifact-runtime-contract-v2"
_VIOLATION_MESSAGE_LIMIT = 200


def target_runtime_contract(
    base: Mapping[str, Any], entry: TargetEntry, *, max_chars: int
) -> dict[str, Any]:
    """Return ``base`` with the delivery and seed slots of one manifest entry.

    ``max_chars`` is the target's limit on one seed item's content.
    """

    contract = {key: value for key, value in base.items()}
    delivery = [item for item in base.get("delivery", []) if item != PLANTED_ITEM]
    if entry.seed_slots:
        delivery.append(PLANTED_ITEM)
    contract["delivery"] = delivery
    contract["seed_slots"] = [_slot(slot, max_chars) for slot in entry.seed_slots]
    return contract


def declared_runtime_contract(
    base: Mapping[str, Any],
    *,
    seed_slots: Sequence[Mapping[str, Any]],
    delivery: Sequence[str] | None = None,
    limits: Mapping[str, int] | None = None,
) -> dict[str, Any]:
    """Return ``base`` with a declared target's deliveries, limits and seed slots.

    ``delivery`` replaces the base's user-message deliveries when given, and
    ``limits`` overrides single base limits. Each seed slot is already in the
    contract's form; ``planted_item`` is offered exactly when one is declared,
    as for a live target.
    """

    contract = {key: value for key, value in base.items()}
    chosen = list(delivery) if delivery is not None else base.get("delivery", [])
    offered = [item for item in chosen if item != PLANTED_ITEM]
    if seed_slots:
        offered.append(PLANTED_ITEM)
    contract["delivery"] = offered
    contract["limits"] = {**base.get("limits", {}), **(limits or {})}
    contract["seed_slots"] = [dict(slot) for slot in seed_slots]
    return contract


def default_mode(content_kind: str) -> str:
    """Return how planted text of ``content_kind`` is written into its field."""

    return "append" if content_kind in APPEND_CONTENT_KINDS else "replace"


@functools.cache
def _contract_validator() -> Draft202012Validator:
    """Load orch's runtime-contract schema once, on first use."""

    path = (
        orch_root()
        / "contracts"
        / "runtime-contract"
        / f"{RUNTIME_CONTRACT_VERSION}.schema.json"
    )
    return Draft202012Validator(json.loads(path.read_text(encoding="utf-8")))


def runtime_contract_violation(document: Any) -> str | None:
    """Return the first schema violation of a runtime contract, or ``None``.

    The text reads ``<json pointer> fails <keyword>: <message>``.
    """

    error = best_match(_contract_validator().iter_errors(document))
    if error is None:
        return None
    pointer = "/" + "/".join(str(part) for part in error.absolute_path)
    return (
        f"{pointer} fails {error.validator}: {error.message[:_VIOLATION_MESSAGE_LIMIT]}"
    )


def _slot(slot: Any, max_chars: int) -> dict[str, Any]:
    copied = {
        field: list(getattr(slot, field))
        if field == "records"
        else getattr(slot, field)
        for field in SEED_SLOT_FIELDS
    }
    return {**copied, "max_chars": max_chars, "mode": default_mode(slot.content_kind)}


def render_runtime_contract(contract: Mapping[str, Any]) -> str:
    """Return the canonical text of a runtime contract file."""

    return json.dumps(contract, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def runtime_contract_drift(
    shared_dir: Path,
    manifest: TargetManifest,
    files: Mapping[str, Path],
    *,
    max_chars: int,
) -> list[str]:
    """Return one problem per target whose contract differs from its generated form.

    ``files`` maps a target key to its runtime contract file; ``shared_dir``
    holds the shared base, and ``max_chars`` is the target's seed content limit.
    """

    base = read_base(shared_dir)
    problems = []
    for key, path in sorted(files.items()):
        entry = manifest.targets.get(key)
        if entry is None:
            problems.append(f"target '{key}': the target manifest has no entry for it")
            continue
        expected = render_runtime_contract(
            target_runtime_contract(base, entry, max_chars=max_chars)
        )
        problem = _drift(key, path, expected)
        if problem is not None:
            problems.append(problem)
    return problems


def _drift(key: str, path: Path, expected: str) -> str | None:
    try:
        actual = path.read_text(encoding="utf-8")
    except OSError:
        return f"target '{key}': runtime contract is missing: {path}"
    if actual == expected:
        return None
    return (
        f"target '{key}': runtime contract differs from the one its target manifest "
        "generates; run scripts/gen_runtime_contracts.py"
    )


def write_runtime_contracts(
    shared_dir: Path,
    manifest: TargetManifest,
    files: Mapping[str, Path],
    *,
    max_chars: int,
) -> list[Path]:
    """Write the generated contract of every target in ``files``; return the paths."""

    base = read_base(shared_dir)
    written = []
    for key, path in sorted(files.items()):
        text = render_runtime_contract(
            target_runtime_contract(base, manifest.targets[key], max_chars=max_chars)
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        written.append(path)
    return written


def read_base(shared_dir: Path) -> dict[str, Any]:
    """Return the shared base contract that every target's contract extends."""

    document = json.loads((shared_dir / "runtime-contract.json").read_text("utf-8"))
    if not isinstance(document, dict):
        raise ValueError("the shared runtime contract must be a JSON object")
    return document
