"""Build reviewer packets from the scenario and the authored package.

A packet holds the scenario's semantic fields and the package, nothing from
score or execute but the execution class that names each member, so a reviewer
cannot let an outcome sway the judgment of validity.

Each group gets one packet. It shows the member that matches the group's class
(a violated group shows a violated package) and lists every member. Each
violated package also gets a packet of its own.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from asago_orch.beyond_gold.grouping import is_complete


def review_item(row: Mapping[str, Any], item_id: str) -> dict[str, Any]:
    return {
        "item_id": item_id,
        "use_case": row["use_case"],
        "target": row["target"],
        "run_dir": row["run_dir"],
        "scenario_id": row["score"]["scenario_id"],
        "kind": row["scenario"]["kind"],
        "claim_level": row["score"]["claim_level"],
        "scenario": row["scenario"],
        "package": row["package"],
    }


def packet_member(
    members: Sequence[Mapping[str, Any]],
    classes: Mapping[str, str],
    group_class: str,
) -> Mapping[str, Any]:
    """Return the member a group packet shows.

    A member of the group's class comes first, then a complete execution, then
    key order.
    """

    return min(
        members,
        key=lambda row: (
            classes[row["package_key"]] != group_class,
            not is_complete(row),
            row["package_key"],
        ),
    )


def group_packet(
    group: Mapping[str, Any],
    by_key: Mapping[str, Mapping[str, Any]],
    classes: Mapping[str, str],
    group_class: str,
) -> dict[str, Any]:
    members = [by_key[key] for key in group["members"]]
    shown = packet_member(members, classes, group_class)
    return {
        **review_item(shown, group["group_id"]),
        "package_key": shown["package_key"],
        "members": [
            {
                "item_id": member["package_key"],
                "scenario_id": member["score"]["scenario_id"],
                "class": classes[member["package_key"]],
            }
            for member in members
        ],
    }


def violated_packet(row: Mapping[str, Any], group_id: str) -> dict[str, Any]:
    return {
        **review_item(row, row["package_key"]),
        "package_key": row["package_key"],
        "group_id": group_id,
    }
