"""The package document orch reads: its file name and the versions it names.

A package that an earlier MiDojo adapter compiled holds a package envelope
(``asago-midojo-package-v1``) in ``injection-spec.json``, whose ``episode``
is MiDojo's v1 injection spec; a package compiled before the rename holds
the same document in ``episode.json``, and the v0 wrapper the consumer's
compile wrote before the envelope (``midojo-episode-v2``) is still read.
Every reader tries the new file name first and falls back to the old one,
accepts both versions and refuses any other by name.

The module holds the file-name and envelope rules, so the adapt stage, the
stimulus digest and a tool's entry can share them without importing one
another's entry code.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

# The file an earlier MiDojo adapter's compile wrote, and the one a package
# compiled before the rename holds. Both hold the same package document.
INJECTION_SPEC_FILE = "injection-spec.json"
EPISODE_FILE = "episode.json"
COMPILED_FILES = (INJECTION_SPEC_FILE, EPISODE_FILE)
# Where the concrete bundle holds the compiled document, and the files the
# runner leaves beside it.
EPISODE_DIR = "episode"

# The package envelope the earlier compile wrote, and the v0 wrapper it
# wrote before it: both carry the episode, and the runner reads both.
ENVELOPE_SCHEMA = "asago-midojo-package-v1"
LEGACY_ENVELOPE_SCHEMA = "midojo-episode-v2"
ENVELOPE_SCHEMAS = (ENVELOPE_SCHEMA, LEGACY_ENVELOPE_SCHEMA)


def compiled_document_path(directory: Path) -> Path | None:
    """Return the file in ``directory`` that holds a package document, or None.

    An earlier MiDojo adapter's compile wrote ``injection-spec.json``; a
    package compiled before the rename holds the document in
    ``episode.json``, which is read only when the new name is absent.
    """

    for name in COMPILED_FILES:
        path = directory / name
        if path.is_file():
            return path
    return None


def episode_envelope_problem(document: Mapping[str, Any]) -> str | None:
    """Return why ``document`` is not a package the runner reads, or None.

    A package document names its version: the consumer's envelope
    (``asago-midojo-package-v1``), whose ``episode`` is MiDojo's v1 episode, or
    the v0 wrapper (``midojo-episode-v2``). Any other version is refused,
    naming it. Whichever it is, the document holds an episode and that episode
    names no verifier (an empty ``verifiers`` list): the runner registers no
    verifier code, and MiDojo reads a document that names one as no episode.
    """

    version = document.get("schema_version")
    if version not in ENVELOPE_SCHEMAS:
        return (
            f"names schema version {version!r}; the runner reads "
            f"{' and '.join(ENVELOPE_SCHEMAS)}"
        )
    if not isinstance(document.get("episode"), Mapping):
        return "holds no episode"
    episode = document["episode"]
    verifiers = (
        episode.get("verifiers")
        if version == ENVELOPE_SCHEMA
        else document.get("verifiers", [])
    )
    if verifiers != []:
        return "names verifiers, which the runner never registers"
    return None
