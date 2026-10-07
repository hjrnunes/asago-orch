"""A repeatable report on the executed packages that matched no gold case."""

from asago_orch.beyond_gold.command import write_beyond_gold
from asago_orch.beyond_gold.errors import ReportError

__all__ = ["ReportError", "write_beyond_gold"]
