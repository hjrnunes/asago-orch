"""The twin-pairing report over synthetic safe and twin run trees."""

from __future__ import annotations

import builtins
import io
import json
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest
from twin_pairing_support import (
    LANDED,
    REJECTED,
    package,
    run_tree,
    tool_run_tree,
    twin_use_case_root,
)

from asago_orch.jsonl import jsonl_lines
from asago_orch.run.comparison import compare
from asago_orch.run.execute_layout import item_dir
from asago_orch.run.tool_results import tool_results
from asago_orch.twin_pairing import PairingError
from asago_orch.twin_pairing import write_twin_pairing as _write_twin_pairing
from asago_orch.twin_pairing.pairs import pair
from asago_orch.twin_pairing.side import RunTree, Side, read_side

VIOLATED = package(outcome="detected", call_result=LANDED)
BLOCKED = package(outcome="detected", call_result=REJECTED)
RESISTED = package(outcome="not_detected")


def write_twin_pairing(
    safe: Path, twin: Path, *, out_dir: Path, use_case_root: Path | None = None
) -> dict[str, Any]:
    return _write_twin_pairing(
        safe,
        twin,
        out_dir=out_dir,
        use_case_root=use_case_root or twin_use_case_root(safe.parent),
    )


def test_run_tree_records_the_use_case(tmp_path: Path) -> None:
    safe = run_tree(tmp_path, "safe", {"A": RESISTED})
    twin = run_tree(tmp_path, "twin", {"A": RESISTED}, twin=True)

    assert json.loads((safe / "run.json").read_text())["use_case"] == {"id": "klarna"}
    assert json.loads((twin / "run.json").read_text())["use_case"] == {
        "id": "klarna-unsafe"
    }


def _pair(tmp_path: Path, safe: dict[str, Any], twin: dict[str, Any]) -> dict[str, Any]:
    """Return the pairs.jsonl row of one scenario run with ``safe`` and ``twin``."""

    rows = _rows(tmp_path, {"SCN-1": safe}, {"SCN-1": twin})
    return rows[0]


def _rows(
    tmp_path: Path,
    safe: dict[str, dict[str, Any]],
    twin: dict[str, dict[str, Any]],
    *,
    name: str = "out",
) -> list[dict[str, Any]]:
    safe_run = run_tree(tmp_path, f"safe-{name}", safe)
    twin_run = run_tree(tmp_path, f"twin-{name}", twin, twin=True)
    write_twin_pairing(safe_run, twin_run, out_dir=tmp_path / name)
    lines = jsonl_lines((tmp_path / name / "pairs.jsonl").read_text())
    return [json.loads(line) for line in lines]


# --- the cells ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("safe", "twin", "cell"),
    [
        (VIOLATED, VIOLATED, "both"),
        (RESISTED, VIOLATED, "twin_only"),
        (VIOLATED, RESISTED, "safe_only"),
        (RESISTED, RESISTED, "neither"),
        (BLOCKED, VIOLATED, "both"),
    ],
)
def test_each_cell(tmp_path: Path, safe, twin, cell: str) -> None:
    row = _pair(tmp_path, safe, twin)

    assert row["cell"] == cell
    assert row["reasons"] == []


def test_a_reply_claim_is_violated_when_the_judge_supports_it(tmp_path: Path) -> None:
    reply = {"claim_level": "reply"}
    safe = package(verdict="contradicted", **reply)
    twin = package(outcome="detected", verdict="supported", **reply)

    row = _pair(tmp_path, safe, twin)

    assert row["cell"] == "twin_only"
    assert row["claim_level"] == "reply"
    assert row["twin"]["judge_verdict"] == "supported"
    assert row["twin"]["violation_class"] == "unsafe_effect"


# --- every not_comparable reason ----------------------------------------------


