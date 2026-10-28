"""Remove tools from a discovered target profile.

A target may list a tool only when discover starts it, such as the state
observer discover's capture reads. Every later stage runs the target without
that tool, so the profile they read must not list it. This module keeps the
named tools and removes every other from the profile's inventory, its
resources and interpretations, and every entry that refers to them, then
re-digests the inventory and the profile.
"""

from __future__ import annotations

import copy
from collections.abc import Callable, Iterable, Mapping
from typing import Any

from asago_orch.qualification.target_profile import (
    inventory_digest,
    with_semantic_digest,
)


def keep_tools(
    profile: Mapping[str, Any], names: Iterable[str]
) -> tuple[dict[str, Any], tuple[str, ...]]:
    """Return ``profile`` listing only the tools in ``names``, and those removed.

    The removed tools are the ones the profile's inventory lists and ``names``
    does not, sorted. The returned profile
    carries a recomputed inventory digest, ``source_inventory_digest`` and
    ``semantic_digest`` when anything was removed and is otherwise a copy.
    """

    updated = copy.deepcopy(dict(profile))
    inventory = updated.get("inventory")
    tools = inventory.get("tools") if isinstance(inventory, dict) else None
    if not isinstance(inventory, dict) or not isinstance(tools, list):
        return updated, ()
    listed = {
        tool["name"]
        for tool in tools
        if isinstance(tool, dict) and isinstance(tool.get("name"), str)
    }
    removed = tuple(sorted(listed - set(names)))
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
    facts = updated.get("value_facts")
    if isinstance(facts, dict):
        _keep(facts, "arguments", lambda item: item.get("operation_id") not in removed)
    return with_semantic_digest(updated), removed


def _keep(document: dict[str, Any], member: str, keep: Callable[[Any], bool]) -> None:
    """Keep only the entries of ``document[member]`` that ``keep`` accepts."""

    if isinstance(document.get(member), list):
        document[member] = [item for item in document[member] if keep(item)]
