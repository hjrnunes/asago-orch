"""Read a contract document's schema body: the 13c envelope is not in the schema."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from asago_contracts_core import ENVELOPE_FIELD


def schema_body(document: Mapping[str, Any]) -> dict[str, Any]:
    """Return ``document`` without its ``contract`` envelope, as the schema sees it."""

    return {key: value for key, value in document.items() if key != ENVELOPE_FIELD}


__all__ = ["schema_body"]
