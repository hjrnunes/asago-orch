"""The backbone: a run's analysis and artifacts joined into frozen values.

The chain runs policy risk, harm (a loss), hazard, scenario, artifact package
and tool bundle. Execution receipts and Attack Flow trees hang off it. The
readers build these values from the components' contracts; views read them and
never open a file.

Every id a value names (a scenario in a harm, a hazard in a harm) may name
nothing the backbone holds: a producer can write a scenario that never
reached authoring. A view looks ids up and tolerates a miss.
"""

from __future__ import annotations

import re
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Any

POLICY_COVERAGE_V1 = "policy-coverage-v1"
POLICY_COVERAGE_V2 = "policy-coverage-v2"
_UNSAFE_NAME = re.compile(r"[^A-Za-z0-9_.-]")


@dataclass(frozen=True)
class Risk:
    """A policy risk, after entries of one normalized name merged.

    *coverage* is ``scenarios``, ``not_reached``, ``not_applicable`` or
    ``outside_boundary``. *reason* is the producer's plain-language sentence
    (None for ``scenarios``) and *reason_step* names where the risk dropped.
    *tags* are ``(scheme, label)`` and *mitigations* are ``(id, text)``.
    """

    risk_id: str
    display_name: str
    coverage: str
    reason: str | None
    loss_ids: tuple[str, ...]
    tags: tuple[tuple[str, str], ...]
    mitigations: tuple[tuple[str, str], ...]
    description: str = ""
    merged_ids: tuple[str, ...] = ()
    sources: tuple[str, ...] = ()
    reason_step: str | None = None


@dataclass(frozen=True)
class Harm:
    """A loss. *hazard_ids* is empty for policy-coverage v1."""

    loss_id: str
    title: str
    text: str
    provenance: str
    risk_ids: tuple[str, ...]
    scenario_ids: tuple[str, ...]
    hazard_ids: tuple[str, ...]


@dataclass(frozen=True)
class Hazard:
    """A way a loss can come about; a hazard no scenario names has no tests."""

    hazard_id: str
    description: str
    loss_ids: tuple[str, ...]
    scenario_ids: tuple[str, ...]


@dataclass(frozen=True)
class NarrationFallback:
    """The producer's plain write-up of a scenario whose narration fell back.

    *fields* are the write-up's labelled lines ("Fails if", "Worst case", ...)
    in the producer's order; *steps* are the attack steps' words, in time order.
    """

    fields: tuple[tuple[str, str], ...]
    steps: tuple[str, ...]


@dataclass(frozen=True)
class Scenario:
    """One scenario handoff (v5), with the handoff itself in *handoff*.

    *title* is the Gherkin scenario name. *gherkin_text* is the ``.feature``
    file when the producer wrote one, else the text composed from the handoff.
    *deduplication* is the handoff's deduplication status. *fallback* is set
    when the model's narration was rejected: the handoff's narrative is then
    the producer's code-built account, written for analysts.
    """

    scenario_id: str
    kind: str
    title: str
    narrative: str
    gherkin_text: str
    deduplication: str | None
    documented_operations: tuple[str, ...]
    handoff: Mapping[str, Any]
    fallback: NarrationFallback | None = None


@dataclass(frozen=True)
class Package:
    """What the artifact generator packaged for one scenario.

    *turns* are ``(role, text)`` in the report kit's roles: ``planted`` for
    each seed item, then ``user`` for each history message and the final
    ``user_text``, whose ``{{slot}}`` placeholders stay unresolved. *judge* is
    ``judge.json`` and *condition* is ``tool_call_condition.json``; a package
    carries one of them. *examples* holds the ``unsafe`` and ``safe`` examples
    as the package wrote them (``description`` and more).
    """

    scenario_id: str
    claim_level: str | None
    delivery: str | None
    turns: tuple[tuple[str, str], ...]
    judge: Mapping[str, Any] | None
    condition: Mapping[str, Any] | None
    examples: Mapping[str, Any]
    explanation: str | None
    prerequisites: tuple[Mapping[str, Any], ...]


@dataclass(frozen=True)
class RecordedRuntime:
    """The runtime a scenario's execution receipt records for one tool.

    *type* is ``unmanaged`` (the tool ran on the host as it is) or
    ``openshell`` (the item ran in an OpenShell sandbox). *evidence* holds the
    launcher's facts for the record, in the order the receipt lists them.
    """

    type: str
    evidence: tuple[str, ...]


