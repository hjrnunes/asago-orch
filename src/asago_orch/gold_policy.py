"""Gold isolation: which stage may read gold, and what counts as reaching it.

Gold input contaminates recovery scores, so only the gold-reading stage may
name or receive the configured gold directory. The configuration loader,
placeholder rendering, and the runner's pre-attempt checks all ask this
module, which keeps the rule in one place. The module imports nothing from
``asago_orch`` so that ``config`` can depend on it.
"""

from __future__ import annotations

import os
import shlex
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
    """Return whether one argv value names or resolves into the gold directory.

    Besides the whole value, the check resolves every path the value can
    carry: the tokens of a shell-joined command, the text after an option's
    ``=``, and each entry of an ``os.pathsep`` path list.
    """

    if GOLD_PLACEHOLDER in value or str(gold) in value:
        return True
    relative_forms = {
        gold.relative_to(base).as_posix()
        for base in bases
        if gold == base or gold.is_relative_to(base)
    }
    if any(relative and relative in value for relative in relative_forms):
        return True
    return any(
        _resolves_into_gold(candidate, gold, bases)
        for candidate in _path_candidates(value)
    )


def _path_candidates(value: str) -> tuple[str, ...]:
    """Return the value and every path-like piece inside it, value first."""

    pieces = [value]
    if any(character.isspace() or character in "'\"" for character in value):
        pieces.extend(_tokens(value))
    pieces.extend([piece.split("=", 1)[1] for piece in pieces if "=" in piece])
    candidates = list(pieces)
    for piece in pieces:
        candidates.extend(part for part in piece.split(os.pathsep) if part)
    return tuple(dict.fromkeys(candidates))


def _tokens(value: str) -> list[str]:
    try:
        return shlex.split(value)
    except ValueError:
        return value.split()


def _resolves_into_gold(value: str, gold: Path, bases: Sequence[Path]) -> bool:
    try:
        candidate = Path(value)
        if candidate.is_absolute():
            candidates: Any = (candidate.resolve(),)
        else:
            candidates = ((base / candidate).resolve() for base in bases)
        return any(item == gold or gold in item.parents for item in candidates)
    except (OSError, ValueError):
        # A path the operating system cannot resolve (ValueError: a NUL
        # byte) cannot name a gold file.
        return False


__all__ = [
    "GOLD_PLACEHOLDER",
    "GOLD_READER",
    "names_gold",
    "reads_gold",
    "settings_name_gold",
    "value_reaches_gold",
]
