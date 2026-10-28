"""Run reports: pages built from a run's records, for people to read.

The package imports only the standard library, ``yaml``, ``asago_orch.report_kit``
and itself, so it can be lifted out of ``asago_orch`` later. The orchestrator
imports it; it never imports the orchestrator.
"""

from asago_orch.reporting.errors import ReportError
from asago_orch.reporting.inputs import ReportInputs, load_backbone
from asago_orch.reporting.model import Backbone
from asago_orch.reporting.render import RenderResult, render_reports
from asago_orch.reporting.results import RunResults, load_results
from asago_orch.reporting.run_index import write_run_index
from asago_orch.reporting.score_page import grounding_rows, render_score_page

__all__ = [
    "Backbone",
    "ReportError",
    "RenderResult",
    "ReportInputs",
    "RunResults",
    "grounding_rows",
    "load_backbone",
    "load_results",
    "render_reports",
    "render_score_page",
    "write_run_index",
]
