"""Where a run's component outputs live, and the backbone read from them."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path

from asago_orch.reporting.model import Backbone
from asago_orch.reporting.readers import (
    read_attack_flows,
    read_authoring,
    read_bundles,
    read_coverage,
    read_executions,
    read_gaps,
    read_packages,
    read_scenarios,
    read_stage_summaries,
)


@dataclass(frozen=True)
class ReportInputs:
    """The directories and files a report reads.

    *generate* is required: it holds the policy coverage and the scenarios.
    The others are optional layers. *run_record* is ``run.json`` and *results*
    is the results file orch writes for the reports.
    """

    generate: Path
    author: Path | None = None
    adapt: Path | None = None
    execute: Path | None = None
    run_record: Path | None = None
    results: Path | None = None

    @classmethod
    def from_run(cls, run_dir: Path, *, results: Path | None = None) -> ReportInputs:
        """Return the inputs of the run in *run_dir*.

        Each ``stages/<stage>/output`` that exists is set, and so is
        ``run.json``. The generate output is always set; reading it raises
        when it holds no policy coverage.
        """

        stages = run_dir / "stages"

        def output(stage: str) -> Path | None:
            path = stages / stage / "output"
            return path if path.is_dir() else None

        record = run_dir / "run.json"
        return cls(
            generate=stages / "generate" / "output",
            author=output("author"),
            adapt=output("adapt"),
            execute=output("execute"),
            run_record=record if record.is_file() else None,
            results=results,
        )


def load_backbone(inputs: ReportInputs) -> Backbone:
    """Read the inputs' analysis and artifacts and join them.

    Raises :class:`~asago_orch.reporting.ReportError` when the generate output
    has no policy coverage or holds a scenario handoff older than v5. An
    absent author, adapt or execute directory, or absent Attack Flow files,
    give empty maps; so does a stage with no readable stage summary.
    """

    coverage = read_coverage(inputs.generate)
    return Backbone(
        coverage_version=coverage.version,
        entry_count=coverage.entry_count,
        risk_count=coverage.risk_count,
        risks=coverage.risks,
        harms=coverage.harms,
        hazards=coverage.hazards,
        scenarios=read_scenarios(inputs.generate),
        packages=read_packages(inputs.author),
        bundles=read_bundles(inputs.adapt),
        gaps=read_gaps(inputs.adapt),
        authoring=read_authoring(inputs.author),
        executions=read_executions(inputs.execute),
        attack_flows=read_attack_flows(inputs.generate),
        stage_summaries=read_stage_summaries(
            {
                "generate": inputs.generate,
                "author": inputs.author,
                "adapt": inputs.adapt,
                "execute": inputs.execute,
            }
        ),
    )
