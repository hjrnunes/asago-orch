"""Where a run's component outputs live, and the backbone read from them."""

from __future__ import annotations

import dataclasses
import os
from dataclasses import dataclass
from pathlib import Path

from asago_orch.reporting.model import Backbone, RecordedRuntime
from asago_orch.reporting.readers import (
    collect_unreadable,
    read_attack_flows,
    read_authoring,
    read_bundles,
    read_coverage,
    read_executions,
    read_gaps,
    read_model_spend,
    read_packages,
    read_runtimes,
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
    give empty maps; so does a stage with no readable stage summary. An
    optional file that exists but cannot be read is read as absent and named in
    the backbone's *unreadable*.
    """

    with collect_unreadable() as unreadable:
        backbone = _join(inputs)
    if not unreadable:
        return backbone
    shown = tuple(_shown(path, inputs) for path in unreadable)
    return dataclasses.replace(backbone, unreadable=shown)


def _shown(path: Path, inputs: ReportInputs) -> str:
    """Return *path* relative to the directory above the inputs' common root."""

    roots = [
        str(d)
        for d in (inputs.generate, inputs.author, inputs.adapt, inputs.execute)
        if d is not None
    ]
    base = Path(os.path.commonpath(roots)).parent
    try:
        return path.relative_to(base).as_posix()
    except ValueError:
        return path.as_posix()


def _join(inputs: ReportInputs) -> Backbone:
    coverage = read_coverage(inputs.generate)
    backbone = Backbone(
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
        model_spend=read_model_spend(inputs.execute),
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
    return _with_runtimes(backbone, read_runtimes(inputs.execute))


def _with_runtimes(
    backbone: Backbone, runtimes: dict[tuple[str, str], RecordedRuntime]
) -> Backbone:
    """Give each bundle the runtime its scenario's execution receipt records."""

    if not runtimes:
        return backbone
    bundles = {
        scenario_id: tuple(
            dataclasses.replace(
                bundle, runtime=runtimes.get((bundle.tool, scenario_id))
            )
            for bundle in found
        )
        for scenario_id, found in backbone.bundles.items()
    }
    return dataclasses.replace(backbone, bundles=bundles)