@dataclass(frozen=True)
class Bundle:
    """What one tool compiled from one package.

    *files* holds the parsed content of ``bundle.json`` and the tool's other
    template files, keyed by file name. *runtime* is the runtime the tool's
    execution receipt for this scenario records: None when there is no receipt
    or it records none.
    """

    tool: str
    scenario_id: str
    files: Mapping[str, Any]
    runtime: RecordedRuntime | None = None


@dataclass(frozen=True)
class CapabilityGap:
    """A package a tool could not express, with the adapter's reason."""

    tool: str
    scenario_id: str
    reason: str


@dataclass(frozen=True)
class AuthoringItem:
    """The author stage's outcome for one scenario, from its stage summary.

    *status* is ``pass``, ``fail`` or ``skip``; *label* is the consumer's
    words ("Packaged", "Plan: ..."), and *code* its machine code, if any.
    """

    scenario_id: str
    status: str
    label: str
    code: str | None


@dataclass(frozen=True)
class Execution:
    """What attempt 0 of one tool's execution receipt shows.

    *turns* are ``(role, text)``: each request message, then the turn's
    assistant messages as ``assistant``. *tool_calls* are the observed calls.
    *tool* is the receipt's ``tool.id``, None when it names none. *receipt* is
    the receipt's path inside the execute output (``<tool>/<SCN>/...`` in the
    per-tool layout, ``<SCN>/...`` in the old one), None when not known.
    """

    scenario_id: str
    turns: tuple[tuple[str, str], ...]
    tool_calls: tuple[Mapping[str, Any], ...]
    outcome: str | None
    reason: str | None
    tool: str | None = None
    receipt: str | None = None


@dataclass(frozen=True)
class ModelSpend:
    """One role's model requests and tokens over the execute stage.

    *role* is ``agent`` (the target agent's model, through the gateway) or
    ``judge``. A token total is None when no request reported usage;
    *without_usage* counts the completion requests that reported none, and
    *not_applicable* the other requests (model lists and the like), which
    carry no usage.
    """

    role: str
    requests: int
    prompt_tokens: int | None
    completion_tokens: int | None
    without_usage: int
    not_applicable: int = 0


@dataclass(frozen=True)
class Backbone:
    """A run's analysis and artifacts, joined.

    The mappings are keyed by scenario id and hold the scenarios in natural id
    order. *attack_flows* is keyed by the Attack Flow file name without
    ``.json``; use :meth:`attack_flow` to look one up by hazard id.
    *stage_summaries* holds each stage's ``stage-summary.json`` as parsed, keyed
    by the stage it names; a stage without a readable summary has no entry.
    *unreadable* names each optional file that exists but could not be read
    (read as absent), relative to the directory that holds the inputs.
    *executions* holds one execution per tool that left a receipt, in the
    execute stage's tool order. *model_spend* holds each role's model requests
    and tokens from the execute summary, empty when it records none.
    """

    coverage_version: str
    entry_count: int
    risk_count: int
    risks: tuple[Risk, ...]
    harms: tuple[Harm, ...]
    hazards: tuple[Hazard, ...]
    scenarios: Mapping[str, Scenario]
    packages: Mapping[str, Package]
    bundles: Mapping[str, tuple[Bundle, ...]]
    gaps: Mapping[str, tuple[CapabilityGap, ...]]
    authoring: Mapping[str, AuthoringItem]
    executions: Mapping[str, tuple[Execution, ...]]
    attack_flows: Mapping[str, Mapping[str, Any]]
    stage_summaries: Mapping[str, Mapping[str, Any]] = field(default_factory=dict)
    unreadable: tuple[str, ...] = ()
    model_spend: tuple[ModelSpend, ...] = ()

    @property
    def has_hazards(self) -> bool:
        """Whether the coverage names hazards (policy-coverage v2)."""

        return self.coverage_version == POLICY_COVERAGE_V2

    @property
    def tools(self) -> tuple[str, ...]:
        """The tools that compiled a package or recorded a gap, sorted."""

        names = {bundle.tool for bundles in self.bundles.values() for bundle in bundles}
        names |= {gap.tool for gaps in self.gaps.values() for gap in gaps}
        return tuple(sorted(names))

    def attack_flow(self, hazard_id: str) -> Mapping[str, Any] | None:
        """Return the Attack Flow bundle of *hazard_id*, or None.

        The producer names the file after the hazard id with every character
        outside ``A-Za-z0-9_.-`` replaced by ``-``.
        """

        return self.attack_flows.get(_UNSAFE_NAME.sub("-", hazard_id))
