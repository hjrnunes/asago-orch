"""The error a twin-pairing report raises for a missing or inconsistent input."""

from __future__ import annotations


class PairingError(ValueError):
    """Raised before any file is written."""
