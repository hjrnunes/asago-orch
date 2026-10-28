"""The run index: one page that names a run and links every report it holds.

``index.html`` and ``index.md`` carry the same content: the run's identity (its
id, use case, target and the target's revision, when it was created, its
outcome and reuse, and the pins it recorded), each pipeline stage with its
status and counts, and a link to each report: the run's pages, each stage's
own report and the score stage's pages. A report the run lacks is named as
missing, in plain text; a stage the run did not run reads "not run".

The index reads ``run.json`` and each stage's ``report/stage-summary.json``
(the stage-summary contract). Of every other report it checks only that the
file exists; it opens none of them. The item counts come from orch's stage
records and are handed over by the caller, so the module needs none of orch's
logic. Every link is relative to the directory the index is written to, so
the index works when the folder is opened from disk.
"""

from __future__ import annotations

import os
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import quote

from asago_orch import report_kit as kit
from asago_orch.report_kit import Markup
from asago_orch.reporting.readers import STAGE_SUMMARY, read_stage_summaries
from asago_orch.reporting.render import (
    ENGINEERING_FILE,
    SUMMARY_FILE,
    RenderResult,
    header_identity,
    read_run_record,
)
from asago_orch.reporting.styles import PAGE_CSS
from asago_orch.reporting.views.provenance import (
    NOT_RECORDED,
    REPOSITORY_COLUMNS,
    TOOL_COLUMNS,
    repository_rows,
    target_revision,
    tool_rows,
)
from asago_orch.reporting.views.stages import STAGE_ORDER, STAGE_STATUS, summary_report
from asago_orch.run_identity import (
    recorded_target,
    recorded_use_case,
    records_use_case,
)

INDEX_HTML = "index.html"
INDEX_MARKDOWN = "index.md"
TITLE = "Run index"
RUN_FILE = "run.json"
RESULTS_FILE = "results.json"
MISSING = "missing"
NOT_RUN = "not run"
# Recorded statuses of a stage the run planned or skipped but never ran.
NOT_RUN_STATUSES = frozenset({"not_attempted", "not_planned"})
# The stages whose owners write a stage report beside a stage summary. Any
# other stage's report is linked only when the stage wrote a summary.
REPORTING_STAGES = ("generate", "author")
# The report a stage summary that names none would have.
DEFAULT_STAGE_REPORT = "index.html"
SCORE_STAGE = "score"
SCORE_PAGE = "score.html"
# The score stage's pages, in its output directory.
SCORE_FILES = (
    ("Score page", SCORE_PAGE),
    ("Score (text)", "score.md"),
    ("Score (data)", "score.json"),
)
# The item counts the caller hands over, in the order and words the index shows.
COUNT_WORDS = (
    ("executed", "succeeded"),
    ("failed", "failed"),
    ("capability_gap", "capability gaps"),
    ("skipped", "skipped"),
)
# Counts that read only when they are not zero.
_QUIET_COUNTS = frozenset({"capability_gap", "skipped"})
NO_STAGE_RECORD = "no stage record"
NO_ITEMS = "no items recorded"
NO_REPORT = "none"
_LOCK_COLUMNS = (kit.Column("Contract lock"), kit.Column("SHA-256"))


@dataclass(frozen=True)
class IndexLink:
    """A report the index names: *href* is None when the file does not exist.

    *path* is the text to show: where the file sits in the run, or, for a
    page outside it, from the index.
    """

    label: str
    path: str
    href: str | None


@dataclass(frozen=True)
class IndexStage:
    """One pipeline stage as the index shows it."""

    stage: str
    status: str
    tone: str
    counts: str
    summary_status: str | None
    headline: tuple[str, ...]
    reports: tuple[IndexLink, ...]


@dataclass(frozen=True)
class RunIndex:
    """What the index shows, built once and rendered as HTML and as Markdown."""

    header: tuple[tuple[str, str], ...]
    facts: tuple[tuple[str, str], ...]
    pages: tuple[IndexLink, ...]
    stages: tuple[IndexStage, ...]
    repositories: tuple[tuple[str, ...], ...]
    tools: tuple[tuple[str, ...], ...]
    locks: tuple[tuple[str, str], ...]


