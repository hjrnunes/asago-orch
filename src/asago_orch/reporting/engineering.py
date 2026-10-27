"""Render ``engineering.html``: the report for the people who run the pipeline.

It shows the same backbone as the summary plus what is needed to judge it, from
the top down. L0 holds the run's identity, the stage strip, a headline sentence
and a note for every layer the run lacks. L1 holds the two funnels and the map,
and a validation summary when the run has results: executed scenarios by
result, the twin cells, the recovery counts per class and a link to the gold
report, and the execute stage's model spend per role when it recorded one. L2
holds the scenario table and the harm cards, whose hazards carry their attack
trees and a button that saves each hazard's Attack Flow file; a run whose
coverage predates hazards draws its trees per Attack Flow file in a section
after the cards. L3 holds one trace per scenario, from its policy risk
to its package, with the scenario's branch of the attack tree and, with
results, how running it went. A page built from a run record ends with the
run's diagnostics and provenance, folded.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from typing import Any

from asago_orch import report_kit as kit
from asago_orch.report_kit import Markup
from asago_orch.reporting.layers import (
    ADAPT,
    ATTACK_FLOW,
    AUTHOR,
    EXECUTE,
    RESULTS,
    RUN_RECORD,
    missing_layers,
)
from asago_orch.reporting.model import Backbone, ModelSpend
from asago_orch.reporting.results import RunResults
from asago_orch.reporting.styles import PAGE_CSS
from asago_orch.reporting.views import backbone_map, harm_cards
from asago_orch.reporting.views.backbone import (
    ATTACK_TREES,
    RESULTS_LABEL,
    count_noun,
    file_trees,
    noun_form,
)
from asago_orch.reporting.views.funnels import (
    packaged_ids,
    risk_funnel,
    risk_steps,
    scenario_funnel,
    sent_ids,
)
from asago_orch.reporting.views.provenance import run_provenance
from asago_orch.reporting.views.scenario import scenario_trace, trace_anchor
from asago_orch.reporting.views.scenario_table import scenario_table
from asago_orch.reporting.views.stages import stage_strip
from asago_orch.reporting.views.validation import validation_summary

TITLE = "Engineering report"
# Where the score stage's page sits from a page in ``runs/<id>/report/``.
SCORE_HREF = "../stages/score/output/score.html"
# What the report lacks when a layer is missing, with the directory it reads.
NOTES = {
    AUTHOR: "No author output (stages/author/output): scenarios have no package "
    "and no authoring outcome.",
    ADAPT: "No adapt output (stages/adapt/output): there are no tool bundles and "
    "no capability gaps.",
    EXECUTE: "No execute output (stages/execute/output): no scenario was run.",
    RESULTS: "No results file (report/results.json): execution outcomes, the "
    "violation class and the twin pairing are not shown.",
    ATTACK_FLOW: "No Attack Flow files (stages/generate/output/report/"
    "attack-flow): hazards have no attack trees.",
    RUN_RECORD: "No run record (run.json): the run's outcome, stages and reuse "
    "chain are not shown.",
}


def render_engineering(
    backbone: Backbone,
    results: RunResults | None,
    *,
    identity: Sequence[tuple[str, str]],
    run: Mapping[str, Any] | None,
    score_page: bool = False,
    in_run: bool = False,
) -> str:
    """Return ``engineering.html`` for *backbone*.

    *run* is the run record (``run.json``) or None for a report built from
    component outputs alone. *score_page* says the run holds the page the
    score stage wrote, which sits at ``SCORE_HREF`` from the report; the
    validation summary links to it only when the page is built from a run
    record (*run* is given). *in_run* says the page is written into the run's
    ``report/`` directory (``render.sits_in_run``), so the links to the stage
    reports, the author report and the raw files, relative to it, resolve;
    without it the page carries none of them.
    """

    return kit.page(
        TITLE,
        "developer",
        identity,
        [
            _overview(backbone, results, run, in_run=in_run),
            _funnels(backbone, results),
            _map(backbone, results),
            _validation(
                results, SCORE_HREF if score_page and run is not None else None
            ),
            _model_spend(backbone.model_spend),
            _scenarios(backbone, results),
            _harms(backbone, results),
            _attack_trees(backbone, results),
            _traces(backbone, results, in_run=in_run),
            _provenance(run, results),
        ],
        extra_css=PAGE_CSS,
    )


def _overview(
    backbone: Backbone,
    results: RunResults | None,
    run: Mapping[str, Any] | None,
    *,
    in_run: bool,
) -> Markup:
    return kit.section(
        "overview",
        "Run",
        "Which run is this, and which of its outputs does the report have?",
        kit.join(
            [
                _run_facts(run),
                _unreadable(backbone),
                stage_strip(run, backbone.stage_summaries, linked=in_run),
                _headline(backbone),
                _notes(backbone, results, run),
            ]
        ),
    )


def _unreadable(backbone: Backbone) -> Markup:
    """Warn about the files the report could not read and so treated as absent."""

    if not backbone.unreadable:
        return Markup("")
    names = kit.join(
        Markup(f"<li><code>{kit.esc(name)}</code></li>") for name in backbone.unreadable
    )
    return kit.callout(
        "warning",
        f"{count_noun(len(backbone.unreadable), 'file')} could not be read",
        Markup(
            "<p>The report treats each as missing, so the counts and panels "
            f"below leave out what it holds.</p><ul>{names}</ul>"
        ),
    )


def _headline(backbone: Backbone) -> Markup:
    """Return one sentence: how far the policy risks and the scenarios got."""

    reached = risk_steps(backbone)[-1].output
    sent = sent_ids(backbone)
    sentence = (
        f"{reached} of {count_noun(backbone.risk_count, 'policy risk')} reached a "
        f"scenario. {count_noun(len(backbone.scenarios), 'scenario')} written, "
        f"{len(sent)} sent to authoring"
    )
    if AUTHOR not in missing_layers(backbone, None):
        sentence += f", {len(packaged_ids(backbone, sent))} packaged"
    return Markup(f'<p class="lead">{kit.esc(sentence)}.</p>')


def _results_note(results: RunResults | None) -> Markup:
    """Return the label that marks results as preliminary, when there are any."""

    if results is None:
        return Markup("")
    return Markup(f'<p class="muted small">{kit.esc(RESULTS_LABEL)}</p>')


def _funnels(backbone: Backbone, results: RunResults | None) -> Markup:
    return kit.section(
        "funnels",
        "Funnels",
        "Where did policy risks and scenarios drop out, and why?",
        kit.join(
            [
                _results_note(results),
                Markup("<h3>Policy risks</h3>"),
                risk_funnel(backbone),
                kit.metrics(
                    [
                        kit.metric(
                            "funnels.harms",
                            "Harms between the two funnels (a count that does "
                            "not foot: a risk can lead to several harms)",
                            len(backbone.harms),
                            unit=noun_form(len(backbone.harms), "harm"),
                        )
                    ]
                ),
                scenario_funnel(backbone, results),
            ]
        ),
    )


def _map(backbone: Backbone, results: RunResults | None) -> Markup:
    return kit.section(
        "map",
        "Map",
        "How do policy risks lead to harms, tests and tools?",
        backbone_map(backbone, audience="developer", results=results),
    )


def _validation(results: RunResults | None, score_href: str | None) -> Markup:
    """Return the validation summary, or nothing when the run has no results."""

    if results is None:
        return Markup("")
    return kit.section(
        "validation",
        "Validation",
        "Did the tests run, can they tell the safe target from its vulnerable "
        "twin, and did the run recover the cases we know about?",
        validation_summary(results, score_href),
    )


# A token total no request reported: shown as words, never as zero.
NOT_REPORTED = "not reported"
_SPEND_COLUMNS = (
    kit.Column("Role"),
    kit.Column("Requests", numeric=True),
    kit.Column("Prompt tokens", numeric=True),
    kit.Column("Completion tokens", numeric=True),
    kit.Column("Requests without usage", numeric=True),
    kit.Column("Other requests", numeric=True),
)


def _model_spend(spend: Sequence[ModelSpend]) -> Markup:
    """Return each role's model requests and tokens, or nothing without any."""

    if not spend:
        return Markup("")
    rows = [
        kit.Row(
            [
                role.role,
                role.requests,
                _tokens(role.prompt_tokens),
                _tokens(role.completion_tokens),
                role.without_usage,
                role.not_applicable,
            ],
            facets={"role": role.role},
        )
        for role in spend
    ]
    return kit.section(
        "model-spend",
        "Model spend",
        "How many model requests and tokens did execute spend, per role?",
        kit.join(
            [
                kit.table(_SPEND_COLUMNS, rows, "model-spend-table"),
                Markup(
                    '<p class="muted small">From the execute summary '
                    "(<code>counts.model_tokens</code>). The agent is the target "
                    "agent's model, reached through the gateway. Tokens are what "
                    "the provider reported; a completion request whose answer "
                    "reported no usage counts under requests without usage and "
                    "adds no tokens, and other requests (model lists and the "
                    "like) carry no usage. A role where no request reported "
                    "usage shows its tokens as not reported.</p>"
                ),
            ]
        ),
    )


