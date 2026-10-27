"""The reporting entry point: render a run's pages from its inputs.

``render_reports`` reads the backbone once and renders each page on its own, so
a page that fails to render is a warning and the other page is still written.
The only failure it raises is a backbone that cannot load at all.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asago_orch.reporting.engineering import SCORE_HREF, render_engineering
from asago_orch.reporting.errors import ReportError
from asago_orch.reporting.inputs import ReportInputs, load_backbone
from asago_orch.reporting.results import RunResults, load_results
from asago_orch.reporting.summary import render_summary

SUMMARY_FILE = "summary.html"
ENGINEERING_FILE = "engineering.html"
# The directory of a run that holds its pages: runs/<id>/report/.
REPORT_DIR = "report"


@dataclass(frozen=True)
class RenderResult:
    """The pages written, in order, and a message for each thing that went wrong."""

    written: tuple[Path, ...]
    warnings: tuple[str, ...]


def render_reports(inputs: ReportInputs, out_dir: Path) -> RenderResult:
    """Write ``summary.html`` and ``engineering.html`` into *out_dir*.

    A page that fails to render, or to write, adds
    ``"<file> not written: <Type>: <message>"`` to the warnings; so does a
    results file or run record that cannot be read (the pages then render
    without it). Raises :class:`~asago_orch.reporting.ReportError` when the
    backbone cannot load, before anything is written.
    """

    backbone = load_backbone(inputs)
    warnings: list[str] = []
    results = _read_results(inputs.results, warnings)
    run = _read_run(inputs.run_record, warnings)
    identity = _identity(run, results)
    score_page = _links_to_score_page(out_dir)
    in_run = sits_in_run(out_dir)
    pages = (
        (SUMMARY_FILE, lambda: render_summary(backbone, results, identity=identity)),
        (
            ENGINEERING_FILE,
            lambda: render_engineering(
                backbone,
                results,
                identity=identity,
                run=run,
                score_page=score_page,
                in_run=in_run,
            ),
        ),
    )
    written: list[Path] = []
    for name, build in pages:
        try:
            document = build()
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / name).write_text(document, encoding="utf-8")
        except Exception as error:  # noqa: BLE001 - a page never fails the run
            warnings.append(f"{name} not written: {type(error).__name__}: {error}")
        else:
            written.append(out_dir / name)
    return RenderResult(written=tuple(written), warnings=tuple(warnings))


def sits_in_run(out_dir: Path) -> bool:
    """Return whether a page in *out_dir* sits in a run's ``report/`` directory.

    The engineering report links to the stage reports, the author report and
    the raw files with paths relative to ``runs/<id>/report/``
    (``../stages/...``), so it carries them only when *out_dir* is a
    ``report`` directory beside a ``stages`` directory. Where the page is
    written decides, not whether the run has a record. A path that cannot be
    checked does not sit in a run.
    """

    try:
        resolved = out_dir.resolve()
        return resolved.name == REPORT_DIR and (resolved.parent / "stages").is_dir()
    except (OSError, RuntimeError):
        return False


def _links_to_score_page(out_dir: Path) -> bool:
    """Return whether the score stage's page sits where a page in *out_dir* links.

    The link is relative to the page, so the page must sit in the run's report
    directory for it to resolve. Only the page's existence is checked: nothing
    under ``stages/score/`` is read. A path that cannot be checked has no link.
    """

    try:
        return (out_dir.resolve().parent / SCORE_HREF.removeprefix("../")).is_file()
    except (OSError, RuntimeError):
        return False


def _read_results(path: Path | None, warnings: list[str]) -> RunResults | None:
    if path is None:
        return None
    try:
        return load_results(path)
    except ReportError as error:
        warnings.append(f"results not read: {type(error).__name__}: {error}")
        return None


def _read_run(path: Path | None, warnings: list[str]) -> Mapping[str, Any] | None:
    if path is None:
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
        if not isinstance(document, Mapping):
            raise ReportError(f"{path}: not a run record")
    except (OSError, UnicodeDecodeError, ValueError) as error:
        warnings.append(f"run.json not read: {type(error).__name__}: {error}")
        return None
    return document


def _identity(
    run: Mapping[str, Any] | None, results: RunResults | None = None
) -> Sequence[tuple[str, str]]:
    """Return the header's label and value pairs the run record gives.

    The use case is the one the results file names: orchestration reads it
    from the record, where a record from before use cases names its target as
    both. Without results the header names no use case.
    """

    if run is None:
        return ()
    rows: list[tuple[str, str]] = []
    run_id = run.get("run_id")
    if isinstance(run_id, str) and run_id:
        rows.append(("Run", run_id))
    if results is not None and results.use_case:
        rows.append(("Use case", results.use_case))
    target = run.get("target")
    target_id = target.get("id") if isinstance(target, Mapping) else None
    if isinstance(target_id, str) and target_id:
        # A declared target is planned, not built: nothing ran against it.
        declared = isinstance(target, Mapping) and target.get("kind") == "declared"
        rows.append(("Target", f"{target_id} (declared)" if declared else target_id))
        if declared and target.get("runtime_context") == "declared":
            # Its example state stood in for captured state: nothing observed it.
            rows.append(("Target state", "declared, not observed"))
    tools = run.get("tools")
    if isinstance(tools, list) and tools and all(isinstance(t, str) for t in tools):
        rows.append(("Tools", ", ".join(tools)))
    return tuple(rows)
