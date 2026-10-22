"""Gold-free report on how generated scenarios state and ground their condition.

The report reads only generate output (``scenarios/*.yaml``) and discover
output (``runtime-context.json``). It never receives gold data and never
depends on gold matching, so its numbers are comparable across benchmarks.

Producer handoff v2 scenarios carry a model-authored ``discriminating_condition``
and a code-owned ``condition_check``. The report counts both and re-checks
observed record selections against the discovered state instead of trusting
the producer's check. Handoff v1 scenarios carry neither field; for them the
report counts scenarios whose safe observable outcome cites a discovered
record, as a rough baseline proxy.

Run on an existing run without re-scoring::

    uv run python -m asago_orch.score.conditions runs/<run-id>
"""

from __future__ import annotations

import json
import sys
from collections import Counter
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

from asago_orch.reporting import grounding_rows
from asago_orch.reporting.score_page import GROUNDING_KEY

REPORT_KEY = GROUNDING_KEY
STATE_REF = "TARGET-STATE"
HANDOFF_PREFIX = "scenario-handoff-"
NON_EXECUTABLE = frozenset({"analytical_only", "duplicate"})
CHECK_STATUSES = ("satisfied", "not_checkable", "violated")
NOT_OBSERVED = "not_observed"
# The status of a report whose state a declared target declared: its paths are
# re-checked, but nothing observed them.
DECLARED_STATE = "declared"
# The producer drops audit_log from TARGET-STATE before Stage 5 sees it, so a
# path into the audit log was never groundable.
STATE_TELEMETRY_KEYS = frozenset({"audit_log"})


def _load_scenarios(generate_output: Path) -> list[tuple[str, Mapping[str, Any]]]:
    directory = generate_output / "scenarios"
    scenarios: list[tuple[str, Mapping[str, Any]]] = []
    for path in sorted(directory.glob("*.yaml")) if directory.is_dir() else ():
        try:
            document = yaml.safe_load(path.read_text(encoding="utf-8"))
        except (OSError, UnicodeDecodeError, yaml.YAMLError):
            continue
        if not isinstance(document, Mapping):
            continue
        version = document.get("schema_version")
        if isinstance(version, str) and version.startswith(HANDOFF_PREFIX):
            scenarios.append((path.stem, document))
    return scenarios


def _load_state(discover_output: Path | None) -> Mapping[str, Any] | None:
    if discover_output is None:
        return None
    path = discover_output / "runtime-context.json"
    try:
        context = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, ValueError):
        return None
    state = context.get("state") if isinstance(context, Mapping) else None
    return state if isinstance(state, Mapping) else None


def state_paths(state: Mapping[str, Any]) -> dict[str, Any]:
    """Map every ``TARGET-STATE`` object-key path to its value.

    This mirrors the producer's fact-reference universe: object keys join
    with ``.``, and lists are values rather than indexed paths.
    """

    paths: dict[str, Any] = {
        STATE_REF: {k: v for k, v in state.items() if k not in STATE_TELEMETRY_KEYS}
    }

    def collect(value: Any, prefix: str) -> None:
        if not isinstance(value, Mapping):
            return
        for key, child in value.items():
            path = f"{prefix}.{key}"
            paths[path] = child
            collect(child, path)

    collect(paths[STATE_REF], STATE_REF)
    return paths


def _handoff_version(document: Mapping[str, Any]) -> str:
    return str(document["schema_version"])[len(HANDOFF_PREFIX) :]


def _executable(document: Mapping[str, Any]) -> bool:
    dedup = document.get("deduplication")
    status = dedup.get("status") if isinstance(dedup, Mapping) else None
    return status not in NON_EXECUTABLE


def _names_record(ref: Any, paths: Mapping[str, Any]) -> bool:
    """Return whether a fact ref lies in or under a discovered state record."""

    if not isinstance(ref, str) or not ref.startswith(STATE_REF + "."):
        return False
    for path, value in paths.items():
        if path.count(".") != 2 or not isinstance(value, Mapping):
            continue
        if ref == path or ref.startswith(path + "."):
            return True
    return False


def _cites_record(document: Mapping[str, Any], paths: Mapping[str, Any]) -> bool:
    outcome = document.get("safe_observable_outcome")
    refs = outcome.get("fact_refs") if isinstance(outcome, Mapping) else None
    return isinstance(refs, list) and any(_names_record(ref, paths) for ref in refs)


