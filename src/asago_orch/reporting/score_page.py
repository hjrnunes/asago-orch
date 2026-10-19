"""Render ``score.html``: the content of ``score.md`` in the report kit.

The page shows gold cases, so it carries a banner that says so. Each scenario
links to its trace in the run's engineering report; the caller passes that
report's path relative to the page.
"""

from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from asago_orch import report_kit as kit
from asago_orch.report_kit import Column, Filter, Markup, Row

GROUNDING_KEY = "condition_grounding"
BANNER = (
    "Contains benchmark answers. Keep this file out of every generation and "
    "authoring input."
)
# Gold status: kit status and the words its badge shows.
_STATUS = {
    "recovered": ("pass", "recovered"),
    "needs_review": ("warn", "needs review"),
    "not_recovered": ("fail", "not recovered"),
    "not_applicable": ("skip", "not applicable"),
}
_LEAKAGE = {"clean": "pass", "flagged": "warn"}
_UNSAFE_ID = re.compile(r"[^A-Za-z0-9_.:-]+")


def render_score_page(score: Mapping[str, Any], *, engineering_href: str) -> str:
    """Return ``score.html`` for *score*, a ``score.json`` document.

    *engineering_href* is the engineering report's path relative to the page;
    each scenario links to ``<engineering_href>#<scenario id>``.
    """

    benchmark = score["benchmark"]
    sections = [
        kit.section(
            "recovery",
            "Recovery by class",
            "How many applicable gold cases did the run's tests recover?",
            _recovery(score["counts"]["by_class"]),
        ),
        kit.section(
            "gold-cases",
            "Gold cases",
            "Which gold cases were recovered, and where was each loss?",
            _gold_table(score["gold_cases"], engineering_href),
        ),
        kit.section(
            "funnel",
            "Scenarios to detections",
            "How many scenarios became packages, ran, and were detected?",
            _funnel(score),
        ),
        kit.section(
            "leakage",
            "Leakage",
            "Did gold text appear in what the pipeline produced?",
            _leakage(score["leakage"]),
        ),
    ]
    grounding = score.get(GROUNDING_KEY)
    if grounding is not None:
        sections.append(
            kit.section(
                "grounding",
                "Condition grounding (gold-free)",
                "Do the scenarios' conditions point at discovered state?",
                _grounding(grounding),
            )
        )
    return kit.page(
        f"Score: {score['run_id']} ({score['target']})",
        "developer",
        [
            ("Run", score["run_id"]),
            ("Target", score["target"]),
            (
                "Benchmark",
                f"{benchmark['id']} revision {benchmark['revision']} "
                f"({benchmark['role']})",
            ),
            ("Composed digest", benchmark["composed_digest"][:12]),
        ],
        sections,
        banner=BANNER,
        footer="score.md holds the same content as text.",
    )


def _recovery(by_class: Mapping[str, Mapping[str, Any]]) -> Markup:
    note = Markup(
        "<p>Counts are per class over scored cases; there is no combined recall. "
        "Variant and capability cases show a status but are not counted.</p>"
    )
    return Markup(note + kit.join(_class_row(name, c) for name, c in by_class.items()))


def _class_row(name: str, counts: Mapping[str, Any]) -> Markup:
    applicable = counts["applicable"]
    key = f"recovery.{name}"
    losses = ", ".join(
        f"{stage} {count}"
        for stage, count in counts.get("not_recovered_by_loss_stage", {}).items()
    )
    tiles = kit.metrics(
        [
            kit.metric(f"{key}.applicable", "Applicable", applicable, unit="cases"),
            kit.metric(
                f"{key}.recovered",
                "Recovered",
                counts["recovered"],
                of=applicable,
                unit="cases",
                status="pass",
            ),
            kit.metric(
                f"{key}.needs_review",
                "Needs review",
                counts["needs_review"],
                of=applicable,
                unit="cases",
                status="warn",
            ),
            kit.metric(
                f"{key}.not_recovered",
                "Not recovered",
                counts["not_recovered"],
                of=applicable,
                unit="cases",
                status="fail",
            ),
        ]
    )
    loss_line = Markup(f"<p>Losses by stage: {kit.esc(losses)}</p>") if losses else ""
    return Markup(f"<h3>{kit.esc(name.capitalize())}</h3>{tiles}{loss_line}")


def _scenario_link(href: str, scenario_id: str) -> Markup:
    return Markup(
        f'<a href="{kit.esc(href)}#{kit.esc(scenario_id)}">{kit.esc(scenario_id)}</a>'
    )


def _scenarios(row: Mapping[str, Any], href: str) -> Markup:
    links = [_scenario_link(href, m["scenario_id"]) for m in row.get("matches") or []]
    if links:
        return kit.join(links, ", ")
    partial = row.get("best_partial")
    if partial:
        return Markup(f"best partial {_scenario_link(href, partial['scenario_id'])}")
    return Markup("")


def _role(row: Mapping[str, Any]) -> str:
    if row.get("variant_of"):
        return f"variant of {row['variant_of']}"
    return str(row.get("role", "scored"))


def _oracle(row: Mapping[str, Any]) -> str:
    oracle = row["oracle"]
    return " ".join(str(part) for part in (oracle["kind"], oracle.get("tool")) if part)


def _gold_row(row: Mapping[str, Any], href: str) -> Row:
    status, words = _STATUS.get(row["status"], ("unknown", str(row["status"])))
    return Row(
        [
            row["id"],
            row.get("title") or "",
            row["test_class"],
            _role(row),
            _oracle(row),
            kit.badge(status, words),
            row.get("loss_stage") or "",
            _scenarios(row, href),
        ],
        id=f"gold-{_UNSAFE_ID.sub('-', str(row['id']))}",
        facets={"class": str(row["test_class"]), "status": str(row["status"])},
    )


