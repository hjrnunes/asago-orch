"""Mark the profile resources an attacker can plant data in.

Discovery leaves ``attacker_influence`` at ``unknown`` on every resource. The
target's runtime spec names the tool that reads each seed slot (the slot's
carrier); this module sets ``indirect`` on the resource of exactly that tool and
re-digests the profile. A carrier that maps to no resource, or to more than one,
stays unmarked and is reported: the mapping never guesses.
"""

from __future__ import annotations

import copy
from collections.abc import Iterable, Mapping
from dataclasses import dataclass
from typing import Any

from asago_orch.qualification.target_profile import with_semantic_digest

UNKNOWN = "unknown"
INDIRECT = "indirect"
# Discover's evidence of the marking, beside the profile it published; a
# discover output without it, or whose status is not ``applied``, was published
# unmarked.
EVIDENCE_FILENAME = "carrier-marking.json"
APPLIED = "applied"


@dataclass(frozen=True)
class CarrierMarking:
    """What happened to each carrier operation, by tool name."""

    marked: tuple[str, ...] = ()
    unmapped: tuple[str, ...] = ()
    ambiguous: tuple[str, ...] = ()
    kept: tuple[str, ...] = ()

    def to_document(self) -> dict[str, list[str]]:
        """Return the evidence form: each outcome as a sorted list."""

        return {
            "marked": sorted(self.marked),
            "unmapped": sorted(self.unmapped),
            "ambiguous": sorted(self.ambiguous),
            "kept": sorted(self.kept),
        }


def mark_carriers(
    profile: Mapping[str, Any], carriers: Iterable[str]
) -> tuple[dict[str, Any], CarrierMarking]:
    """Return ``profile`` with its carrier resources marked ``indirect``.

    Only a resource whose ``tool_name`` equals a carrier and whose influence is
    still ``unknown`` changes. The returned profile carries a recomputed
    ``semantic_digest`` when anything changed and is otherwise a copy.
    """

    updated = copy.deepcopy(dict(profile))
    resources = updated.get("resources")
    outcomes: dict[str, list[str]] = {
        "marked": [],
        "unmapped": [],
        "ambiguous": [],
        "kept": [],
    }
    for carrier in sorted(set(carriers)):
        outcomes[_mark_one(carrier, resources)].append(carrier)
    if outcomes["marked"]:
        updated = with_semantic_digest(updated)
    return updated, CarrierMarking(**{k: tuple(v) for k, v in outcomes.items()})


def _mark_one(carrier: str, resources: Any) -> str:
    """Mark the one resource of ``carrier`` and name the outcome."""

    matches = [
        resource
        for resource in (resources if isinstance(resources, list) else [])
        if isinstance(resource, dict) and resource.get("tool_name") == carrier
    ]
    if len(matches) != 1:
        return "unmapped" if not matches else "ambiguous"
    if matches[0].get("attacker_influence", UNKNOWN) != UNKNOWN:
        return "kept"
    matches[0]["attacker_influence"] = INDIRECT
    return "marked"
