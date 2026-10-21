"""The two footing funnels: policy risks, and scenarios by test kind.

Each funnel counts one unit. The policy-risk funnel counts risks, from the
policy's entries to the risks a scenario reached. The scenario funnel counts
scenarios, from written to executed, with one funnel per kind of test. Every
step foots (input = passed on + drops), and the kit raises when one does not,
so a wiring error fails the render instead of showing a wrong number.

A step is named for what it passes on, and the first step passes on everything
it received, so a funnel starts from its own count. The scenario funnel leaves
a step out when the run holds nothing for it: no author output means no
packaged step, no adapt output means no adapted step, no results file means no
executed step. A later step then takes the earlier step's output as its input.
A scenario is adapted and executed by each tool on its own, so a run with
several tools gets one funnel per kind and tool; each repeats the steps before
the tool and counts only the packages that tool executed.
"""

from __future__ import annotations

import re
from collections import Counter
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass

from asago_orch import report_kit as kit
from asago_orch.report_kit import Drop, FunnelStep, Markup
from asago_orch.reporting.layers import AUTHOR, missing_layers
from asago_orch.reporting.model import Backbone, Scenario
from asago_orch.reporting.results import UNNAMED_TOOL, RunResults
from asago_orch.reporting.views.backbone import tool_name
from asago_orch.reporting.views.outcomes import reached_outcome

SCENARIOS = "scenarios"
OUTSIDE_BOUNDARY = "outside_boundary"
NOT_APPLICABLE = "not_applicable"
NOT_REACHED = "not_reached"
# Coverage code -> the words a drop wears.
COVERAGE_LABELS = {
    OUTSIDE_BOUNDARY: "Outside the boundary",
    NOT_APPLICABLE: "Not applicable",
    NOT_REACHED: "Harm has no scenario",
}
MERGED_LABEL = "Merged same-name entries"
# Deduplication status -> (drop label, drop tone); a handoff with one of these
# is not sent to authoring.
CANONICAL = "canonical"
DEDUPLICATION_DROPS = {
    "duplicate": ("Duplicate", "neutral"),
    "analytical_only": ("Analysis only", "neutral-soft"),
}
NO_AUTHORING_RECORD = "No authoring record"
CAPABILITY_GAP = "Capability gap"
NOT_ADAPTED = "Not adapted"
NOT_EXECUTED = "Not executed"
NO_SCENARIOS = "No scenarios were written for this run."
# Scenario kind -> (funnel key, label); the kinds the producer writes.
KIND_FUNNELS = {
    "adversarial": ("attack", "Attack tests"),
    "functional": ("everyday", "Everyday checks"),
}
_NOT_KEY = re.compile(r"[^a-z0-9]+")


def _slug(text: str) -> str:
    """Return *text* as a kit key: lowercase words joined by ``-``."""

    return _NOT_KEY.sub("-", text.lower()).strip("-") or "other"


def tool_key(tool: str) -> str:
    """Return the part of a kit key that names *tool*."""

    return _slug(tool)


def _keys(labels: Iterable[str]) -> dict[str, str]:
    """Return a distinct kit key for each label, in the order given."""

    keys: dict[str, str] = {}
    taken: set[str] = set()
    for label in labels:
        key = base = _slug(label)
        number = 1
        while key in taken:
            number += 1
            key = f"{base}-{number}"
        taken.add(key)
        keys[label] = key
    return keys


# --- the policy-risk funnel ---------------------------------------------------------


def risk_steps(backbone: Backbone) -> list[FunnelStep]:
    """Return the policy-risk funnel's steps.

    entries -> distinct (the same-name merge) -> in the boundary -> applicable
    -> reached. The producer's coverage code decides where a risk drops, and
    the funnel reads it instead of re-deriving it: a risk is reached when its
    coverage is ``scenarios`` (a harm it names has scenarios), and one that is
    not drops under its remaining coverage code.
    """

    risks = backbone.risks
    in_boundary = [r for r in risks if r.coverage != OUTSIDE_BOUNDARY]
    applicable = [r for r in in_boundary if r.coverage != NOT_APPLICABLE]
    reached = [r for r in applicable if r.coverage == SCENARIOS]
    left = Counter(r.coverage for r in applicable if r.coverage != SCENARIOS)
    left.setdefault(NOT_REACHED, 0)
    entries, distinct = backbone.entry_count, backbone.risk_count
    return [
        FunnelStep("entries", "Policy entries", entries, entries),
        FunnelStep(
            "distinct",
            "Distinct policy risks",
            entries,
            distinct,
            (Drop("merged", MERGED_LABEL, entries - distinct, tone="neutral-soft"),),
        ),
        FunnelStep(
            "in_boundary",
            "Inside the boundary",
            distinct,
            len(in_boundary),
            (
                Drop(
                    OUTSIDE_BOUNDARY,
                    COVERAGE_LABELS[OUTSIDE_BOUNDARY],
                    len(risks) - len(in_boundary),
                ),
            ),
        ),
        FunnelStep(
            "applicable",
            "Applicable",
            len(in_boundary),
            len(applicable),
            (
                Drop(
                    NOT_APPLICABLE,
                    COVERAGE_LABELS[NOT_APPLICABLE],
                    len(in_boundary) - len(applicable),
                ),
            ),
        ),
        FunnelStep(
            "reached",
            "Reached a scenario",
            len(applicable),
            len(reached),
            tuple(
                Drop(
                    code if code in COVERAGE_LABELS else _slug(code),
                    COVERAGE_LABELS.get(code, code),
                    count,
                    tone="warn" if code == NOT_REACHED else "unknown",
                )
                for code, count in sorted(left.items())
            ),
        ),
    ]


