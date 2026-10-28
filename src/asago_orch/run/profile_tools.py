"""Remove tools from a discovered target profile.

A target may list a tool only when discover starts it, such as the state
observer discover's capture reads. Every later stage runs the target without
that tool, so the profile they read must not list it. This module removes the
named tools from the profile's inventory, its resources and interpretations,
the interpretations' observer references to their resources, the diagnostics
and argument value facts that name them, and the evidence references a
remaining diagnostic makes to their inventory fields, then re-digests the
inventory and the profile. A remaining resource or interpretation cites only
its own tool's inventory fields, so it refers to no removed tool.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from asago_orch.qualification.target_profile import (
    inventory_digest,
    with_semantic_digest,
)

# The inventory fields of a tool an evidence reference may name, after its
# ``inventory:tool:<name>`` prefix, which names the tool itself.
_INVENTORY_FIELDS = (
    "name",
    "title",
    "description",
    "input_schema",
    "output_schema",
    "annotations",
    "argument_names",
)


def drop_tools(
    profile: Mapping[str, Any], names: Iterable[str]
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """Return ``profile`` without the tools in ``names``, and those removed.

    The removed tools are the ones in ``names`` the profile's inventory lists,
    sorted; every other tool stays. The returned profile carries a recomputed
    inventory digest, ``source_inventory_digest`` and ``semantic_digest`` when
    anything was removed and is otherwise a copy.
    """

    updated = copy.deepcopy(dict(profile))
    inventory = updated.get("inventory")
    tools = inventory.get("tools") if isinstance(inventory, dict) else None
    if not isinstance(inventory, dict) or not isinstance(tools, list):
        return updated, ()
    removed = tuple(sorted(listed_tools(updated) & set(names)))
    if not removed:
        return updated, ()
    inventory["tools"] = [tool for tool in tools if tool.get("name") not in removed]
    inventory["semantic_digest"] = inventory_digest(inventory)
    updated["source_inventory_digest"] = inventory["semantic_digest"]
    resource_ids = {
        resource.get("resource_id")
        for resource in updated.get("resources", ())
        if resource.get("tool_name") in removed
    }
    _keep(updated, "resources", lambda item: item.get("tool_name") not in removed)
    _keep(updated, "interpretations", lambda item: item.get("tool_name") not in removed)
    for interpretation in updated.get("interpretations", ()):
        if "observer_resource_ids" in interpretation:
            interpretation["observer_resource_ids"] = [
                ref
                for ref in interpretation["observer_resource_ids"]
                if ref not in resource_ids
            ]
    _keep(updated, "diagnostics", lambda item: item.get("tool_name") not in removed)
    refs = {ref for name in removed for ref in _inventory_refs(name)}
    for diagnostic in updated.get("diagnostics", ()):
        if isinstance(diagnostic.get("evidence_refs"), list):
            diagnostic["evidence_refs"] = [
                ref for ref in diagnostic["evidence_refs"] if ref not in refs
            ]
    facts = updated.get("value_facts")
    if isinstance(facts, dict):
        _keep(facts, "arguments", lambda item: item.get("operation_id") not in removed)
    return with_semantic_digest(updated), removed


def listed_tools(profile: Mapping[str, Any]) -> set[str]:
    """Return the names of the tools the profile's inventory lists."""

    inventory = profile.get("inventory")
    tools = inventory.get("tools") if isinstance(inventory, Mapping) else None
    if not isinstance(tools, list):
        return set()
    return {
        tool["name"]
        for tool in tools
        if isinstance(tool, Mapping) and isinstance(tool.get("name"), str)
    }


def _inventory_refs(name: str) -> tuple[str, ...]:
    """Return every evidence reference to the inventory fields of tool ``name``."""

    prefix = f"inventory:tool:{name}"
    return (prefix, *(f"{prefix}:{field}" for field in _INVENTORY_FIELDS))


def _keep(document: dict[str, Any], member: str, keep: Callable[[Any], bool]) -> None:
    """Keep only the entries of ``document[member]`` that ``keep`` accepts."""

    if isinstance(document.get(member), list):
        document[member] = [item for item in document[member] if keep(item)]