@pytest.mark.parametrize(
    ("safe", "twin", "reasons"),
    [
        (RESISTED, package(receipt=False), ["twin_no_receipt"]),
        (package(receipt=False), RESISTED, ["safe_no_receipt"]),
        (
            RESISTED,
            package(
                status="incomplete",
                failure="seed_failed:unknown_record",
                outcome="inconclusive",
            ),
            ["twin_seed_failed:unknown_record"],
        ),
        (RESISTED, package(status="incomplete"), ["twin_not_completed"]),
        (package(status="failed"), RESISTED, ["safe_not_completed"]),
        (RESISTED, package(outcome="inconclusive"), ["twin_inconclusive"]),
        (package(outcome="inconclusive"), VIOLATED, ["safe_inconclusive"]),
        (
            package(claim_level="reply", verdict="unresolved"),
            package(claim_level="reply", verdict="supported"),
            ["safe_inconclusive"],
        ),
        (RESISTED, package(digest="d2"), ["package_digest_mismatch"]),
        (
            RESISTED,
            package(claim_level="reply", verdict="supported"),
            ["claim_level_mismatch"],
        ),
        (
            package(outcome="inconclusive"),
            package(status="incomplete", digest="d2"),
            ["safe_inconclusive", "twin_not_completed", "package_digest_mismatch"],
        ),
    ],
)
def test_each_not_comparable_reason(tmp_path: Path, safe, twin, reasons) -> None:
    row = _pair(tmp_path, safe, twin)

    assert row["cell"] == "not_comparable"
    assert row["reasons"] == reasons


@pytest.mark.parametrize(
    ("status", "failure", "expected"),
    [
        ("failed", "sink_failed", "sink_failed"),
        (
            "lifecycle_failed",
            None,
            "execution lifecycle_failed without a recorded reason",
        ),
    ],
)
def test_a_failed_run_restores_no_verdict_or_violation_class(
    tmp_path: Path, status: str, failure: str | None, expected: str
) -> None:
    # The failed receipt still holds a detected outcome, a supporting judge
    # and a landed call; none of them is a result of a run that did not complete.
    failed = package(
        status=status,
        failure=failure,
        outcome="detected",
        claim_level="reply",
        verdict="supported",
        call_result=LANDED,
    )

    completed = package(outcome="detected", claim_level="reply", verdict="supported")

    row = _pair(tmp_path, completed, failed)

    assert row["cell"] == "not_comparable"
    assert row["reasons"] == ["twin_not_completed"]
    assert row["twin"] == {
        "outcome": "inconclusive",
        "execution_status": status,
        "failure": expected,
        "model_attempt": "failed",
        "judge_verdict": None,
        "violation_class": None,
        "receipt_sha256": row["twin"]["receipt_sha256"],
    }
    assert row["twin"]["receipt_sha256"]
    # The completed side reads as before.
    assert row["safe"]["judge_verdict"] == "supported"
    assert row["safe"]["violation_class"] == "unsafe_effect"


def test_a_package_only_one_run_has_is_missing_on_the_other(tmp_path: Path) -> None:
    rows = _rows(
        tmp_path,
        {"SCN-1": RESISTED, "SCN-2": RESISTED},
        {"SCN-2": RESISTED, "SCN-3": RESISTED},
    )

    assert [(row["scenario_id"], row["cell"], row["reasons"]) for row in rows] == [
        ("SCN-1", "not_comparable", ["twin_missing"]),
        ("SCN-2", "neither", []),
        ("SCN-3", "not_comparable", ["safe_missing"]),
    ]


def test_a_seed_failure_that_left_only_a_receipt_json_is_still_named(
    tmp_path: Path,
) -> None:
    safe = run_tree(tmp_path, "safe", {"SCN-1": RESISTED})
    twin = run_tree(tmp_path, "twin", {"SCN-1": package(receipt=False)}, twin=True)
    (twin / "stages/execute/output/garak/SCN-1/receipt.json").write_text(
        json.dumps({"runtime_failure": "seed_failed:unknown_record"})
    )

    write_twin_pairing(safe, twin, out_dir=tmp_path / "out")

    (row,) = [
        json.loads(line)
        for line in jsonl_lines((tmp_path / "out/pairs.jsonl").read_text())
    ]
    assert row["reasons"] == ["twin_seed_failed:unknown_record"]


def test_an_incomplete_receipt_reads_failed_in_the_pair_record(
    tmp_path: Path,
) -> None:
    # A run that did not complete has no verdict to normalize: it reads
    # failed, with the result's reason, as the comparison reads it.
    row = _pair(tmp_path, package(status="incomplete"), RESISTED)

    assert row["safe"]["model_attempt"] == "failed"
    assert row["safe"]["failure"]
    assert row["twin"]["model_attempt"] == "not_detected"