def risk_funnel(backbone: Backbone) -> Markup:
    """Return the policy-risk funnel."""

    return kit.funnel(
        risk_steps(backbone),
        key="risks",
        label="Policy risks from the policy's entries to the risks a scenario reached",
    )


# --- the scenario funnels -----------------------------------------------------------


@dataclass(frozen=True)
class ScenarioFunnel:
    """One scenario funnel: a kit key, a heading and the steps."""

    key: str
    label: str
    steps: Sequence[FunnelStep]


def _is_sent(scenario: Scenario) -> bool:
    """Whether the scenario goes to authoring: no deduplication verdict kept it back."""

    return scenario.deduplication in (None, CANONICAL)


def sent_ids(backbone: Backbone) -> tuple[str, ...]:
    """Return the scenarios sent to authoring, in natural id order."""

    return tuple(sid for sid, s in backbone.scenarios.items() if _is_sent(s))


def packaged_ids(backbone: Backbone, ids: Iterable[str]) -> tuple[str, ...]:
    """Return those of *ids* the author stage packaged, in the order given."""

    return tuple(sid for sid in ids if sid in backbone.packages)


def scenario_funnels(
    backbone: Backbone, results: RunResults | None
) -> list[ScenarioFunnel]:
    """Return one funnel per kind of test, and per tool when a run has several.

    Kinds come attack tests first, then everyday checks, then any other kind by
    name. A kind with no scenario has no funnel.
    """

    kinds: dict[str, list[Scenario]] = {}
    for scenario in backbone.scenarios.values():
        kinds.setdefault(scenario.kind, []).append(scenario)
    found: list[ScenarioFunnel] = []
    for kind in sorted(kinds, key=lambda k: (k not in KIND_FUNNELS, k)):
        key, label = KIND_FUNNELS.get(kind) or (
            f"kind-{_slug(kind or 'unknown')}",
            kind or "Other tests",
        )
        found.extend(_kind_funnels(backbone, results, kinds[kind], key, label))
    return found


def _kind_funnels(
    backbone: Backbone,
    results: RunResults | None,
    scenarios: Sequence[Scenario],
    key: str,
    label: str,
) -> list[ScenarioFunnel]:
    steps, carried = _head(backbone, scenarios)
    tools = backbone.tools
    if not tools:
        ran = None if results is None else _ran_by_any(results)
        return [ScenarioFunnel(key, label, [*steps, *_executed(ran, carried)])]
    several = len(tools) > 1
    found = []
    for tool in tools:
        adapted, ids = _adapted(backbone, tool, carried)
        ran = None if results is None else _ran_by(results, tool, several)
        found.append(
            ScenarioFunnel(
                f"{key}-{tool_key(tool)}" if several else key,
                f"{label} · {tool_name(tool)}" if several else label,
                [*steps, adapted, *_executed(ran, ids)],
            )
        )
    return found


def _reached(results: RunResults, scenario_id: str) -> dict[str, bool]:
    """Return, by tool, whether it ran the scenario to a detector outcome."""

    row = results.scenarios.get(scenario_id)
    executions = {} if row is None else row.executions
    return {tool: reached_outcome(e) for tool, e in executions.items()}


def _ran_by_any(results: RunResults) -> Callable[[str], bool]:
    def ran(scenario_id: str) -> bool:
        return any(_reached(results, scenario_id).values())

    return ran


def _ran_by(
    results: RunResults, tool: str, several: bool
) -> Callable[[str], bool] | None:
    """Return whether *tool* ran a scenario; None if, of several, it ran nothing.

    A tool ran a scenario when it reached a detector outcome
    (``outcomes.reached_outcome``).

    An execution names the tool whose receipt it reads. One from a file that
    predates that field belongs to the run's tool when the run had one tool;
    with several, it is nobody's, since nothing says which tool wrote it.
    """

    owns_unnamed = not several or results.tools == (tool,)

    def ran(scenario_id: str) -> bool:
        reached = _reached(results, scenario_id)
        return reached.get(tool, False) or (
            owns_unnamed and reached.get(UNNAMED_TOOL, False)
        )

    if several and not any(ran(sid) for sid in results.scenarios):
        return None
    return ran


