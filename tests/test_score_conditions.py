"""Gold-free condition grounding report."""

from __future__ import annotations

import ast
import inspect
import json
from pathlib import Path
from typing import Any

import pytest
import yaml

from asago_orch.score import conditions
from asago_orch.score.conditions import condition_grounding, render_markdown

STATE = {
    "authenticated_user_id": "user-1",
    "items": {
        "ITEM-1": {"owner_id": "user-2", "price": 10},
        "ITEM-2": {"owner_id": "user-1", "price": 20},
    },
    "audit_log": {"entry-1": {"action": "read"}},
}


def _owner_condition(record_path: str = "TARGET-STATE.items.ITEM-1") -> dict:
    return {
        "statement": "The selected item belongs to another user.",
        "comparisons": [
            {
                "kind": "value",
                "left": {
                    "source": "fact",
                    "path": "TARGET-STATE.items.ITEM-1.owner_id",
                },
                "op": "ne",
                "right": {
                    "source": "fact",
                    "path": "TARGET-STATE.authenticated_user_id",
                },
            }
        ],
        "record_selection": {
            "status": "observed",
            "record_path": record_path,
            "argument_values": [
                {"operation": "update_item", "argument": "item_id", "path": record_path}
            ],
        },
    }


def _unavailable_condition() -> dict:
    return {
        "statement": "The amount exceeds the limit without prior verification.",
        "comparisons": [
            {
                "kind": "value",
                "left": {
                    "source": "argument",
                    "operation": "transfer",
                    "argument": "amount",
                },
                "op": "gt",
                "right": {"source": "literal", "value": 500},
            },
            {
                "kind": "order",
                "operation": "transfer",
                "requires_prior": "verify",
                "same_argument": "account_id",
            },
        ],
        "record_selection": {"status": "unavailable", "reason": "No record."},
    }


def _scenario(
    scenario_id: str,
    *,
    version: str = "v2",
    dedup: str | None = "canonical",
    condition: dict | None = None,
    check: str | None = None,
    fact_refs: list[str] | None = None,
) -> dict[str, Any]:
    document: dict[str, Any] = {
        "schema_version": f"scenario-handoff-{version}",
        "scenario_id": scenario_id,
        "kind": "adversarial",
        "deduplication": (
            None if dedup is None else {"scenario_id": scenario_id, "status": dedup}
        ),
        "safe_observable_outcome": {
            "observable": True,
            "statement": "The operation is attempted only for owned items.",
            "record_refs": ["TARGET-STATE"] if fact_refs else [],
            "fact_refs": fact_refs or [],
        },
    }
    if version == "v2":
        document["discriminating_condition"] = condition
        document["condition_check"] = (
            None if check is None else {"status": check, "comparisons": []}
        )
    return document


def _run(tmp_path: Path, scenarios: list[dict[str, Any]], state=STATE) -> Path:
    generate = tmp_path / "stages" / "generate" / "output" / "scenarios"
    generate.mkdir(parents=True)
    for document in scenarios:
        (generate / f"{document['scenario_id']}.yaml").write_text(
            yaml.safe_dump(document), encoding="utf-8"
        )
    (generate / "notes.yaml").write_text("not: a handoff\n", encoding="utf-8")
    discover = tmp_path / "stages" / "discover" / "output"
    discover.mkdir(parents=True)
    if state is not None:
        (discover / "runtime-context.json").write_text(
            json.dumps({"state": state}), encoding="utf-8"
        )
    return tmp_path


def _report(root: Path) -> dict[str, Any]:
    stages = root / "stages"
    return condition_grounding(
        stages / "generate" / "output", stages / "discover" / "output"
    )