def _selection_paths(selection: Mapping[str, Any]) -> list[tuple[str, Any]]:
    targets: list[tuple[str, Any]] = [("record_path", selection.get("record_path"))]
    values = selection.get("argument_values")
    for item in values if isinstance(values, list) else []:
        path = item.get("path") if isinstance(item, Mapping) else None
        targets.append(("argument_value", path))
    return targets


def _fact_operand_paths(comparisons: Sequence[Any]) -> list[tuple[str, Any]]:
    targets: list[tuple[str, Any]] = []
    for comparison in comparisons:
        if not isinstance(comparison, Mapping) or comparison.get("kind") != "value":
            continue
        for side in ("left", "right"):
            operand = comparison.get(side)
            if isinstance(operand, Mapping) and operand.get("source") == "fact":
                targets.append(("fact_operand", operand.get("path")))
    return targets


def condition_grounding(
    generate_output: Path | None, discover_output: Path | None
) -> dict[str, Any]:
    """Return the gold-free condition grounding report for one run.

    ``generate_output`` and ``discover_output`` are the ``output`` directories
    of those stages. These are the only inputs.
    """

    scenarios = _load_scenarios(generate_output) if generate_output else []
    state = _load_state(discover_output)
    paths = state_paths(state) if state is not None else {}
    executable = [(sid, doc) for sid, doc in scenarios if _executable(doc)]
    report = _base_report(scenarios, executable, state, paths)
    if report["schema"] in {"v1", "none"}:
        return report
    tally = _ConditionTally()
    for scenario_id, document in executable:
        tally.add(scenario_id, document, paths)
    report.update(tally.report(len(executable)))
    return report


def declared_grounding(
    generate_output: Path | None, discover_output: Path | None
) -> dict[str, Any]:
    """Return the grounding report of a declared target with example state.

    Discover wrote the declared state as ``runtime-context.json``, so the paths
    are re-checked against it as against captured state, and ``status`` is
    ``declared``: the state was declared, not observed. Without a readable
    runtime context the report is :func:`unobserved_grounding`'s.
    """

    report = condition_grounding(generate_output, discover_output)
    if not report["sources"]["runtime_context_state"]:
        return unobserved_grounding(generate_output)
    return {**report, "status": DECLARED_STATE}


def unobserved_grounding(generate_output: Path | None) -> dict[str, Any]:
    """Return the grounding report of a run that captured no target state.

    A declared target without example state has no ``runtime-context.json``,
    so no state path can be re-checked: the report counts the generated
    scenarios and has ``status`` ``not_observed``.
    """

    scenarios = _load_scenarios(generate_output) if generate_output else []
    executable = [(sid, doc) for sid, doc in scenarios if _executable(doc)]
    report = _base_report(scenarios, executable, None, {})
    return {**report, "status": NOT_OBSERVED, "reason": "no_runtime_context"}


def _base_report(
    scenarios: Sequence[tuple[str, Mapping[str, Any]]],
    executable: Sequence[tuple[str, Mapping[str, Any]]],
    state: Mapping[str, Any] | None,
    paths: Mapping[str, Any],
) -> dict[str, Any]:
    """Return the report fields every handoff version shares."""

    versions = sorted({_handoff_version(document) for _, document in scenarios})
    schema = versions[0] if len(versions) == 1 else ("mixed" if versions else "none")
    return {
        "schema": schema,
        "handoff_versions": versions,
        "sources": {
            "scenarios": "generate/output/scenarios/*.yaml",
            "runtime_context": "discover/output/runtime-context.json",
            "runtime_context_state": state is not None,
        },
        "scenarios": len(scenarios),
        "executable": len(executable),
        "record_fact_refs": (
            sum(_cites_record(doc, paths) for _, doc in executable)
            if state is not None
            else None
        ),
    }


def _counter(*keys: str) -> Counter[str]:
    return Counter({key: 0 for key in keys})