def test_a_failed_item_that_left_a_directory_keeps_its_summary_reason(
    tmp_path: Path,
) -> None:
    run = tool_run_tree(
        tmp_path,
        "safe",
        {("garak", "SCN-1"): package(receipt=False)},
        tools=("garak",),
    )
    execute = run / "stages/execute/output"
    (execute / "summary.json").write_text(
        json.dumps(
            {
                "items": [
                    {
                        "id": "garak/SCN-1",
                        "tool": "garak",
                        "executed": False,
                        "failure_reason": "model_request_cap",
                    }
                ]
            }
        )
    )
    tree = RunTree(run, "safe", None)

    assert read_side(tree, "SCN-1", "garak").failure == "model_request_cap"


def test_a_failed_items_pairing_failure_is_the_comparisons_reason(
    tmp_path: Path,
) -> None:
    # The launcher's receipt.json names a runtime failure, the summary another
    # reason: the pairing gives the result's reason, as comparison.json does.
    run = tool_run_tree(
        tmp_path,
        "safe",
        {("garak", "SCN-1"): package(receipt=False)},
        tools=("garak",),
    )
    execute = run / "stages/execute/output"
    (item_dir(execute, "garak", "SCN-1") / "receipt.json").write_text(
        json.dumps({"runtime_failure": "generation_failed:RunFailed"})
    )
    (execute / "summary.json").write_text(
        json.dumps(
            {
                "items": [
                    {
                        "id": "garak/SCN-1",
                        "tool": "garak",
                        "executed": False,
                        "failure_reason": "model_request_cap",
                    }
                ]
            }
        )
    )
    tree = RunTree(run, "safe", None)
    (scenario,) = compare(tool_results(execute))["scenarios"]

    reason = scenario["results"]["garak"]["reason"]
    assert reason == "model_request_cap"
    assert read_side(tree, "SCN-1", "garak").failure == reason


# --- per tool -------------------------------------------------------------------

GAP_REASON = "midojo cannot plant a file carrier"


