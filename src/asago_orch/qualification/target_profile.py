"""Small validator for the producer-owned execution target profile contract."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any, ClassVar, Literal

from asago_contracts_core import PRODUCER_ENCODING, framed_digest
from pydantic import BaseModel, ConfigDict, Field

PROFILE_SCHEMA_VERSION = "execution-target-profile-v1"
# The schema version of an MCP profile's embedded inventory, which frames its
# digest.
INVENTORY_SCHEMA_VERSION = "mcp-inventory-v1"


def _framed_digest(domain: str, value: Any) -> str:
    """Hash a profile payload under the producer's persisted encoding."""

    return framed_digest(domain, value, encoding=PRODUCER_ENCODING)


class ExecutionTargetProfile(BaseModel):
    """Validate and digest-check the profile fields used by capture."""

    model_config = ConfigDict(extra="allow", frozen=True)

    _digest_frame: ClassVar[str] = PROFILE_SCHEMA_VERSION
    schema_version: Literal[PROFILE_SCHEMA_VERSION]
    target_id: str = Field(min_length=1)
    authorization_scope_id: str = Field(min_length=1)
    semantic_authority: str
    source_protocol: Literal["mcp", "simulation"]
    semantic_digest: str = Field(pattern=r"^[0-9a-f]{64}$")

    def semantic_payload(self) -> dict[str, Any]:
        return self.model_dump(mode="json", exclude={"semantic_digest"})

    def compute_semantic_digest(self) -> str:
        return _framed_digest(self._digest_frame, self.semantic_payload())

    def assert_integrity(self) -> None:
        if self.semantic_digest != self.compute_semantic_digest():
            raise ValueError("semantic_digest does not match model content")


def with_semantic_digest(document: Mapping[str, Any]) -> dict[str, Any]:
    """Return ``document`` with ``semantic_digest`` recomputed from its content."""

    profile = ExecutionTargetProfile.model_validate(document)
    return {**document, "semantic_digest": profile.compute_semantic_digest()}


def inventory_digest(inventory: Mapping[str, Any]) -> str:
    """Return the digest of an embedded MCP inventory from its content.

    As the producer's inventory model does, it frames every field but
    ``semantic_digest`` under the inventory's schema version.
    """

    payload = {
        key: value for key, value in inventory.items() if key != "semantic_digest"
    }
    return _framed_digest(INVENTORY_SCHEMA_VERSION, payload)


__all__ = [
    "ExecutionTargetProfile",
    "INVENTORY_SCHEMA_VERSION",
    "PROFILE_SCHEMA_VERSION",
    "inventory_digest",
    "with_semantic_digest",
]
