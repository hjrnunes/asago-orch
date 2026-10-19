"""The error the reporting module raises for an input it cannot report on."""

from __future__ import annotations


class ReportError(ValueError):
    """Raised when a report cannot be built from the inputs it was given."""