def write_run_index(
    run_dir: Path,
    out_dir: Path,
    *,
    pages_dir: Path,
    stage_counts: Mapping[str, Mapping[str, int]] | None = None,
) -> RenderResult:
    """Write ``index.html`` and ``index.md`` for the run in *run_dir* into *out_dir*.

    *pages_dir* holds the run's summary, engineering and results files, which
    the index links beside the stage reports. *stage_counts* maps a stage to
    its item counts (``items``, ``executed``, ``failed``, ``capability_gap``,
    ``skipped``); a stage it lacks has no stage record. A file that fails to
    render or write adds ``"<file> not written: <Type>: <message>"`` to the
    warnings, as does a ``run.json`` that cannot be read (the index then
    names no identity). Nothing raises.
    """

    warnings: list[str] = []
    record = run_dir / RUN_FILE
    run = read_run_record(record if record.is_file() else None, warnings)
    try:
        index = build_run_index(
            run, run_dir, out_dir, pages_dir=pages_dir, stage_counts=stage_counts
        )
    except Exception as error:  # noqa: BLE001 - an index never fails the run
        warnings.append(f"run index not written: {type(error).__name__}: {error}")
        return RenderResult(written=(), warnings=tuple(warnings))
    renderers: tuple[tuple[str, Callable[[RunIndex], str]], ...] = (
        (INDEX_HTML, render_index_html),
        (INDEX_MARKDOWN, render_index_markdown),
    )
    written: list[Path] = []
    for name, render in renderers:
        try:
            document = render(index)
            out_dir.mkdir(parents=True, exist_ok=True)
            (out_dir / name).write_text(document, encoding="utf-8")
        except Exception as error:  # noqa: BLE001 - an index never fails the run
            warnings.append(f"{name} not written: {type(error).__name__}: {error}")
        else:
            written.append(out_dir / name)
    return RenderResult(written=tuple(written), warnings=tuple(warnings))


def build_run_index(
    run: Mapping[str, Any] | None,
    run_dir: Path,
    out_dir: Path,
    *,
    pages_dir: Path,
    stage_counts: Mapping[str, Mapping[str, int]] | None = None,
) -> RunIndex:
    """Return what the index of *run* (the run record, or None) shows.

    Links are relative to *out_dir*, where the index is written.
    """

    stages_dir = run_dir / "stages"
    summaries = read_stage_summaries(
        {stage: stages_dir / stage / "output" for stage in _stage_names(run)}
    )
    pins = _mapping(run.get("pins")) if run is not None else {}

    def link(label: str, target: Path) -> IndexLink:
        return _link(label, target, out_dir, run_dir)

    pages = (
        link("Summary", pages_dir / SUMMARY_FILE),
        link("Engineering", pages_dir / ENGINEERING_FILE),
        link("Results", pages_dir / RESULTS_FILE),
        link("Score", stages_dir / SCORE_STAGE / "output" / SCORE_PAGE),
    )
    stages = tuple(
        _stage(
            stage,
            run,
            summaries.get(stage),
            (stage_counts or {}).get(stage),
            stages_dir / stage / "output",
            link,
        )
        for stage in _stage_names(run, summaries)
    )
    header = tuple(header_identity(run))
    return RunIndex(
        header=header,
        facts=_facts(run, header),
        pages=pages,
        stages=stages,
        repositories=tuple(tuple(row) for row in repository_rows(pins)),
        tools=tuple(tuple(row) for row in tool_rows(pins)),
        locks=tuple(
            (str(name), _text(digest))
            for name, digest in sorted(_mapping(pins.get("contract_locks")).items())
        ),
    )


# --- the model ---------------------------------------------------------------------


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text(value: Any) -> str:
    return value if isinstance(value, str) and value else NOT_RECORDED


def _link(label: str, target: Path, out_dir: Path, run_dir: Path) -> IndexLink:
    """Return *target* as a link relative to *out_dir*, or as missing.

    The path shown is the file's place in the run (``stages/...``) when it
    lies in *run_dir*, else its place from the index. A file that cannot be
    reached by a relative path (another drive) is not linked.
    """

    try:
        resolved = target.resolve()
        href = Path(os.path.relpath(resolved, out_dir.resolve())).as_posix()
        run = run_dir.resolve()
        shown = (
            resolved.relative_to(run).as_posix()
            if resolved.is_relative_to(run)
            else href
        )
        exists = target.is_file()
    except (OSError, RuntimeError, ValueError):
        return IndexLink(label, target.as_posix(), None)
    return IndexLink(label, shown, quote(href) if exists else None)