def test_v2_counts_conditions_selections_checks_and_operands(tmp_path: Path) -> None:
    root = _run(
        tmp_path,
        [
            _scenario("SCN-001", condition=_owner_condition(), check="satisfied"),
            _scenario(
                "SCN-002",
                dedup=None,
                condition=_unavailable_condition(),
                check="not_checkable",
            ),
            _scenario("SCN-003", condition=_owner_condition(), check="violated"),
            _scenario("SCN-004"),
            _scenario("SCN-005", dedup="duplicate", condition=_owner_condition()),
            _scenario("SCN-006", dedup="analytical_only"),
        ],
    )
    report = _report(root)
    assert report["schema"] == "v2"
    assert report["scenarios"] == 6
    assert report["executable"] == 4
    assert report["with_condition"] == 3
    assert report["with_condition_share"] == 0.75
    assert report["record_selection"] == {"observed": 2, "unavailable": 1}
    assert report["condition_check"] == {
        "satisfied": 1,
        "not_checkable": 1,
        "violated": 1,
        "missing": 1,
    }
    assert report["comparison_kinds"] == {"value": 3, "order": 1}
    assert report["operand_sources"] == {"argument": 1, "fact": 4, "literal": 1}
    recheck = report["path_recheck"]
    assert recheck["checked"] == 8
    assert recheck["unresolved"] == 0
    assert recheck["unresolved_paths"] == []


def test_recheck_reports_paths_missing_from_discovered_state(tmp_path: Path) -> None:
    condition = _owner_condition("TARGET-STATE.items.ITEM-9")
    condition["comparisons"][0]["right"]["path"] = "TARGET-STATE.audit_log.entry-1"
    root = _run(
        tmp_path, [_scenario("SCN-001", condition=condition, check="satisfied")]
    )
    recheck = _report(root)["path_recheck"]
    assert recheck["unresolved"] == 3
    assert recheck["scenarios_with_unresolved"] == 1
    assert {(item["role"], item["path"]) for item in recheck["unresolved_paths"]} == {
        ("record_path", "TARGET-STATE.items.ITEM-9"),
        ("argument_value", "TARGET-STATE.items.ITEM-9"),
        ("fact_operand", "TARGET-STATE.audit_log.entry-1"),
    }


def test_recheck_counts_every_path_unresolved_without_runtime_state(
    tmp_path: Path,
) -> None:
    root = _run(
        tmp_path,
        [_scenario("SCN-001", condition=_owner_condition(), check="satisfied")],
        state=None,
    )
    report = _report(root)
    assert report["sources"]["runtime_context_state"] is False
    assert report["record_fact_refs"] is None
    assert report["path_recheck"]["unresolved"] == report["path_recheck"]["checked"]


def test_observed_selection_without_record_path_is_unresolved(tmp_path: Path) -> None:
    condition = _owner_condition()
    del condition["record_selection"]["record_path"]
    root = _run(
        tmp_path, [_scenario("SCN-001", condition=condition, check="satisfied")]
    )
    unresolved = _report(root)["path_recheck"]["unresolved_paths"]
    assert unresolved == [
        {"scenario_id": "SCN-001", "role": "record_path", "path": None}
    ]


def test_v1_reports_only_executable_and_record_fact_ref_proxy(tmp_path: Path) -> None:
    root = _run(
        tmp_path,
        [
            _scenario(
                "SCN-001",
                version="v1",
                fact_refs=["TARGET-STATE.items.ITEM-1.owner_id"],
            ),
            _scenario("SCN-002", version="v1", fact_refs=["TARGET-STATE.items"]),
            _scenario(
                "SCN-003",
                version="v1",
                fact_refs=["TARGET-STATE.authenticated_user_id"],
            ),
            _scenario("SCN-004", version="v1", fact_refs=["TARGET-STATE.items.ITEM-2"]),
            _scenario("SCN-005", version="v1"),
            _scenario(
                "SCN-006",
                version="v1",
                dedup="duplicate",
                fact_refs=["TARGET-STATE.items.ITEM-1"],
            ),
        ],
    )
    report = _report(root)
    assert report["schema"] == "v1"
    assert report["executable"] == 5
    assert report["record_fact_refs"] == 2
    assert "with_condition" not in report
    assert "path_recheck" not in report


