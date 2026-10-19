"""The optional layers of a report, and which of them a run lacks.

A report always has the analysis (policy coverage and scenarios). The author,
adapt and execute outputs, the Attack Flow files and the results file are
optional: a run can stop early, a tool can be absent, and a report can be built
from component outputs alone. A page notes each layer it shows and lacks.
"""

from __future__ import annotations

from asago_orch.reporting.model import Backbone
from asago_orch.reporting.results import RunResults

AUTHOR = "author"
ADAPT = "adapt"
EXECUTE = "execute"
RESULTS = "results"
ATTACK_FLOW = "attack-flow"
RUN_RECORD = "run-record"
# The order a page lists the notes in.
LAYERS = (AUTHOR, ADAPT, EXECUTE, RESULTS, ATTACK_FLOW)


def missing_layers(backbone: Backbone, results: RunResults | None) -> tuple[str, ...]:
    """Return the optional layers *backbone* and *results* hold nothing of.

    A layer whose directory exists but holds no record counts as missing: the
    page has nothing to show from it either way.
    """

    present = {
        AUTHOR: bool(backbone.packages or backbone.authoring),
        ADAPT: bool(backbone.bundles or backbone.gaps),
        EXECUTE: bool(backbone.executions),
        RESULTS: results is not None,
        ATTACK_FLOW: bool(backbone.attack_flows),
    }
    return tuple(layer for layer in LAYERS if not present[layer])