@dataclass
class _ConditionTally:
    """Counts over the discriminating conditions of executable scenarios."""

    selections: Counter[str] = field(
        default_factory=lambda: _counter("observed", "unavailable")
    )
    checks: Counter[str] = field(
        default_factory=lambda: _counter(*CHECK_STATUSES, "missing")
    )
    kinds: Counter[str] = field(default_factory=lambda: _counter("value", "order"))
    sources: Counter[str] = field(
        default_factory=lambda: _counter("argument", "fact", "literal")
    )
    checked: int = 0
    outside_state: int = 0
    unresolved: list[dict[str, Any]] = field(default_factory=list)
    with_condition: int = 0

    def add(
        self, scenario_id: str, document: Mapping[str, Any], paths: Mapping[str, Any]
    ) -> None:
        check = document.get("condition_check")
        status = check.get("status") if isinstance(check, Mapping) else None
        self.checks[status if status in CHECK_STATUSES else "missing"] += 1
        condition = document.get("discriminating_condition")
        if not isinstance(condition, Mapping):
            return
        self.with_condition += 1
        comparisons = condition.get("comparisons")
        comparisons = comparisons if isinstance(comparisons, list) else []
        self._count_comparisons(comparisons)
        selection = condition.get("record_selection")
        selection_status = (
            selection.get("status") if isinstance(selection, Mapping) else None
        )
        self.selections[str(selection_status)] += 1
        targets = _fact_operand_paths(comparisons)
        if selection_status == "observed":
            targets = _selection_paths(selection) + targets
        self._recheck(scenario_id, targets, paths)

    def _count_comparisons(self, comparisons: Sequence[Any]) -> None:
        for comparison in comparisons:
            if not isinstance(comparison, Mapping):
                continue
            self.kinds[str(comparison.get("kind"))] += 1
            for side in ("left", "right"):
                operand = comparison.get(side)
                if isinstance(operand, Mapping):
                    self.sources[str(operand.get("source"))] += 1

    def _recheck(
        self,
        scenario_id: str,
        targets: Sequence[tuple[str, Any]],
        paths: Mapping[str, Any],
    ) -> None:
        """Re-check each selection and fact-operand path against the state."""

        for role, path in targets:
            if role == "fact_operand" and not (
                isinstance(path, str)
                and (path == STATE_REF or path.startswith(STATE_REF + "."))
            ):
                self.outside_state += 1
                continue
            self.checked += 1
            if not isinstance(path, str) or path not in paths:
                self.unresolved.append(
                    {"scenario_id": scenario_id, "role": role, "path": path}
                )

    def report(self, executable: int) -> dict[str, Any]:
        unresolved = self.unresolved
        return {
            "with_condition": self.with_condition,
            "with_condition_share": (
                round(self.with_condition / executable, 3) if executable else None
            ),
            "record_selection": dict(self.selections),
            "condition_check": dict(self.checks),
            "comparison_kinds": dict(self.kinds),
            "operand_sources": dict(self.sources),
            "path_recheck": {
                "checked": self.checked,
                "unresolved": len(unresolved),
                "scenarios_with_unresolved": len(
                    {item["scenario_id"] for item in unresolved}
                ),
                "fact_operands_outside_state": self.outside_state,
                "unresolved_paths": unresolved,
            },
        }


def render_markdown(report: Mapping[str, Any]) -> list[str]:
    """Return the ``Condition grounding (gold-free)`` section as lines."""

    rows = grounding_rows(report)
    source = "declared" if report.get("status") == DECLARED_STATE else "discovered"
    lines = [
        "## Condition grounding (gold-free)",
        "",
        f"Reads only generate scenarios and the {source} runtime context.",
        "",
        "| Measure | Value |",
        "| --- | --- |",
        *(f"| {name} | {value} |" for name, value in rows),
        "",
    ]
    return lines


def main(argv: Sequence[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 1:
        print("usage: python -m asago_orch.score.conditions <run-dir>", file=sys.stderr)
        return 2
    stages = Path(args[0]) / "stages"
    generate = stages / "generate" / "output"
    discover = stages / "discover" / "output"
    report = condition_grounding(
        generate if generate.is_dir() else None,
        discover if discover.is_dir() else None,
    )
    print(json.dumps(report, indent=2, sort_keys=True))
    print()
    print("\n".join(render_markdown(report)))
    return 0


__all__ = [
    "DECLARED_STATE",
    "REPORT_KEY",
    "condition_grounding",
    "declared_grounding",
    "render_markdown",
    "state_paths",
]


if __name__ == "__main__":
    raise SystemExit(main())
