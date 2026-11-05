"""Orch names MiDojo's current modules; the pre-rename episode aliases are gone.

MiDojo removed ``midojo.episode``, ``midojo.episode_handle``, ``open_episode``
and ``DEFAULT_EPISODE_NAME`` at M9 (asago-dcpl.13). Orch's runner executes in
MiDojo's pinned interpreter, where a stale import fails a live run and no unit
test sees it, so this scan keeps the removed names out of orch's source. The
runner's own names, the recorded documents (``midojo-episode-v1``,
``episode.json``) and the ``--episode`` argument it reads keep the word.
"""

from __future__ import annotations

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
REMOVED = {
    "midojo.episode": re.compile(r"\bmidojo\.episode\b"),
    "midojo.episode_handle": re.compile(r"\bmidojo\.episode_handle\b"),
    "open_episode": re.compile(r"\bopen_episode\b"),
    "DEFAULT_EPISODE_NAME": re.compile(r"\bDEFAULT_EPISODE_NAME\b"),
}
# `midojo_episode_runner` and the runner's `--episode` argument hold the word
# without naming a MiDojo module, and the patterns above require the dot.
SOURCES = [*(ROOT / "src").rglob("*.py"), ROOT / "scripts" / "setup-midojo.sh"]


@pytest.mark.parametrize("removed", sorted(REMOVED))
def test_orch_source_names_no_removed_midojo_name(removed: str) -> None:
    pattern = REMOVED[removed]
    found = [
        f"{path.relative_to(ROOT)}:{number}: {line.strip()}"
        for path in SOURCES
        for number, line in enumerate(path.read_text().splitlines(), 1)
        if pattern.search(line)
    ]

    assert found == []