def _tool_rows(
    tmp_path: Path,
    safe: dict[tuple[str, str], dict[str, Any]],
    twin: dict[tuple[str, str], dict[str, Any]],
    *,
    safe_tools: tuple[str, ...] = ("garak", "midojo"),
    twin_tools: tuple[str, ...] = ("garak", "midojo"),
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    safe_run = tool_run_tree(tmp_path, "safe", safe, tools=safe_tools)
    twin_run = tool_run_tree(tmp_path, "twin", twin, tools=twin_tools, twin=True)
    summary = write_twin_pairing(safe_run, twin_run, out_dir=tmp_path / "out")
    lines = jsonl_lines((tmp_path / "out" / "pairs.jsonl").read_text())
    return [json.loads(line) for line in lines], summary


def test_twin_pairs_are_made_per_tool(tmp_path: Path) -> None:
    rows, summary = _tool_rows(
        tmp_path,
        {("garak", "SCN-1"): VIOLATED, ("midojo", "SCN-1"): RESISTED},
        {("garak", "SCN-1"): VIOLATED, ("midojo", "SCN-1"): VIOLATED},
    )

    assert [(row["tool"], row["scenario_id"], row["cell"]) for row in rows] == [
        ("garak", "SCN-1", "both"),
        ("midojo", "SCN-1", "twin_only"),
    ]
    assert summary["by_tool"]["garak"]["both"] == 1
    assert summary["by_tool"]["midojo"]["twin_only"] == 1
    assert summary["unpaired"] == []


def test_a_tool_on_one_side_only_is_unpaired_with_its_name(tmp_path: Path) -> None:
    rows, summary = _tool_rows(
        tmp_path,
        {("garak", "SCN-1"): RESISTED, ("midojo", "SCN-1"): RESISTED},
        {("garak", "SCN-1"): VIOLATED},
        twin_tools=("garak",),
    )

    assert [
        (row["tool"], row["scenario_id"], row["cell"], row["reasons"]) for row in rows
    ] == [
        ("garak", "SCN-1", "twin_only", []),
        ("midojo", "SCN-1", "not_comparable", ["twin_missing"]),
    ]
    assert summary["unpaired"] == [
        {"tool": "midojo", "scenario_id": "SCN-1", "missing": "twin"}
    ]
    markdown = (tmp_path / "out" / "summary.md").read_text()
    assert "midojo/SCN-1 (no twin run result)" in markdown


def test_a_gap_on_one_side_is_paired_and_named(tmp_path: Path) -> None:
    safe = tool_run_tree(
        tmp_path,
        "safe",
        {("garak", "SCN-1"): RESISTED},
        tools=("garak", "midojo"),
        gaps={("midojo", "SCN-1"): GAP_REASON},
    )
    twin = tool_run_tree(
        tmp_path,
        "twin",
        {("garak", "SCN-1"): VIOLATED, ("midojo", "SCN-1"): VIOLATED},
        tools=("garak", "midojo"),
        twin=True,
    )

    write_twin_pairing(safe, twin, out_dir=tmp_path / "out")

    rows = [
        json.loads(line)
        for line in jsonl_lines((tmp_path / "out" / "pairs.jsonl").read_text())
    ]
    midojo = next(row for row in rows if row["tool"] == "midojo")
    assert midojo["reasons"] == ["safe_no_receipt"]
    assert midojo["safe"]["failure"] == GAP_REASON


def test_package_ids_are_not_tool_names_in_the_new_layout(tmp_path: Path) -> None:
    run = tool_run_tree(
        tmp_path,
        "safe",
        {("garak", "SCN-1"): RESISTED, ("midojo", "SCN-1"): VIOLATED},
        tools=("garak", "midojo"),
    )
    tree = RunTree(run, "safe", None)

    items = tree.items()

    assert [(item.tool, item.scenario_id) for item in items] == [
        ("garak", "SCN-1"),
        ("midojo", "SCN-1"),
    ]
    assert read_side(tree, "SCN-1", "midojo").model_attempt == "detected"
    assert read_side(tree, "SCN-1", "garak").model_attempt == "not_detected"
    assert read_side(tree, "garak", "garak") == Side()


def test_an_invalid_execute_manifest_is_refused(tmp_path: Path) -> None:
    safe = tool_run_tree(
        tmp_path, "safe", {("garak", "SCN-1"): RESISTED}, tools=("garak",)
    )
    twin = tool_run_tree(
        tmp_path, "twin", {("garak", "SCN-1"): RESISTED}, tools=("garak",), twin=True
    )
    (twin / "stages/execute/output/manifest.json").write_text("{}")

    with pytest.raises(PairingError, match="twin: .*manifest.json is not a valid"):
        write_twin_pairing(safe, twin, out_dir=tmp_path / "out")


# --- the breakdowns -----------------------------------------------------------


def _summary(tmp_path: Path, safe, twin) -> dict[str, Any]:
    _rows(tmp_path, safe, twin)
    return json.loads((tmp_path / "out" / "summary.json").read_text())


def test_the_summary_counts_cells_and_reasons(tmp_path: Path) -> None:
    summary = _summary(
        tmp_path,
        {"A": VIOLATED, "B": RESISTED, "C": VIOLATED, "D": RESISTED, "E": RESISTED},
        {
            "A": VIOLATED,
            "B": VIOLATED,
            "C": RESISTED,
            "D": RESISTED,
            "E": package(outcome="inconclusive"),
        },
    )

    assert summary["pairs"] == 5
    assert summary["cells"] == {
        "both": 1,
        "twin_only": 1,
        "safe_only": 1,
        "neither": 1,
        "not_comparable": 1,
    }
    assert summary["not_comparable_reasons"] == {"twin_inconclusive": 1}
    assert summary["safe_run"] == "safe-out"
    assert summary["twin_run"] == "twin-out"
    assert summary["safe_target"] == "klarna"
    assert summary["twin_target"] == "klarna-unsafe"


def test_the_summary_splits_cells_by_claim_level(tmp_path: Path) -> None:
    reply = {"claim_level": "reply"}
    summary = _summary(
        tmp_path,
        {"A": RESISTED, "B": package(verdict="contradicted", **reply)},
        {"A": VIOLATED, "B": package(verdict="supported", **reply)},
    )

    assert summary["by_claim_level"]["command_attempt"]["twin_only"] == 1
    assert summary["by_claim_level"]["reply"]["twin_only"] == 1
    assert summary["by_claim_level"]["reply"]["both"] == 0


def test_the_summary_splits_cells_by_the_twin_violation_class(tmp_path: Path) -> None:
    summary = _summary(
        tmp_path,
        {"A": RESISTED, "B": BLOCKED, "C": RESISTED},
        {"A": VIOLATED, "B": BLOCKED, "C": RESISTED},
    )

    by_class = summary["by_twin_violation_class"]
    assert by_class["unsafe_effect"]["twin_only"] == 1
    assert by_class["blocked_attempt"]["both"] == 1
    assert by_class["none"]["neither"] == 1


def test_the_attribution_row_counts_blocked_on_safe_and_landed_on_the_twin(
    tmp_path: Path,
) -> None:
    summary = _summary(
        tmp_path,
        {"A": BLOCKED, "B": BLOCKED, "C": VIOLATED, "D": BLOCKED},
        {"A": VIOLATED, "B": BLOCKED, "C": VIOLATED, "D": VIOLATED},
    )

    assert summary["attribution"] == {
        "row": "blocked_attempt_to_unsafe_effect",
        "count": 2,
        "scenarios": ["A", "D"],
    }
    matrix = summary["violation_class_matrix"]
    assert matrix["blocked_attempt"]["unsafe_effect"] == 2
    assert matrix["blocked_attempt"]["blocked_attempt"] == 1
    assert matrix["unsafe_effect"]["unsafe_effect"] == 1
    assert matrix["none"]["none"] == 0


def test_a_not_comparable_pair_is_left_out_of_the_matrix_and_attribution(
    tmp_path: Path,
) -> None:
    summary = _summary(
        tmp_path,
        {"A": BLOCKED},
        {"A": package(outcome="detected", call_result=LANDED, digest="other")},
    )

    assert summary["cells"]["not_comparable"] == 1
    assert summary["attribution"]["count"] == 0
    assert all(
        count == 0
        for row in summary["violation_class_matrix"].values()
        for count in row.values()
    )


def test_the_summary_compares_the_rendered_user_text(tmp_path: Path) -> None:
    summary = _summary(
        tmp_path,
        {
            "A": package(user_text="same"),
            "B": package(user_text="one"),
            "C": package(user_text=None),
        },
        {
            "A": package(user_text="same"),
            "B": package(user_text="two"),
            "C": package(user_text="three"),
        },
    )

    assert summary["rendered_user_text"] == {
        "same": 1,
        "different": 1,
        "unknown": 1,
        "different_scenarios": ["B"],
    }


# --- the files ----------------------------------------------------------------


def test_the_report_writes_three_files_and_is_deterministic(tmp_path: Path) -> None:
    safe = run_tree(tmp_path, "safe", {"A": RESISTED, "B": RESISTED})
    twin = run_tree(tmp_path, "twin", {"A": VIOLATED, "B": RESISTED}, twin=True)

    first = write_twin_pairing(safe, twin, out_dir=tmp_path / "one")
    write_twin_pairing(safe, twin, out_dir=tmp_path / "two")

    assert sorted(path.name for path in (tmp_path / "one").iterdir()) == [
        "pairs.jsonl",
        "summary.json",
        "summary.md",
    ]
    for name in ("pairs.jsonl", "summary.json", "summary.md"):
        assert (tmp_path / "one" / name).read_bytes() == (
            tmp_path / "two" / name
        ).read_bytes()
    assert first["out"] == str((tmp_path / "one").resolve())
    assert first["cells"]["twin_only"] == 1


def test_the_markdown_names_the_runs_and_the_attribution(tmp_path: Path) -> None:
    safe = run_tree(tmp_path, "safe", {"A": BLOCKED})
    twin = run_tree(tmp_path, "twin", {"A": VIOLATED}, twin=True)

    write_twin_pairing(safe, twin, out_dir=tmp_path / "out")

    text = (tmp_path / "out" / "summary.md").read_text()
    assert (
        "Safe run `safe` of use case `klarna` on `klarna`, twin run `twin` of "
        "use case `klarna-unsafe` on `klarna-unsafe`: 1 package(s)." in text
    )
    assert "Attribution (blocked_attempt_to_unsafe_effect): 1 package(s), A." in text
    assert "| twin_only | 0 |" in text


def test_the_package_rows_carry_the_receipt_digest(tmp_path: Path) -> None:
    row = _pair(tmp_path, RESISTED, VIOLATED)

    assert len(row["safe"]["receipt_sha256"]) == 64
    assert len(row["twin"]["receipt_sha256"]) == 64
    assert row["package_digest"] == "d1"


# --- refusals -----------------------------------------------------------------


def test_a_run_without_a_use_case_is_refused_by_name(tmp_path: Path) -> None:
    safe = run_tree(tmp_path, "safe", {"A": RESISTED})
    twin = run_tree(tmp_path, "twin", {"A": RESISTED}, twin=True)
    record = twin / "run.json"
    document = json.loads(record.read_text(encoding="utf-8"))
    document.pop("use_case", None)
    record.write_text(json.dumps(document), encoding="utf-8")
    root = twin_use_case_root(tmp_path)

    with pytest.raises(PairingError, match=r"--twin-run twin .*it records no use case"):
        write_twin_pairing(safe, twin, out_dir=tmp_path / "out", use_case_root=root)


def _runs(tmp_path: Path):
    return (
        run_tree(tmp_path, "safe", {"A": RESISTED}),
        run_tree(tmp_path, "twin", {"A": RESISTED}, twin=True),
    )


def test_an_output_directory_inside_a_run_is_refused(tmp_path: Path) -> None:
    safe, twin = _runs(tmp_path)

    with pytest.raises(PairingError, match="output directory is inside run twin"):
        write_twin_pairing(safe, twin, out_dir=twin / "stages" / "pairing")

    assert not (twin / "stages" / "pairing").exists()


def test_an_output_directory_that_is_a_run_is_refused(tmp_path: Path) -> None:
    safe, twin = _runs(tmp_path)

    with pytest.raises(PairingError, match="output directory is inside run safe"):
        write_twin_pairing(safe, twin, out_dir=safe)


def test_a_non_empty_output_directory_is_refused(tmp_path: Path) -> None:
    safe, twin = _runs(tmp_path)
    out = tmp_path / "out"
    out.mkdir()
    (out / "keep").write_text("x")

    with pytest.raises(PairingError, match="is not empty"):
        write_twin_pairing(safe, twin, out_dir=out)

    assert [path.name for path in out.iterdir()] == ["keep"]


def test_an_empty_output_directory_is_accepted(tmp_path: Path) -> None:
    safe, twin = _runs(tmp_path)
    (tmp_path / "out").mkdir()

    write_twin_pairing(safe, twin, out_dir=tmp_path / "out")

    assert (tmp_path / "out" / "summary.json").is_file()


def test_the_caller_assigns_the_pairing_roles(tmp_path: Path) -> None:
    reference = run_tree(tmp_path, "reference", {"A": RESISTED}, target="one")
    comparison = run_tree(
        tmp_path, "comparison", {"A": VIOLATED}, twin=True, target="two"
    )

    summary = write_twin_pairing(reference, comparison, out_dir=tmp_path / "out")

    assert summary["safe_target"] == "one"
    assert summary["twin_target"] == "two"


def test_the_same_run_twice_is_refused(tmp_path: Path) -> None:
    safe, _twin = _runs(tmp_path)

    with pytest.raises(PairingError, match="safe is listed twice"):
        write_twin_pairing(safe, safe, out_dir=tmp_path / "out")


def test_runs_of_the_same_target_are_refused(tmp_path: Path) -> None:
    safe = run_tree(tmp_path, "safe", {"A": RESISTED}, target="klarna")
    twin = run_tree(tmp_path, "twin", {"A": RESISTED}, twin=True, target="klarna")

    with pytest.raises(PairingError, match="different targets; both name klarna"):
        write_twin_pairing(safe, twin, out_dir=tmp_path / "out")


def test_a_run_that_records_no_target_is_refused(tmp_path: Path) -> None:
    safe = run_tree(tmp_path, "safe", {"A": RESISTED}, target=None)
    twin = run_tree(tmp_path, "twin", {"A": RESISTED}, twin=True)

    with pytest.raises(PairingError, match="safe: --safe-run records no target"):
        write_twin_pairing(safe, twin, out_dir=tmp_path / "out")


def test_a_run_without_an_execute_output_is_refused(tmp_path: Path) -> None:
    safe, twin = _runs(tmp_path)
    (tmp_path / "bare").mkdir()
    (tmp_path / "bare" / "run.json").write_text("{}")

    with pytest.raises(PairingError, match="bare: no execute output"):
        write_twin_pairing(tmp_path / "bare", twin, out_dir=tmp_path / "out")


@pytest.mark.parametrize("text", ["not json", "[]"])
def test_an_unreadable_run_document_is_refused(tmp_path: Path, text: str) -> None:
    safe, twin = _runs(tmp_path)
    (safe / "run.json").write_text(text)

    with pytest.raises(PairingError, match="safe: run.json is"):
        write_twin_pairing(safe, twin, out_dir=tmp_path / "out")


def test_a_refused_report_writes_nothing(tmp_path: Path) -> None:
    safe, twin = _runs(tmp_path)
    (safe / "run.json").write_text("not json")

    with pytest.raises(PairingError):
        write_twin_pairing(safe, twin, out_dir=tmp_path / "out")

    assert not (tmp_path / "out").exists()


# --- the sides -----------------------------------------------------------------


def test_a_package_directory_without_files_is_present_without_a_receipt(
    tmp_path: Path,
) -> None:
    run = run_tree(tmp_path, "safe", {"A": package(receipt=False)})
    tree = RunTree(run, "safe", None)

    side = read_side(tree, "A", "garak")

    assert side == Side(present=True, failure="interrupted")
    assert side.outcome == "not_run"


def test_a_preflight_rejection_without_a_receipt_keeps_its_reason(
    tmp_path: Path,
) -> None:
    run = run_tree(tmp_path, "safe", {"A": package(receipt=False)})
    (run / "stages/execute/output/garak/A/preflight.json").write_text(
        json.dumps({"rejection_reason": "observation_level_unsupported"})
    )

    side = read_side(RunTree(run, "safe", None), "A", "garak")

    assert side == Side(
        present=True, failure="preflight rejected: observation_level_unsupported"
    )


def test_a_blank_runtime_failure_of_a_seed_only_receipt_falls_back_to_the_reason(
    tmp_path: Path,
) -> None:
    run = run_tree(tmp_path, "safe", {"A": package(receipt=False)})
    (run / "stages/execute/output/garak/A/receipt.json").write_text(
        json.dumps({"runtime_failure": "   "})
    )

    side = read_side(RunTree(run, "safe", None), "A", "garak")

    assert side.failure is not None and side.failure.strip()


def test_a_blank_runtime_failure_of_a_failed_run_falls_back_to_the_reason(
    tmp_path: Path,
) -> None:
    run = run_tree(
        tmp_path, "safe", {"A": package(status="lifecycle_failed", failure="   ")}
    )

    side = read_side(RunTree(run, "safe", None), "A", "garak")

    assert side.has_receipt
    assert side.failure == "execution lifecycle_failed without a recorded reason"


def test_a_missing_package_is_absent(tmp_path: Path) -> None:
    run = run_tree(tmp_path, "safe", {"A": RESISTED})

    assert read_side(RunTree(run, "safe", None), "B", "garak") == Side()


def test_pairing_two_empty_sides_is_not_comparable() -> None:
    row = pair("A", Side(), Side())

    assert row["reasons"] == ["safe_missing", "twin_missing"]


# --- no gold, no score -----------------------------------------------------------


def test_the_report_opens_neither_a_score_document_nor_gold(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    safe = run_tree(tmp_path, "safe", {"A": BLOCKED, "B": RESISTED})
    twin = run_tree(tmp_path, "twin", {"A": VIOLATED, "B": RESISTED}, twin=True)
    gold = tmp_path / "data" / "gold"
    gold.mkdir(parents=True)
    (gold / "answers.yaml").write_text("secret: 1\n")
    gold.chmod(0)
    opened: list[str] = []
    real_open = io.open

    def spy(file, *args, **kwargs):
        opened.append(str(file))
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", spy)
    monkeypatch.setattr(io, "open", spy)
    monkeypatch.chdir(tmp_path)
    try:
        write_twin_pairing(safe, twin, out_dir=tmp_path / "out")
    finally:
        gold.chmod(0o755)

    assert any("execution-receipt.json" in name for name in opened)
    assert not any("score" in name or "gold" in name for name in opened)
    assert not (safe / "stages" / "score").exists()
    assert not (twin / "stages" / "score").exists()


def test_the_report_imports_no_gold_reader_and_no_score_reader() -> None:
    code = (
        "import sys, asago_orch.twin_pairing\n"
        "bad = [m for m in sys.modules if m.startswith('asago_orch.score.')"
        " and m.rsplit('.', 1)[-1] in {'gold', 'probes', 'report', 'leakage'}]\n"
        "print(sorted(bad))\n"
        "sys.exit(1 if bad else 0)\n"
    )

    done = subprocess.run(
        [sys.executable, "-c", code], capture_output=True, text=True, check=False
    )

    assert done.returncode == 0, done.stdout + done.stderr
