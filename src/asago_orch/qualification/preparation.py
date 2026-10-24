"""A package's preparation as the consumer prints it, read into one record.

The consumer prepares a package for one run (``asago_bundle_core.preparation
.prepare_package``): it runs the package's setup operations against the
target, resolves its bindings, checks its prerequisites, fills the binding
values into the stimulus and resolves the judge's facts. The Garak adapter's
``instantiate`` does it before it fills the bundle; for any other tool the
launcher runs ``consumer_prepare.py`` in the consumer's interpreter. Both
print the result as one JSON object on stdout and exit 4 when the package
cannot be prepared. Orch records what the object says in the receipt; it
resolves nothing itself.

A prepared object reads ``status: prepared`` with the setup ledger and
outputs, the resolved bindings and their provenance, the prerequisite
results, the rendered stimulus and the judge's facts. An incomplete one reads
``status: incomplete`` with its ``reason`` (``setup_failed``, a binding or a
prerequisite reason), the setup ``error`` when setup failed, and what
preparation reached before it stopped: a step that did not finish is null.
"""

from __future__ import annotations

import json
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

# The consumer's exit code for a package it could not prepare.
EXIT_INCOMPLETE = 4
PREPARED = "prepared"
INCOMPLETE = "incomplete"
# Where the launcher keeps the printed preparation, in the capture directory.
PREPARATION = "preparation.json"


class PreparationUnreadable(ValueError):
    """The consumer printed something other than a preparation object."""


@dataclass(frozen=True)
class Preparation:
    """One package's preparation for a run; ``reason`` is set when incomplete.

    ``bindings``, ``binding_provenance`` and ``prerequisites`` are None when
    preparation stopped before their step finished; ``stimulus`` is None for
    an incomplete preparation.
    """

    status: str
    reason: str | None = None
    error: str | None = None
    setup_outputs: dict[str, Any] = field(default_factory=dict)
    setup_ledger: list[dict[str, Any]] = field(default_factory=list)
    bindings: dict[str, Any] | None = None
    binding_provenance: dict[str, Any] | None = None
    prerequisites: list[dict[str, Any]] | None = None
    stimulus: dict[str, Any] | None = None
    judge_facts: dict[str, Any] = field(default_factory=dict)

    @property
    def incomplete(self) -> bool:
        return self.status == INCOMPLETE


def read_preparation(text: str) -> Preparation:
    """Return the preparation ``text`` prints; raise ``PreparationUnreadable``."""

    try:
        document = json.loads(text)
    except json.JSONDecodeError as exc:
        raise PreparationUnreadable(f"the preparation is not JSON: {exc}") from None
    return preparation_from(document)


def preparation_from(document: Any) -> Preparation:
    """Return the preparation one decoded object holds; refuse any other shape."""

    if not isinstance(document, Mapping):
        raise PreparationUnreadable("the preparation is not an object")
    status = document.get("status")
    if status == PREPARED:
        return _prepared(document)
    if status == INCOMPLETE:
        return _incomplete(document)
    raise PreparationUnreadable(f"the preparation's status is {status!r}")


def _prepared(document: Mapping[str, Any]) -> Preparation:
    stimulus = _field(document, "stimulus", dict)
    if not isinstance(stimulus.get("user_text"), str):
        raise PreparationUnreadable("the prepared stimulus has no user_text")
    return Preparation(
        status=PREPARED,
        setup_outputs=_field(document, "setup_outputs", dict),
        setup_ledger=_records(document, "setup_ledger"),
        bindings=_field(document, "bindings", dict),
        binding_provenance=_field(document, "binding_provenance", dict),
        prerequisites=_records(document, "prerequisites"),
        stimulus=stimulus,
        judge_facts=_field(document, "judge_facts", dict),
    )


def _incomplete(document: Mapping[str, Any]) -> Preparation:
    reason = document.get("reason")
    if not isinstance(reason, str) or not reason:
        raise PreparationUnreadable("the incomplete preparation names no reason")
    error = document.get("error")
    if error is not None and not isinstance(error, str):
        raise PreparationUnreadable("the preparation's error is not a string")
    return Preparation(
        status=INCOMPLETE,
        reason=reason,
        error=error,
        setup_outputs=_field(document, "setup_outputs", dict),
        setup_ledger=_records(document, "setup_ledger"),
        bindings=_optional(document, "bindings", dict),
        binding_provenance=_optional(document, "binding_provenance", dict),
        prerequisites=(
            _records(document, "prerequisites")
            if document.get("prerequisites") is not None
            else None
        ),
    )


def _field(document: Mapping[str, Any], name: str, kind: type) -> Any:
    value = document.get(name)
    if not isinstance(value, kind):
        raise PreparationUnreadable(
            f"the preparation's {name} is not a {kind.__name__}"
        )
    return value


def _optional(document: Mapping[str, Any], name: str, kind: type) -> Any:
    return None if document.get(name) is None else _field(document, name, kind)


def _records(document: Mapping[str, Any], name: str) -> list[dict[str, Any]]:
    records = _field(document, name, list)
    if not all(isinstance(record, dict) for record in records):
        raise PreparationUnreadable(f"the preparation's {name} holds a non-object")
    return records


__all__ = [
    "EXIT_INCOMPLETE",
    "INCOMPLETE",
    "PREPARATION",
    "PREPARED",
    "Preparation",
    "PreparationUnreadable",
    "preparation_from",
    "read_preparation",
]
