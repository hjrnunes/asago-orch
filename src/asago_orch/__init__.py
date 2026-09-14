"""Campaign orchestration across the Asago repositories.

This package sequences existing producer, consumer, and target commands. It
owns no generation, compilation, or evaluation semantics of its own; see
``docs/orchestration-design.md`` for the ownership boundary.
"""

__version__ = "0.1.0"

__all__ = ["__version__"]
