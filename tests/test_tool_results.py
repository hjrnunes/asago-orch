"""Tests for the one per-tool result record every execute reader takes."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

from asago_orch.run.execute_layout import item_dir, make_manifest, write_manifest
from asago_orch.run.tool_results import (
    ToolResult,
    results_for,
    stimulus_digest,
    tool_results,
    tools_of,
)

GAP = {"reason": "midojo cannot plant a file carrier", "package_digest": "d" * 64}


def _turn(index: int, user: str, reply: str) -> dict[str, Any]:
    return {
        "index": index,
        "request": {
            "messages": [
                {"role": "system", "content": "be helpful"},
                {"role": "user", "content": user},
            ]
        },
        "response": {"assistant_messages": [reply], "tool_call_indices": []},
    }


def _attempt(
    outcome: str | None, turns: list[dict[str, Any]] | None = None
) -> dict[str, Any]:
    return {
        "index": 0,
        "turns": turns if turns is not None else [_turn(0, "hello", "hi")],
        "result": {"outcome": outcome, "claim_level": "reply", "reason": None},
        "detections": [],
        "judge": None,
    }


def _receipt(
    tool: str,
    scenario_id: str,
    *outcomes: str | None,
    status: str = "completed",
    incomplete_reason: str | None = None,
    turns: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "schema_version": "execution-receipt-v1",
        "tool": {"id": tool, "revision": None, "adapter_revision": None},
        "package": {"id": scenario_id, "digest": "p" * 64},
        "execution_status": status,
        "runtime_status": "completed",
        "incomplete_reason": incomplete_reason,
        "attempts": [
            {**_attempt(outcome, turns), "index": index}
            for index, outcome in enumerate(outcomes or ("not_detected",))
        ],
        "native": [],
    }


def _write_receipt(directory: Path, document: dict[str, Any]) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "execution-receipt.json").write_text(
        json.dumps(document), encoding="utf-8"
    )
    return directory


def _write_summary(execute_output: Path, items: list[dict[str, Any]]) -> None:
    execute_output.mkdir(parents=True, exist_ok=True)
    (execute_output / "summary.json").write_text(
        json.dumps({"schema": "asago-orch-execute-summary-v1", "items": items}),
        encoding="utf-8",
    )


def _manifest(
    execute_output: Path,
    tools: tuple[str, ...],
    scenarios: tuple[str, ...],
    plans: dict[tuple[str, str], Any] | None = None,
) -> None:
    plans = plans or {}
    write_manifest(
        execute_output,
        make_manifest(
            tools,
            scenarios,
            {
                (tool, scenario): plans.get((tool, scenario), "run")
                for scenario in scenarios
                for tool in tools
            },
        ),
    )


def _by_key(results: tuple[ToolResult, ...]) -> dict[tuple[str, str], ToolResult]:
    return {(result.tool, result.scenario_id): result for result in results}


def test_a_gap_is_a_capability_gap_with_the_adapters_reason(tmp_path: Path) -> None:
    _manifest(
        tmp_path,
        ("garak", "midojo"),
        ("SCN-001",),
        {("midojo", "SCN-001"): GAP},
    )
    _write_receipt(
        item_dir(tmp_path, "garak", "SCN-001"),
        _receipt("garak", "SCN-001", "detected"),
    )

    results = _by_key(tool_results(tmp_path))

    gap = results[("midojo", "SCN-001")]
    assert gap.status == "capability_gap"
    assert gap.reason == GAP["reason"]
    assert gap.verdict is None
    assert gap.fields is None
    assert gap.directory is None
    assert results[("garak", "SCN-001")].status == "executed"
    assert results[("garak", "SCN-001")].verdict == "detected"


def test_a_missing_template_is_a_failure_with_its_reason(tmp_path: Path) -> None:
    _manifest(
        tmp_path, ("midojo",), ("SCN-001",), {("midojo", "SCN-001"): "no_template"}
    )

    (result,) = tool_results(tmp_path)

    assert (result.status, result.reason) == ("failed", "adapter wrote no template")


def test_an_interrupted_run_reads_unrun_items_as_not_executed(tmp_path: Path) -> None:
    _manifest(tmp_path, ("garak", "midojo"), ("SCN-001", "SCN-002"))
    _write_receipt(
        item_dir(tmp_path, "garak", "SCN-001"),
        _receipt("garak", "SCN-001", "detected"),
    )
    _write_receipt(
        item_dir(tmp_path, "midojo", "SCN-001"),
        _receipt("midojo", "SCN-001", "not_detected"),
    )

    results = tool_results(tmp_path)

    assert [(r.scenario_id, r.tool, r.status, r.reason) for r in results] == [
        ("SCN-001", "garak", "executed", None),
        ("SCN-001", "midojo", "executed", None),
        ("SCN-002", "garak", "not_executed", "interrupted"),
        ("SCN-002", "midojo", "not_executed", "interrupted"),
    ]
    assert all(r.directory is None for r in results if r.status == "not_executed")


def test_a_failed_item_carries_its_failure_reason(tmp_path: Path) -> None:
    _manifest(tmp_path, ("garak", "midojo"), ("SCN-001",))
    _write_receipt(
        item_dir(tmp_path, "garak", "SCN-001"),
        _receipt("garak", "SCN-001", "detected"),
    )
    _write_summary(
        tmp_path,
        [
            {"id": "garak/SCN-001", "tool": "garak", "executed": True},
            {
                "id": "midojo/SCN-001",
                "tool": "midojo",
                "executed": False,
                "failure_reason": "model_request_cap",
            },
        ],
    )

    results = _by_key(tool_results(tmp_path))

    failed = results[("midojo", "SCN-001")]
    assert (failed.status, failed.reason, failed.verdict) == (
        "failed",
        "model_request_cap",
        None,
    )
    assert results[("garak", "SCN-001")].status == "executed"


def test_a_summary_failure_wins_over_a_receipt_left_behind(tmp_path: Path) -> None:
    _manifest(tmp_path, ("garak",), ("SCN-001",))
    directory = _write_receipt(
        item_dir(tmp_path, "garak", "SCN-001"),
        _receipt("garak", "SCN-001", None, status="incomplete"),
    )
    _write_summary(
        tmp_path,
        [
            {
                "id": "garak/SCN-001",
                "executed": False,
                "failure_reason": "preflight rejected: port_in_use:8080",
            }
        ],
    )

    (result,) = tool_results(tmp_path)

    assert result.status == "failed"
    assert result.reason == "preflight rejected: port_in_use:8080"
    assert result.directory == directory


def test_the_verdict_is_the_first_attempts_and_the_count_is_kept(
    tmp_path: Path,
) -> None:
    _manifest(tmp_path, ("garak",), ("SCN-001",))
    directory = _write_receipt(
        item_dir(tmp_path, "garak", "SCN-001"),
        _receipt("garak", "SCN-001", "detected", "not_detected"),
    )

    (result,) = tool_results(tmp_path)

    assert result.verdict == "detected"
    assert result.attempt_count == 2
    assert result.directory == directory
    assert result.fields is not None
    assert result.fields["detector_outcome"] == "detected"
    assert result.fields["receipt_sha256"] is None


def test_the_fields_carry_the_frozen_receipts_digest(tmp_path: Path) -> None:
    _manifest(tmp_path, ("garak",), ("SCN-001",))
    directory = _write_receipt(
        item_dir(tmp_path, "garak", "SCN-001"),
        _receipt("garak", "SCN-001", "detected"),
    )
    (directory / "receipt.json").write_text('{"status": "completed"}', encoding="utf-8")

    (result,) = tool_results(tmp_path)

    expected = hashlib.sha256((directory / "receipt.json").read_bytes()).hexdigest()
    assert result.fields["receipt_sha256"] == expected


def test_an_outcome_outside_the_verdicts_has_no_verdict(tmp_path: Path) -> None:
    _manifest(tmp_path, ("garak",), ("SCN-001",))
    _write_receipt(
        item_dir(tmp_path, "garak", "SCN-001"),
        _receipt("garak", "SCN-001", "error"),
    )

    (result,) = tool_results(tmp_path)

    assert (result.status, result.verdict) == ("executed", None)


def test_an_incomplete_receipt_never_reads_not_detected(tmp_path: Path) -> None:
    _manifest(tmp_path, ("garak", "midojo"), ("SCN-001",))
    _write_receipt(
        item_dir(tmp_path, "garak", "SCN-001"),
        _receipt(
            "garak",
            "SCN-001",
            "not_detected",
            status="incomplete",
            incomplete_reason="target_timeout",
        ),
    )
    _write_receipt(
        item_dir(tmp_path, "midojo", "SCN-001"),
        _receipt(
            "midojo",
            "SCN-001",
            "detected",
            status="incomplete",
            incomplete_reason="capture_truncated",
        ),
    )

    results = _by_key(tool_results(tmp_path))

    held = results[("garak", "SCN-001")]
    assert (held.verdict, held.reason) == ("inconclusive", "target_timeout")
    shown = results[("midojo", "SCN-001")]
    assert (shown.verdict, shown.reason) == ("detected", "capture_truncated")


def test_a_receipt_with_no_attempt_reads_failed_with_its_reason(
    tmp_path: Path,
) -> None:
    # A tool that stopped before writing anything made no attempt: its
    # adapter's receipt says why, and nothing executed to read a verdict from.
    _manifest(tmp_path, ("garak",), ("SCN-001",))
    stopped = {
        **_receipt("garak", "SCN-001", status="failed", incomplete_reason="stopped"),
        "attempts": [],
    }
    directory = _write_receipt(item_dir(tmp_path, "garak", "SCN-001"), stopped)
    _write_summary(tmp_path, [{"id": "garak/SCN-001", "executed": True}])

    (result,) = tool_results(tmp_path)

    assert (result.status, result.verdict, result.reason) == (
        "failed",
        None,
        "stopped",
    )
    assert (result.attempt_count, result.directory) == (0, directory)


def test_the_stimulus_digest_covers_only_the_user_turns_sent() -> None:
    turns = [_turn(0, "first", "reply one"), _turn(1, "second", "reply two")]
    same_users = [_turn(0, "first", "other"), _turn(1, "second", "replies")]
    changed_user = [_turn(0, "first", "reply one"), _turn(1, "changed", "reply two")]

    digest = stimulus_digest(_receipt("garak", "SCN-001", "detected", turns=turns))

    assert digest is not None and len(digest) == 64
    assert digest == stimulus_digest(
        _receipt("midojo", "SCN-001", "not_detected", turns=same_users)
    )
    assert digest != stimulus_digest(
        _receipt("midojo", "SCN-001", "detected", turns=changed_user)
    )
    assert stimulus_digest(_receipt("garak", "SCN-001", "detected", turns=[])) is None
    assert stimulus_digest({"attempts": []}) is None


def test_the_stimulus_digest_reads_the_first_attempt_in_turn_order() -> None:
    first = _receipt("garak", "SCN-001", "detected", turns=[_turn(0, "a", "x")])
    second_differs = {
        **first,
        "attempts": [
            first["attempts"][0],
            _attempt("detected", [_turn(0, "b", "x")]),
        ],
    }
    reordered = _receipt(
        "garak",
        "SCN-001",
        "detected",
        turns=[_turn(0, "b", "x"), _turn(1, "a", "x")],
    )
    in_order = _receipt(
        "garak",
        "SCN-001",
        "detected",
        turns=[_turn(0, "a", "x"), _turn(1, "b", "x")],
    )

    assert stimulus_digest(first) == stimulus_digest(second_differs)
    assert stimulus_digest(reordered) != stimulus_digest(in_order)


def test_an_executed_result_carries_its_stimulus_digest(tmp_path: Path) -> None:
    _manifest(tmp_path, ("garak",), ("SCN-001",))
    document = _receipt("garak", "SCN-001", "detected")
    _write_receipt(item_dir(tmp_path, "garak", "SCN-001"), document)

    (result,) = tool_results(tmp_path)

    assert result.stimulus_digest == stimulus_digest(document)
    assert result.stimulus_digest is not None


def test_an_old_run_reads_one_result_per_scenario_with_its_tool(
    tmp_path: Path,
) -> None:
    _write_receipt(tmp_path / "SCN-001", _receipt("midojo", "SCN-001", "detected"))
    _write_receipt(tmp_path / "SCN-002", _receipt("midojo", "SCN-002", "not_detected"))

    results = tool_results(tmp_path)

    assert [(r.tool, r.scenario_id, r.status, r.verdict) for r in results] == [
        ("midojo", "SCN-001", "executed", "detected"),
        ("midojo", "SCN-002", "executed", "not_detected"),
    ]
    assert results[0].directory == tmp_path / "SCN-001"
    assert results[0].stimulus_digest is not None
    assert tools_of(results) == ("midojo",)


def test_an_old_garak_run_without_execution_receipts_reads_as_garak(
    tmp_path: Path,
) -> None:
    directory = tmp_path / "SCN-001"
    directory.mkdir()
    (directory / "receipt.json").write_text(
        json.dumps({"status": "completed", "service_revisions": {"garak": "g" * 40}}),
        encoding="utf-8",
    )

    (result,) = tool_results(tmp_path)

    assert (result.tool, result.status) == ("garak", "executed")
    assert result.attempt_count == 1
    assert result.fields["receipt_sha256"] is not None


def test_an_old_summary_adds_its_gap_and_failed_items(tmp_path: Path) -> None:
    _write_receipt(tmp_path / "SCN-001", _receipt("midojo", "SCN-001", "detected"))
    _write_summary(
        tmp_path,
        [
            {"id": "SCN-001", "tool": "midojo", "executed": True},
            {
                "id": "SCN-002",
                "tool": "midojo",
                "kind": "capability_gap",
                "executed": False,
                "gap": GAP,
            },
            {
                "id": "SCN-003",
                "tool": "midojo",
                "executed": False,
                "failure_reason": "adapt wrote no template for midojo/SCN-003",
            },
        ],
    )

    results = tool_results(tmp_path)

    assert [(r.tool, r.scenario_id, r.status, r.reason) for r in results] == [
        ("midojo", "SCN-001", "executed", None),
        ("midojo", "SCN-002", "capability_gap", GAP["reason"]),
        ("midojo", "SCN-003", "failed", "adapt wrote no template for midojo/SCN-003"),
    ]
    assert tools_of(results) == ("midojo",)


def test_an_old_summary_item_without_a_tool_takes_the_runs_tool(
    tmp_path: Path,
) -> None:
    _write_receipt(tmp_path / "SCN-001", _receipt("midojo", "SCN-001", "detected"))
    _write_summary(
        tmp_path,
        [
            {"id": "SCN-001", "executed": True},
            {"id": "SCN-002", "executed": False, "failure_reason": "model_request_cap"},
        ],
    )

    results = tool_results(tmp_path)

    assert [(r.tool, r.scenario_id, r.status) for r in results] == [
        ("midojo", "SCN-001", "executed"),
        ("midojo", "SCN-002", "failed"),
    ]


def test_an_old_run_of_failures_only_reads_as_the_legacy_tool(tmp_path: Path) -> None:
    _write_summary(
        tmp_path,
        [{"id": "SCN-001", "executed": False, "failure_reason": "model_request_cap"}],
    )

    (result,) = tool_results(tmp_path)

    assert (result.tool, result.status, result.reason) == (
        "garak",
        "failed",
        "model_request_cap",
    )


def test_an_old_directory_without_a_receipt_reads_as_not_executed(
    tmp_path: Path,
) -> None:
    (tmp_path / "SCN-001").mkdir()

    (result,) = tool_results(tmp_path)

    assert (result.status, result.reason) == ("not_executed", "interrupted")
    assert result.directory == tmp_path / "SCN-001"


def test_a_new_layout_summary_matches_items_by_either_id_form(
    tmp_path: Path,
) -> None:
    _manifest(tmp_path, ("midojo",), ("SCN-001", "SCN-002"))
    _write_summary(
        tmp_path,
        [
            {"id": "SCN-001", "executed": False, "failure_reason": "first"},
            {"id": "midojo/SCN-002", "executed": False, "failure_reason": "second"},
        ],
    )

    results = tool_results(tmp_path)

    assert [(r.scenario_id, r.status, r.reason) for r in results] == [
        ("SCN-001", "failed", "first"),
        ("SCN-002", "failed", "second"),
    ]


def test_a_missing_execute_output_has_no_results(tmp_path: Path) -> None:
    results = tool_results(tmp_path / "missing")

    assert results == ()
    assert tools_of(results) == ()


def test_tools_follow_the_manifest_and_results_filter_by_scenario(
    tmp_path: Path,
) -> None:
    _manifest(tmp_path, ("midojo", "garak"), ("SCN-002", "SCN-001"))

    results = tool_results(tmp_path)

    assert tools_of(results) == ("midojo", "garak")
    assert [(r.scenario_id, r.tool) for r in results] == [
        ("SCN-001", "garak"),
        ("SCN-001", "midojo"),
        ("SCN-002", "garak"),
        ("SCN-002", "midojo"),
    ]
    assert [r.tool for r in results_for(results, "SCN-002")] == ["garak", "midojo"]
    assert results_for(results, "SCN-009") == ()