def _stage_names(
    run: Mapping[str, Any] | None,
    summaries: Mapping[str, Mapping[str, Any]] | None = None,
) -> list[str]:
    """Return every pipeline stage, then any other the record or a summary names."""

    recorded = _mapping(run.get("stages")) if run is not None else {}
    named = {str(stage) for stage in recorded} | set(summaries or {})
    extra = sorted(named - set(STAGE_ORDER))
    return [*STAGE_ORDER, *extra]


def _facts(
    run: Mapping[str, Any] | None, header: Sequence[tuple[str, str]]
) -> tuple[tuple[str, str], ...]:
    """Return the run's facts, which both files show.

    The HTML page's header carries *header* too; a header row the facts do not
    name (such as a declared target's state) is added after the target's
    revision, so the Markdown file says everything the page does.
    """

    if run is None:
        return (("Run record", f"No run record ({RUN_FILE}): nothing is recorded."),)
    target = _mapping(run.get("target"))
    target_id = _text(recorded_target(run))
    if target.get("kind") == "declared":
        target_id = f"{target_id} (declared)"
    use_case = _text(recorded_use_case(run))
    if not records_use_case(run) and use_case != NOT_RECORDED:
        use_case = f"{use_case} (the record predates use cases; its target id)"
    commit, dirty = target_revision(run)
    revision = commit if commit == dirty else f"{commit} (dirty: {dirty})"
    tools = run.get("tools")
    names = [t for t in tools if isinstance(t, str)] if isinstance(tools, list) else []
    facts = [
        ("Run", _text(run.get("run_id"))),
        ("Use case", use_case),
        ("Target", target_id),
        ("Target revision", revision),
        ("Created at", _text(run.get("created_at"))),
        ("Outcome", _text(run.get("outcome"))),
    ]
    reused = run.get("reused_from")
    if isinstance(reused, str) and reused:
        facts.append(("Reused from", reused))
    facts.append(("Tools", ", ".join(names) if names else NOT_RECORDED))
    facts.append(
        ("Pins captured at", _text(_mapping(run.get("pins")).get("captured_at")))
    )
    named = {label for label, _ in facts}
    after = [label for label, _ in facts].index("Target revision") + 1
    facts[after:after] = [
        (label, value) for label, value in header if label not in named
    ]
    return tuple(facts)


def _status(run: Mapping[str, Any] | None, stage: str) -> tuple[str, str]:
    """Return the stage's status as words to show and its kit status."""

    if run is None:
        return NOT_RECORDED, "unknown"
    status = _mapping(run.get("stages")).get(stage)
    if not isinstance(status, str) or not status:
        return NOT_RUN, "skip"
    if status in NOT_RUN_STATUSES:
        return f"{NOT_RUN} ({status})", "skip"
    return status, STAGE_STATUS.get(status, "unknown")


def _counts(counts: Mapping[str, int] | None) -> str:
    if counts is None:
        return NO_STAGE_RECORD
    total = counts.get("items")
    if not isinstance(total, int) or total <= 0:
        return NO_ITEMS
    parts = [
        f"{counts[key]:,} {word}"
        for key, word in COUNT_WORDS
        if isinstance(counts.get(key), int)
        and (key not in _QUIET_COUNTS or counts[key] > 0)
    ]
    head = f"{total:,} item" + ("" if total == 1 else "s")
    return f"{head}: {', '.join(parts)}" if parts else head


def _headline(summary: Mapping[str, Any]) -> tuple[str, ...]:
    """Return each headline value of a stage summary as one line of text."""

    lines = []
    for entry in summary.get("headline") or ():
        if not isinstance(entry, Mapping) or not isinstance(entry.get("label"), str):
            continue
        value = _number(entry.get("value"))
        if value is None:
            continue
        of = _number(entry.get("of"))
        unit = entry.get("unit")
        line = f"{entry['label']}: {value}"
        if of is not None:
            line += f" of {of}"
        if isinstance(unit, str) and unit:
            line += f" {unit}"
        lines.append(line)
    return tuple(lines)


