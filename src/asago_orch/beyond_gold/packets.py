"""Build reviewer packets from the scenario and the authored package.

A packet holds the scenario's semantic fields and the package, nothing from
score or execute, so a reviewer cannot let an outcome sway the judgment of
validity.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any


def review_item(row: Mapping[str, Any], item_id: str) -> dict[str, Any]:
    return {
        "item_id": item_id,
        "target": row["target"],
        "run_dir": row["run_dir"],
        "scenario_id": row["score"]["scenario_id"],
        "kind": row["scenario"]["kind"],
        "claim_level": row["score"]["claim_level"],
        "scenario": row["scenario"],
        "package": row["package"],
    }
