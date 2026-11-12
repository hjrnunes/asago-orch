"""The package document orch reads: its file name and the versions it names.

A package a MiDojo adapter compiled holds a package envelope
(``asago-midojo-package-v1``) in ``injection-spec.json``, whose ``episode``
is MiDojo's v1 injection spec. Every reader looks only for that file name,
accepts only that version and refuses any other by name.

The module holds the file-name and envelope rules, so the adapt stage, the
stimulus digest and a tool's entry can share them without importing one
another's entry code.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

# The file a MiDojo adapter's compile writes.
INJECTION_SPEC_FILE = "injection-spec.json"
# Where the concrete bundle holds the compiled document, and the files the
# runner leaves beside it.
EPISODE_DIR = "episode"

# The package envelope the compile writes.
ENVELOPE_SCHEMA = "asago-midojo-package-v1"


def compiled_document_path(directory: Path) -> Path | None:
    """Return the file in ``directory`` that holds a package document, or None."""

    path = directory / INJECTION_SPEC_FILE
    return path if path.is_file() else None


def episode_envelope_problem(document: Mapping[str, Any]) -> str | None:
    """Return why ``document`` is not a package the runner reads, or None.

    A package document names its version: the consumer's envelope
    (``asago-midojo-package-v1``), whose ``episode`` is MiDojo's v1 episode.
    Any other version is refused, naming it. The document holds an episode
    and that episode names no verifier (an empty ``verifiers`` list): the
    runner registers no verifier code, and MiDojo reads a document that
    names one as no episode.
    """

    version = document.get("schema_version")
    if version != ENVELOPE_SCHEMA:
        return f"names schema version {version!r}; the runner reads {ENVELOPE_SCHEMA}"
    if not isinstance(document.get("episode"), Mapping):
        return "holds no episode"
    episode = document["episode"]
    if episode.get("verifiers") != []:
        return "names verifiers, which the runner never registers"
    return None