def _number(value: Any) -> str | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return f"{value:,}"
    if isinstance(value, str) and value:
        return value
    return None


def _stage(
    stage: str,
    run: Mapping[str, Any] | None,
    summary: Mapping[str, Any] | None,
    counts: Mapping[str, int] | None,
    output: Path,
    link: Callable[[str, Path], IndexLink],
) -> IndexStage:
    status, tone = _status(run, stage)
    reports: list[IndexLink] = []
    if summary is not None or stage in REPORTING_STAGES:
        report = (summary_report(summary) if summary else None) or (
            DEFAULT_STAGE_REPORT
        )
        reports.append(link("Stage report", output / STAGE_SUMMARY.parent / report))
        reports.append(link("Stage summary", output / STAGE_SUMMARY))
    if stage == SCORE_STAGE:
        reports.extend(link(label, output / name) for label, name in SCORE_FILES)
    owner = summary.get("status") if summary is not None else None
    return IndexStage(
        stage=stage,
        status=status,
        tone=tone,
        counts=_counts(counts),
        summary_status=owner if isinstance(owner, str) and owner else None,
        headline=_headline(summary) if summary is not None else (),
        reports=tuple(reports),
    )


# --- HTML ---------------------------------------------------------------------------


def render_index_html(index: RunIndex) -> str:
    """Return ``index.html``: the index as one self-contained kit page."""

    return kit.page(
        TITLE,
        "developer",
        index.header,
        [
            kit.section(
                "run", "Run", "Which run is this?", kit.fields(list(index.facts))
            ),
            kit.section(
                "reports",
                "Reports",
                "Which pages describe the whole run?",
                Markup(
                    '<ul class="reports">'
                    + kit.join(
                        Markup(f"<li>{_link_html(page)}</li>") for page in index.pages
                    )
                    + "</ul>"
                ),
            ),
            kit.section(
                "stages",
                "Stages",
                "What did each stage do, and where is its report?",
                _stages_html(index.stages),
            ),
            kit.section(
                "pins", "Pins", "Which revisions did the run record?", _pins_html(index)
            ),
        ],
        extra_css=PAGE_CSS,
    )


def _link_html(link: IndexLink) -> Markup:
    if link.href is None:
        return Markup(
            f'<span data-missing="{kit.esc(link.path)}">{kit.esc(link.label)} '
            f"{kit.badge('skip', MISSING)} "
            f'<span class="muted small">{kit.esc(link.path)}</span></span>'
        )
    return Markup(
        f'<a href="{kit.esc(link.href)}">{kit.esc(link.label)}</a> '
        f'<span class="muted small">{kit.esc(link.path)}</span>'
    )


def _stack(parts: Sequence[Any]) -> Markup:
    if not parts:
        return Markup(f'<span class="muted">{kit.esc(NO_REPORT)}</span>')
    return Markup(
        '<div class="stack">'
        + kit.join(Markup(f"<span>{kit.esc(part)}</span>") for part in parts)
        + "</div>"
    )


def _summary_html(stage: IndexStage) -> Markup:
    if stage.summary_status is None:
        return _stack(stage.headline)
    tone = stage.summary_status if stage.summary_status in kit.STATUSES else "unknown"
    return _stack([kit.badge(tone, stage.summary_status), *stage.headline])


def _stages_html(stages: Sequence[IndexStage]) -> Markup:
    columns = (
        kit.Column("Stage"),
        kit.Column("Status"),
        kit.Column("Counts", sortable=False),
        kit.Column("Stage summary", sortable=False),
        kit.Column("Reports", sortable=False),
    )
    rows = [
        kit.Row(
            [
                stage.stage,
                kit.badge(stage.tone, stage.status),
                stage.counts,
                _summary_html(stage),
                _stack([_link_html(report) for report in stage.reports]),
            ],
            facets={"stage": stage.stage},
        )
        for stage in stages
    ]
    return kit.table(columns, rows, "index-stages")


