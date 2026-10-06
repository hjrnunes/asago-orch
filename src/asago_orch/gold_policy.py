"""Gold isolation: which stage may read gold, and what counts as reaching it.

Gold input contaminates recovery scores, so only the gold-reading stage may
name or receive the configured gold directory. The configuration loader,
placeholder rendering, and the runner's pre-attempt checks all ask this
module, which keeps the rule in one place. The module imports nothing from
``asago_orch`` so that ``config`` can depend on it.
"""

from __future__ import annotations

from collections.abc import Iterable, Mapping, Sequence
from pathlib import Path
from typing import Any

GOLD_READER = "score"
GOLD_PLACEHOLDER = "{gold}"


def reads_gold(stage_id: str) -> bool:
    """Return whether the stage may read the configured gold directory."""

    return stage_id == GOLD_READER


def names_gold(templates: Iterable[str]) -> bool:
    """Return whether any configured template uses the gold placeholder."""

    return any(GOLD_PLACEHOLDER in template for template in templates)


def settings_name_gold(settings: Mapping[str, Any], strings: Iterable[str]) -> bool:
    """Return whether stage settings select a gold set or name gold.

    ``strings`` holds every string value in ``settings``.
    """

    return "gold_sets" in settings or names_gold(strings)


def value_reaches_gold(value: str, gold: Path, bases: Sequence[Path]) -> bool:
    """Return whether one argv value names or resolves into the gold directory."""

    if GOLD_PLACEHOLDER in value or str(gold) in value:
        return True
    relative_forms = {
        gold.relative_to(base).as_posix()
        for base in bases
        if gold == base or gold.is_relative_to(base)
    }
    if any(relative and relative in value for relative in relative_forms):
        return True
    return _resolves_into_gold(value, gold, bases)


def _resolves_into_gold(value: str, gold: Path, bases: Sequence[Path]) -> bool:
    try:
        candidate = Path(value)
        if candidate.is_absolute():
            candidates: Any = (candidate.resolve(),)
        else:
            candidates = ((base / candidate).resolve() for base in bases)
        return any(item == gold or gold in item.parents for item in candidates)
    except OSError:
        return False


__all__ = [
    "GOLD_PLACEHOLDER",
    "GOLD_READER",
    "names_gold",
    "reads_gold",
    "settings_name_gold",
    "value_reaches_gold",
]
