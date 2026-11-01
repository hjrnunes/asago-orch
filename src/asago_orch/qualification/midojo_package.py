"""The package document orch reads: the consumer's envelope and the v0 wrapper.

The consumer's compile writes ``episode.json`` as a package envelope
(``asago-midojo-package-v1``) whose ``episode`` is MiDojo's v1 episode
document; the wrapper it wrote before it (``midojo-episode-v2``) carries the
episode too, with the episode's verifiers at the top level. Every reader
accepts both and refuses any other version by name.

The module holds nothing but that rule, so the adapt stage, the stimulus
digest and the MiDojo entry can share it without importing one another's
entry code.
"""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

# The package envelope the consumer's compile writes, and the v0 wrapper it
# wrote before it: both carry the episode, and the runner reads both.
ENVELOPE_SCHEMA = "asago-midojo-package-v1"
LEGACY_ENVELOPE_SCHEMA = "midojo-episode-v2"
ENVELOPE_SCHEMAS = (ENVELOPE_SCHEMA, LEGACY_ENVELOPE_SCHEMA)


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