def _pins_html(index: RunIndex) -> Markup:
    parts: list[Any] = []
    if index.repositories:
        parts.append(
            kit.table(
                REPOSITORY_COLUMNS,
                [kit.Row(row) for row in index.repositories],
                "index-pins-repositories",
                caption="Checkouts",
            )
        )
    else:
        parts.append(_muted("No repository pins are recorded."))
    if index.tools:
        parts.append(
            kit.table(
                TOOL_COLUMNS,
                [kit.Row(row) for row in index.tools],
                "index-pins-tools",
                caption="Tools",
            )
        )
    else:
        parts.append(_muted("No tool pins are recorded."))
    if index.locks:
        parts.append(
            kit.disclosure(
                f"Show the {len(index.locks)} contract locks",
                kit.table(
                    _LOCK_COLUMNS,
                    [kit.Row(row) for row in index.locks],
                    "index-contract-locks",
                ),
                id="index-locks",
            )
        )
    else:
        parts.append(_muted("No contract locks are recorded."))
    return kit.join(parts)


def _muted(text: str) -> Markup:
    return Markup(f'<p class="muted small">{kit.esc(text)}</p>')


# --- Markdown -----------------------------------------------------------------------

_MARKDOWN_SPECIAL = str.maketrans(
    {c: f"\\{c}" for c in "\\`*_[]<>|#"} | {"\n": " ", "\r": " "}
)


def _md(text: str) -> str:
    """Return *text* with the characters Markdown would read escaped."""

    return text.translate(_MARKDOWN_SPECIAL)


def _link_md(link: IndexLink) -> str:
    if link.href is None:
        return f"{_md(link.label)}: {MISSING} ({_md(link.path)})"
    return f"[{_md(link.label)}]({link.href})"


def _table_md(header: Sequence[str], rows: Sequence[Sequence[str]]) -> list[str]:
    lines = [
        "| " + " | ".join(_md(cell) for cell in header) + " |",
        "| " + " | ".join("---" for _ in header) + " |",
    ]
    lines.extend("| " + " | ".join(row) + " |" for row in rows)
    return lines


def render_index_markdown(index: RunIndex) -> str:
    """Return ``index.md``: the index's content as Markdown."""

    lines = [f"# {TITLE}", "", "## Run", ""]
    lines.extend(f"- **{_md(label)}:** {_md(value)}" for label, value in index.facts)
    lines += ["", "## Reports", ""]
    lines.extend(f"- {_link_md(page)}" for page in index.pages)
    lines += ["", "## Stages", ""]
    rows = []
    for stage in index.stages:
        summary = [*([stage.summary_status] if stage.summary_status else [])]
        summary.extend(stage.headline)
        rows.append(
            [
                _md(stage.stage),
                _md(stage.status),
                _md(stage.counts),
                "; ".join(_md(part) for part in summary) or NO_REPORT,
                "; ".join(_link_md(report) for report in stage.reports) or NO_REPORT,
            ]
        )
    lines += _table_md(("Stage", "Status", "Counts", "Stage summary", "Reports"), rows)
    lines += ["", "## Pins", "", "### Checkouts", ""]
    lines += (
        _table_md(
            [column.label for column in REPOSITORY_COLUMNS],
            [[_md(cell) for cell in row] for row in index.repositories],
        )
        if index.repositories
        else ["No repository pins are recorded."]
    )
    lines += ["", "### Tools", ""]
    lines += (
        _table_md(
            [column.label for column in TOOL_COLUMNS],
            [[_md(cell) for cell in row] for row in index.tools],
        )
        if index.tools
        else ["No tool pins are recorded."]
    )
    lines += ["", "### Contract locks", ""]
    lines += (
        _table_md(
            [column.label for column in _LOCK_COLUMNS],
            [[_md(cell) for cell in row] for row in index.locks],
        )
        if index.locks
        else ["No contract locks are recorded."]
    )
    return "\n".join(lines) + "\n"


__all__ = [
    "INDEX_HTML",
    "INDEX_MARKDOWN",
    "IndexLink",
    "IndexStage",
    "RunIndex",
    "build_run_index",
    "render_index_html",
    "render_index_markdown",
    "write_run_index",
]
