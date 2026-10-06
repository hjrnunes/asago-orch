"""The consumer's package member layout, decoded in one place.

Execute, the live preflight, and the score probe read the same facts from an
artifact package: the claim level, the runtime contract, the inventory, the
canonical-prerequisites flag, and the supplied facts. ``PackageView`` derives
each fact once for all of them. A member decodes on first use and is cached
on the view, so a consumer that never reads a member never fails on it, and
an invalid member fails at the consumer's first read, as with direct
``json_member`` calls. Standard library only: score imports this module in
the Garak interpreter.
"""

from __future__ import annotations

from dataclasses import dataclass
from functools import cached_property
from typing import Any

from .artifact_package_runtime import ArtifactPackage

AUTHORING_V2_INTERFACE = "artifact-authoring-v2"


@dataclass(frozen=True, eq=False)
class PackageView:
    """Decoded members and derived facts of one verified package."""

    package: ArtifactPackage

    @cached_property
    def plan(self) -> Any:
        return self.package.json_member("plan.json", default={})

    @cached_property
    def stimulus(self) -> Any:
        return self.package.json_member("stimulus.json", default={})

    @cached_property
    def setup(self) -> Any:
        return self.package.json_member("setup.json", default=[])

    @cached_property
    def bindings(self) -> Any:
        return self.package.json_member("bindings.json", default=[])

    @cached_property
    def prerequisites(self) -> Any:
        return self.package.json_member("prerequisites.json", default=[])

    @cached_property
    def checks(self) -> Any:
        return self.package.json_member("checks.json", default={})

    @cached_property
    def inputs(self) -> Any:
        return self.package.json_member("inputs.json", default={})

    def decode_all(self) -> PackageView:
        """Decode every member a frozen execution reads, plan first."""

        for name in (
            "plan",
            "stimulus",
            "setup",
            "bindings",
            "prerequisites",
            "checks",
            "inputs",
        ):
            getattr(self, name)
        return self

    @property
    def claim_level(self) -> str | None:
        """Return ``plan.json`` ``observation_claim.claim_level`` when a string."""

        plan = self.plan
        claim = plan.get("observation_claim") if isinstance(plan, dict) else None
        level = claim.get("claim_level") if isinstance(claim, dict) else None
        return level if isinstance(level, str) else None

    @property
    def runtime_contract(self) -> dict[str, Any]:
        """Return the runtime contract from its first declaring member."""

        return runtime_contract(
            self.plan, self.inputs, self.package.manifest.runtime_capabilities
        )

    @property
    def inventory(self) -> Any:
        inputs = self.inputs
        return inputs.get("inventory", {}) if isinstance(inputs, dict) else {}

    @property
    def canonical_prerequisites(self) -> bool:
        """Return whether prerequisites use the canonical check shape."""

        checks = self.checks
        return (
            isinstance(checks, dict)
            and checks.get("interface") == AUTHORING_V2_INTERFACE
        ) or has_canonical_prerequisites(self.prerequisites)

    @property
    def supplied_facts(self) -> dict[str, Any]:
        return supplied_fact_values(self.inputs)


def runtime_contract(
    plan: Any, inputs: Any, manifest_capabilities: dict[str, Any]
) -> dict[str, Any]:
    for candidate in (
        inputs.get("runtime_contract") if isinstance(inputs, dict) else None,
        plan.get("runtime_contract") if isinstance(plan, dict) else None,
        manifest_capabilities,
    ):
        if isinstance(candidate, dict):
            return candidate
    return {}


def supplied_fact_values(inputs: Any) -> dict[str, Any]:
    """Extract only code-supplied fact values from the package inventory."""

    if not isinstance(inputs, dict):
        return {}
    direct = inputs.get("facts")
    if isinstance(direct, dict):
        return dict(direct)
    inventory = inputs.get("inventory")
    facts = inventory.get("facts") if isinstance(inventory, dict) else None
    if not isinstance(facts, list):
        return {}
    return {
        item["ref"]: item["value"]
        for item in facts
        if isinstance(item, dict)
        and isinstance(item.get("ref"), str)
        and "value" in item
    }


def has_canonical_prerequisites(declarations: Any) -> bool:
    return isinstance(declarations, list) and any(
        isinstance(item, dict)
        and {"check", "evidence_refs", "binding"}.issubset(item)
        and not ({"source", "expected"} & set(item))
        for item in declarations
    )


__all__ = [
    "AUTHORING_V2_INTERFACE",
    "PackageView",
    "has_canonical_prerequisites",
    "runtime_contract",
    "supplied_fact_values",
]
