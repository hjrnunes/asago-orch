"""The error a beyond-gold report raises for a missing or malformed input."""

from __future__ import annotations


class ReportError(Exception):
    """A report input is missing, malformed, or unsafe to write to."""
