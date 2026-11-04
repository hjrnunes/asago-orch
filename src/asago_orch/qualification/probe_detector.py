"""Deprecated alias for :mod:`asago_orch.qualification.oracle_test_detector`.

Kept until ``m9-alias-removal`` (D24); every name here is the moved module's.
The subprocess protocol keeps its ``detector-probe-request-v1`` request schema,
its result schema, its JSON keys and its CLI flags, so a saved request and a
configured ``probe_launcher`` keep working, and
``python -m asago_orch.qualification.probe_detector`` forwards to the moved
module. New code imports
:mod:`asago_orch.qualification.oracle_test_detector`.
"""

from __future__ import annotations

from asago_orch.qualification import oracle_test_detector as _moved

__all__ = [name for name in dir(_moved) if not name.startswith("_")]


def __getattr__(name: str) -> object:
    """Return the moved module's attribute, so every old path keeps its object."""

    return getattr(_moved, name)


def __dir__() -> list[str]:
    return dir(_moved)


if __name__ == "__main__":
    raise SystemExit(_moved.main())