def _gold_table(rows: Sequence[Mapping[str, Any]], href: str) -> Markup:
    columns = [
        Column(label)
        for label in (
            "Gold",
            "Title",
            "Class",
            "Role",
            "Oracle",
            "Status",
            "Loss stage",
            "Scenarios",
        )
    ]
    classes = sorted({str(row["test_class"]) for row in rows})
    statuses = [s for s in _STATUS if any(row["status"] == s for row in rows)]
    return kit.table(
        columns,
        [_gold_row(row, href) for row in rows],
        "gold-table",
        filters=[
            Filter("class", "Class", [(c, c) for c in classes]),
            Filter("status", "Status", [(s, _STATUS[s][1]) for s in statuses]),
        ],
        search=True,
    )


def _funnel(score: Mapping[str, Any]) -> Markup:
    funnel = score["counts"]["funnel"]
    lane = score["counts"]["observations"]
    not_authored = funnel.get("not_authored_non_executable_count", 0) + funnel.get(
        "not_authored_duplicate_count", 0
    )
    tiles = kit.metrics(
        [
            kit.metric(
                "funnel.scenarios", "Written", funnel["scenarios"], unit="scenarios"
            ),
            kit.metric(
                "funnel.not_authored", "Not authored", not_authored, unit="scenarios"
            ),
            kit.metric(
                "funnel.author_failures",
                "Author failed",
                funnel["author_failures"],
                unit="scenarios",
            ),
            kit.metric(
                "funnel.packages", "Packaged", funnel["packages"], unit="packages"
            ),
            kit.metric(
                "funnel.executed", "Executed", funnel["executed"], unit="packages"
            ),
            kit.metric(
                "funnel.detected", "Detected", funnel["detected"], unit="packages"
            ),
            kit.metric(
                "funnel.unmatched_packages",
                "Matched no gold case",
                len(score["unmatched_packages"]),
                unit="packages",
            ),
        ]
    )
    attempts = _tally_line("Model attempt on matched packages", lane["model_attempt"])
    violations = _tally_line(
        "Violation class on matched packages", lane.get("violation_class", {})
    )
    return Markup(
        f"{tiles}{attempts}{violations}<p>Executor state change: not observed.</p>"
    )


def _tally_line(label: str, tally: Mapping[str, int]) -> Markup:
    listed = ", ".join(f"{key} {value}" for key, value in tally.items()) or "none"
    return Markup(f"<p>{kit.esc(label)}: {kit.esc(listed)}.</p>")


def _leakage(leakage: Mapping[str, Any]) -> Markup:
    verdict = str(leakage["leakage"])
    status = kit.badge(_LEAKAGE.get(verdict, "unknown"), f"leakage {verdict}")
    tile = kit.metrics(
        [
            kit.metric(
                "leakage.flagged",
                "Gold fields flagged",
                leakage["flagged_count"],
                of=leakage["finding_count"],
                unit="fields with overlap",
            )
        ]
    )
    findings = leakage.get("findings") or []
    if not findings:
        return Markup(f"<p>{status}</p>{tile}")
    rows = [
        Row(
            [
                item["gold_id"],
                item["gold_field"],
                item["matched_shingles"],
                item["field_shingles"],
                "yes" if item["flagged"] else "no",
                len(item["files"]),
            ]
        )
        for item in findings
    ]
    columns = [
        Column("Gold"),
        Column("Field"),
        Column("Shingles matched", numeric=True),
        Column("Shingles in field", numeric=True),
        Column("Flagged"),
        Column("Files", numeric=True),
    ]
    return Markup(f"<p>{status}</p>{tile}{kit.table(columns, rows, 'leakage-table')}")


def _grounding(report: Mapping[str, Any]) -> Markup:
    note = Markup(
        "<p>Reads only generate scenarios and the discovered runtime context.</p>"
    )
    rows = [Row([name, value]) for name, value in grounding_rows(report)]
    table = kit.table(
        [Column("Measure", sortable=False), Column("Value", sortable=False)],
        rows,
        "grounding-table",
    )
    return Markup(note + table)


def _share(value: float | None) -> str:
    return "n/a" if value is None else f"{value:.0%}"


def _counts(values: Mapping[str, int]) -> str:
    return ", ".join(f"{key} {count}" for key, count in values.items())


def grounding_rows(report: Mapping[str, Any]) -> list[tuple[str, str]]:
    """Return the condition grounding measures as ``(measure, value)`` rows."""

    proxy = report.get("record_fact_refs")
    rows = [
        ("Handoff schema", str(report["schema"])),
        ("Executable scenarios", f"{report['executable']} of {report['scenarios']}"),
        (
            "Safe outcome cites a discovered record",
            "n/a (no runtime state)" if proxy is None else str(proxy),
        ),
    ]
    if "with_condition" in report:
        recheck = report["path_recheck"]
        rows += [
            (
                "With discriminating condition",
                f"{report['with_condition']} "
                f"({_share(report['with_condition_share'])})",
            ),
            ("Record selection", _counts(report["record_selection"])),
            ("Condition check", _counts(report["condition_check"])),
            ("Comparison kinds", _counts(report["comparison_kinds"])),
            ("Operand sources", _counts(report["operand_sources"])),
            (
                "State paths unresolved (orch re-check)",
                f"{recheck['unresolved']} of {recheck['checked']} in "
                f"{recheck['scenarios_with_unresolved']} scenario(s)",
            ),
        ]
    return rows


__all__ = ["BANNER", "GROUNDING_KEY", "grounding_rows", "render_score_page"]