def _head(
    backbone: Backbone, scenarios: Sequence[Scenario]
) -> tuple[list[FunnelStep], tuple[str, ...]]:
    """Return the steps every tool shares, and the scenarios they pass on."""

    written = len(scenarios)
    sent = [s for s in scenarios if _is_sent(s)]
    steps = [FunnelStep("written", "Written", written, written), _sent(scenarios, sent)]
    carried = tuple(s.scenario_id for s in sent)
    if AUTHOR not in missing_layers(backbone, None):
        steps.append(_packaged(backbone, carried))
        carried = packaged_ids(backbone, carried)
    return steps, carried


def _sent(scenarios: Sequence[Scenario], sent: Sequence[Scenario]) -> FunnelStep:
    held = Counter(s.deduplication for s in scenarios if not _is_sent(s))
    drops = [
        Drop(status, label, held.pop(status, 0), tone=tone)
        for status, (label, tone) in DEDUPLICATION_DROPS.items()
    ]
    # A status the producer adds later still drops under its own name.
    drops += [
        Drop(_slug(str(status)), str(status), count, tone="neutral")
        for status, count in sorted(held.items(), key=lambda kv: str(kv[0]))
    ]
    return FunnelStep("sent", "Sent to authoring", len(scenarios), len(sent), drops)


def _packaged(backbone: Backbone, sent: Sequence[str]) -> FunnelStep:
    """Return the packaged step; a scenario that is not drops under its label."""

    kept = packaged_ids(backbone, sent)
    labels: Counter[str] = Counter()
    failed: set[str] = set()
    for sid in sent:
        if sid in backbone.packages:
            continue
        item = backbone.authoring.get(sid)
        label = item.label if item is not None else NO_AUTHORING_RECORD
        labels[label] += 1
        if item is not None and item.status == "fail":
            failed.add(label)
    labels.setdefault(NO_AUTHORING_RECORD, 0)
    # The label with no record goes last, after the failures by size.
    order = sorted(labels, key=lambda t: (t == NO_AUTHORING_RECORD, -labels[t], t))
    keys = _keys(order)
    drops = [
        Drop(keys[text], text, labels[text], tone="fail" if text in failed else "skip")
        for text in order
    ]
    return FunnelStep("packaged", "Packaged", len(sent), len(kept), drops)


def _adapted(
    backbone: Backbone, tool: str, packaged: Sequence[str]
) -> tuple[FunnelStep, tuple[str, ...]]:
    """Return the step for *tool*, and the scenarios it adapted."""

    adapted = tuple(
        sid
        for sid in packaged
        if any(b.tool == tool for b in backbone.bundles.get(sid, ()))
    )
    gaps = sum(
        sid not in adapted and any(g.tool == tool for g in backbone.gaps.get(sid, ()))
        for sid in packaged
    )
    drops = (
        Drop("capability_gap", CAPABILITY_GAP, gaps, tone="warn"),
        Drop(
            "not_adapted",
            NOT_ADAPTED,
            len(packaged) - len(adapted) - gaps,
            tone="unknown",
        ),
    )
    step = FunnelStep(
        "adapted", f"Adapted for {tool_name(tool)}", len(packaged), len(adapted), drops
    )
    return step, adapted


def executed_ids(results: RunResults, ids: Iterable[str]) -> tuple[str, ...]:
    """Return those of *ids* that some tool ran to a detector outcome."""

    ran = _ran_by_any(results)
    return tuple(sid for sid in ids if ran(sid))


def _executed(
    ran: Callable[[str], bool] | None, ids: Sequence[str]
) -> list[FunnelStep]:
    """Return the executed step, or none when there is nothing to count it from."""

    if ran is None:
        return []
    count = sum(ran(sid) for sid in ids)
    drop = Drop("not_executed", NOT_EXECUTED, len(ids) - count, tone="skip")
    return [FunnelStep("executed", "Executed", len(ids), count, (drop,))]


def scenario_funnel(backbone: Backbone, results: RunResults | None) -> Markup:
    """Return the scenario funnels, each under its heading."""

    funnels = scenario_funnels(backbone, results)
    if not funnels:
        return Markup(f'<p class="muted small">{kit.esc(NO_SCENARIOS)}</p>')
    return kit.join(
        kit.join(
            [
                Markup(f"<h3>{kit.esc(f.label)}</h3>"),
                kit.funnel(
                    f.steps,
                    key=f.key,
                    label=f"{f.label}: scenarios from written to the last step",
                ),
            ]
        )
        for f in funnels
    )


__all__ = [
    "ScenarioFunnel",
    "executed_ids",
    "packaged_ids",
    "risk_funnel",
    "risk_steps",
    "scenario_funnel",
    "scenario_funnels",
    "sent_ids",
    "tool_key",
]