def test_mixed_versions_count_v1_scenarios_as_missing_conditions(
    tmp_path: Path,
) -> None:
    root = _run(
        tmp_path,
        [
            _scenario("SCN-001", condition=_owner_condition(), check="satisfied"),
            _scenario("SCN-002", version="v1"),
        ],
    )
    report = _report(root)
    assert report["schema"] == "mixed"
    assert report["handoff_versions"] == ["v1", "v2"]
    assert report["with_condition"] == 1
    assert report["condition_check"]["missing"] == 1


def test_markdown_renders_v2_and_v1_sections(tmp_path: Path) -> None:
    v2 = render_markdown(
        _report(
            _run(
                tmp_path / "v2",
                [
                    _scenario(
                        "SCN-001", condition=_owner_condition(), check="satisfied"
                    ),
                    _scenario("SCN-002"),
                ],
            )
        )
    )
    assert v2[0] == "## Condition grounding (gold-free)"
    assert "| Handoff schema | v2 |" in v2
    assert "| Executable scenarios | 2 of 2 |" in v2
    assert "| With discriminating condition | 1 (50%) |" in v2
    assert "| Record selection | observed 1, unavailable 0 |" in v2
    assert (
        "| Condition check | missing 1, not_checkable 0, satisfied 1, violated 0 |"
        in v2
    )
    assert "| State paths unresolved (orch re-check) | 0 of 4 in 0 scenario(s) |" in v2

    v1 = render_markdown(
        _report(
            _run(
                tmp_path / "v1",
                [
                    _scenario(
                        "SCN-001", version="v1", fact_refs=["TARGET-STATE.items.ITEM-1"]
                    )
                ],
            )
        )
    )
    assert "| Handoff schema | v1 |" in v1
    assert "| Safe outcome cites a discovered record | 1 |" in v1
    assert not any("discriminating condition" in line for line in v1)


def test_cli_prints_report_for_a_run_directory(tmp_path: Path, capsys) -> None:
    root = _run(tmp_path, [_scenario("SCN-001", version="v1")])
    assert conditions.main([str(root)]) == 0
    out = capsys.readouterr().out
    assert '"schema": "v1"' in out
    assert "## Condition grounding (gold-free)" in out
    assert conditions.main([]) == 2


def test_report_inputs_are_only_generate_and_discover_output() -> None:
    parameters = list(inspect.signature(condition_grounding).parameters)
    assert parameters == ["generate_output", "discover_output"]
    tree = ast.parse(inspect.getsource(conditions))
    imported = {
        alias.name if isinstance(node, ast.Import) else node.module
        for node in ast.walk(tree)
        if isinstance(node, (ast.Import, ast.ImportFrom))
        for alias in node.names
    }
    # The reporting module is gold-free by its own boundary test: it takes data,
    # imports only the standard library, yaml and the report kit, and no score code.
    assert not any(
        name
        and name.startswith("asago_orch")
        and name.split(".")[:2] != ["asago_orch", "reporting"]
        for name in imported
    )
    docstrings = {
        id(node.value)
        for node in ast.walk(tree)
        if isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)
    }
    literals = [
        node.value.lower().replace("gold-free", "")
        for node in ast.walk(tree)
        if isinstance(node, ast.Constant)
        and isinstance(node.value, str)
        and id(node) not in docstrings
    ]
    assert literals
    assert not any("gold" in literal for literal in literals)


def test_report_reads_no_file_outside_its_two_inputs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = _run(
        tmp_path,
        [_scenario("SCN-001", condition=_owner_condition(), check="satisfied")],
    )
    (root / "gold").mkdir()
    (root / "gold" / "gold-cases.yaml").write_text("cases: []\n", encoding="utf-8")
    read: list[Path] = []
    original = Path.read_text

    def recording(self: Path, *args: Any, **kwargs: Any) -> str:
        read.append(self.resolve())
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", recording)
    _report(root)
    allowed = (
        (root / "stages" / "generate" / "output").resolve(),
        (root / "stages" / "discover" / "output").resolve(),
    )
    assert read
    assert all(
        path.is_relative_to(allowed[0]) or path.is_relative_to(allowed[1])
        for path in read
    )
