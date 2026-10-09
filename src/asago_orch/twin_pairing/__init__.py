"""Pair the safe and the twin execute outcomes of the same packages."""

from asago_orch.twin_pairing.command import write_twin_pairing
from asago_orch.twin_pairing.errors import PairingError

__all__ = ["PairingError", "write_twin_pairing"]
