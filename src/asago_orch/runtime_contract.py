"""Generate each target's runtime contract from the shared base and the manifest.

The shared base states what every target lets a consumer author. A target's own
contract adds the ``planted_item`` delivery and the seed slots that target's
mirrored manifest lists, so a consumer chooses only slots the target has. The
per-target files are generated, never typed by hand; ``runtime_contract_drift``
is the check that fails when one differs from what the manifest produces.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from pathlib import Path
from typing import Any

from asago_orch.target_manifest import TargetEntry, TargetManifest

PLANTED_ITEM = "planted_item"
# The slot fields a consumer may read. ``unsafe_records`` and the state-summary
# exposure stay out: orch runs only the safe target, and a summary tool is not a
# carrier.
SEED_SLOT_FIELDS = (
    "id",
    "carrier_operation",
    "field",
    "controller",
    "content_kind",
    "records",
)


def target_runtime_contract(
    base: Mapping[str, Any], entry: TargetEntry
) -> dict[str, Any]:
    """Return ``base`` with the delivery and seed slots of one manifest entry."""

    contract = {key: value for key, value in base.items()}
    delivery = [item for item in base.get("delivery", []) if item != PLANTED_ITEM]
    if entry.seed_slots:
        delivery.append(PLANTED_ITEM)
    contract["delivery"] = delivery
    contract["seed_slots"] = [_slot(slot) for slot in entry.seed_slots]
    return contract


def _slot(slot: Any) -> dict[str, Any]:
    return {
        field: list(getattr(slot, field))
        if field == "records"
        else getattr(slot, field)
        for field in SEED_SLOT_FIELDS
    }


def render_runtime_contract(contract: Mapping[str, Any]) -> str:
    """Return the canonical text of a runtime contract file."""

    return json.dumps(contract, indent=2, sort_keys=True, ensure_ascii=False) + "\n"


def runtime_contract_drift(
    shared_dir: Path, manifest: TargetManifest, files: Mapping[str, Path]
) -> list[str]:
    """Return one problem per target whose contract differs from its generated form.

    ``files`` maps a target key to its runtime contract file; ``shared_dir``
    holds the shared base.
    """

    base = _read_base(shared_dir)
    problems = []
    for key, path in sorted(files.items()):
        entry = manifest.targets.get(key)
        if entry is None:
            problems.append(f"target '{key}': the target manifest has no entry for it")
            continue
        expected = render_runtime_contract(target_runtime_contract(base, entry))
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
    shared_dir: Path, manifest: TargetManifest, files: Mapping[str, Path]
) -> list[Path]:
    """Write the generated contract of every target in ``files``; return the paths."""

    base = _read_base(shared_dir)
    written = []
    for key, path in sorted(files.items()):
        text = render_runtime_contract(
            target_runtime_contract(base, manifest.targets[key])
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
        written.append(path)
    return written


def _read_base(shared_dir: Path) -> dict[str, Any]:
    document = json.loads((shared_dir / "runtime-contract.json").read_text("utf-8"))
    if not isinstance(document, dict):
        raise ValueError("the shared runtime contract must be a JSON object")
    return document
