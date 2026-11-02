"""Which items grade through the consumer's judge service.

A reply item grades through the judge service when its tool is MiDojo or when
the executed bundle is the consumer's IPI episode. The launcher reads the
executed bundle's manifest before it starts the service, and execute reads
the same template it gives the launcher so its timeout reserves the same
wait. Both call the predicates here rather than repeat the rule.
"""

from __future__ import annotations

from pathlib import Path

from asago_orch.qualification.bundle_entry import TEMPLATE, read_manifest
from asago_orch.qualification.midojo_entry import TOOL_ID as MIDOJO_TOOL_ID

# The template the consumer compiles a Garak package to when its items are
# MiDojo episodes; such a bundle asks the judge service. The name is the
# consumer's (``asago-bundle-garak``'s ``IPI_TEMPLATE``), and the executed
# bundle's manifest declares it (``bundle_entry.TEMPLATE``).
GARAK_IPI_TEMPLATE = "garak-ipi-episode"


def judges_through_service(
    tool: str, observation_level: str, *, episode: bool
) -> bool:
    """Return whether the item's grading asks the consumer's judge service.

    A reply MiDojo item does: its ``reply_judge`` check asks the service. So
    does any other tool's reply item whose executed bundle is the consumer's
    IPI episode (``garak-ipi-episode``, which runs a MiDojo episode and asks
    the service from it); that bundle's manifest says so, not the package's
    delivery. A reply item of another tool whose bundle is not the episode
    grades inside the tool itself, Garak's ``RubricJudge`` through the
    boundary's judge proxy, say.
    """

    if observation_level != "reply":
        return False
    return tool == MIDOJO_TOOL_ID or episode


def grades_through_service(tool: str, *, episode: bool) -> bool:
    """Return whether ``tool`` grades the item through the service at all.

    MiDojo's items do; so does any other tool's item whose executed bundle is
    the IPI episode, which the consumer compiles from the template its adapt
    stage supplied. A command-attempt item asks no judge, so its ask count
    stays 1 whatever this says; only its admission budget reads it.
    """

    return tool == MIDOJO_TOOL_ID or episode


def template_is_episode(template: Path) -> bool:
    """Return whether the template's bundle manifest declares the IPI episode.

    The consumer compiles a Garak package to the ``garak-ipi-episode``
    template only when the package's items are MiDojo episodes, and the
    instantiated bundle's manifest keeps the template's name. Read it there:
    the package's own delivery does not say which template the adapt stage
    compiled (``--template``), and the bundle is what runs.

    An unreadable manifest is not the episode: no bundle runs, or the item
    fails before it reaches one.
    """

    try:
        manifest = read_manifest(template)
    except (OSError, ValueError):
        return False
    return manifest.get(TEMPLATE) == GARAK_IPI_TEMPLATE


__all__ = [
    "GARAK_IPI_TEMPLATE",
    "grades_through_service",
    "judges_through_service",
    "template_is_episode",
]