def _tokens(value: int | None) -> int | str:
    return NOT_REPORTED if value is None else value


def _scenarios(backbone: Backbone, results: RunResults | None) -> Markup:
    return kit.section(
        "scenarios",
        "Scenarios",
        "Which scenarios exist, and how far did each one get?",
        kit.join([_results_note(results), scenario_table(backbone, results)]),
    )


def _harms(backbone: Backbone, results: RunResults | None) -> Markup:
    return kit.section(
        "harms",
        "Harms",
        "What can go wrong, how can it happen, and which tests cover it?",
        harm_cards(
            backbone,
            audience="developer",
            results=results,
            # Only a scenario the run wrote has a trace to land on.
            test_href=lambda scenario_id: (
                f"#{trace_anchor(scenario_id)}"
                if scenario_id in backbone.scenarios
                else None
            ),
        ),
    )


def _attack_trees(backbone: Backbone, results: RunResults | None) -> Markup:
    """Return each Attack Flow file's tree when no harm card can hold it."""

    body = file_trees(backbone, results)
    if not body:
        return Markup("")
    return kit.section(
        ATTACK_TREES,
        "Attack trees",
        "How can each hazard come about, and which scenarios reach it?",
        body,
    )


def _traces(backbone: Backbone, results: RunResults | None, *, in_run: bool) -> Markup:
    if not backbone.scenarios:
        return Markup("")
    return kit.section(
        "traces",
        "Scenario traces",
        "Where does each scenario come from, and what does it send and decide on?",
        kit.join(
            scenario_trace(scenario, backbone, results, in_run=in_run)
            for scenario in backbone.scenarios.values()
        ),
    )


def _provenance(run: Mapping[str, Any] | None, results: RunResults | None) -> Markup:
    if run is None:
        return Markup("")
    return kit.section(
        "provenance",
        "Run diagnostics and provenance",
        "When and from what was the run made, and what went wrong around it?",
        run_provenance(run, use_case=results.use_case if results else None),
    )


def _run_facts(run: Mapping[str, Any] | None) -> Markup:
    if run is None:
        return Markup("")
    rows: list[tuple[str, str]] = []
    outcome = run.get("outcome")
    if isinstance(outcome, str):
        rows.append(("Outcome", outcome))
    reused = run.get("reused_from")
    if isinstance(reused, str):
        rows.append(("Reused from", reused))
    return kit.fields(rows) if rows else Markup("")


def _notes(
    backbone: Backbone, results: RunResults | None, run: Mapping[str, Any] | None
) -> Markup:
    layers = list(missing_layers(backbone, results))
    if run is None:
        layers.insert(0, RUN_RECORD)
    items = "".join(
        f'<li data-layer="{layer}">{kit.esc(NOTES[layer])}</li>' for layer in layers
    )
    return Markup(f'<ul class="layers">{items}</ul>' if items else "")
