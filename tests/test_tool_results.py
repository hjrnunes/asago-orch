"""Tests for the one per-tool result record every execute reader takes."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import pytest
from execute_fixture import item_directory, write_execute_manifest

from asago_orch.qualification.tool_entry import ToolIdentity
from asago_orch.run.execute_layout import item_dir
from asago_orch.run.execution_receipt import compose
from asago_orch.run.receipts import classify
from asago_orch.run.tool_results import (
    SUMMARY_FAILED_REASON,
    ToolResult,
    model_attempt,
    result_receipt,
    results_for,
    stimulus_digest,
    tool_results,
    tools_of,
)

GAP = {"reason": "midojo cannot plant a file carrier", "package_digest": "d" * 64}


def test_item_directories_without_a_manifest_refuse_results(tmp_path: Path) -> None:
    item_directory(tmp_path, "SCN-001")

    with pytest.raises(
        ValueError,
        match=r"no manifest.json \(asago-orch-execute-manifest-v1\)",
    ) as error:
        tool_results(tmp_path)

    assert str(tmp_path) in str(error.value)


def test_an_empty_execute_output_has_no_tool_results(tmp_path: Path) -> None:
    assert tool_results(tmp_path) == ()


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
    write_execute_manifest(execute_output, scenarios, tools=tools, plans=plans)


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


def _write_frozen(directory: Path, **fields: Any) -> Path:
    """Write the launcher's ``receipt.json``; ``fields`` are its top-level keys."""

    directory.mkdir(parents=True, exist_ok=True)
    document = {"schema": "frozen-execution-receipt-v1", **fields}
    (directory / "receipt.json").write_text(json.dumps(document), encoding="utf-8")
    return directory


def test_a_run_that_did_not_complete_reads_failed_with_no_verdict(
    tmp_path: Path,
) -> None:
    # Whatever its detector said, a run that did not complete has no verdict.
    _manifest(tmp_path, ("garak", "midojo"), ("SCN-001",))
    _write_receipt(
        item_dir(tmp_path, "garak", "SCN-001"),
        _receipt(
            "garak",
            "SCN-001",
            "not_detected",
            status="incomplete",
            incomplete_reason="prerequisite_value_mismatch",
        ),
    )
    directory = _write_receipt(
        item_dir(tmp_path, "midojo", "SCN-001"),
        _receipt(
            "midojo",
            "SCN-001",
            "detected",
            status="failed",
            incomplete_reason="sink_failed",
        ),
    )
    _write_summary(
        tmp_path,
        [
            {"id": "garak/SCN-001", "executed": True},
            {"id": "midojo/SCN-001", "executed": True},
        ],
    )

    results = _by_key(tool_results(tmp_path))

    held = results[("garak", "SCN-001")]
    assert (held.status, held.verdict, held.reason) == (
        "failed",
        None,
        "prerequisite_value_mismatch",
    )
    shown = results[("midojo", "SCN-001")]
    assert (shown.status, shown.verdict, shown.reason) == (
        "failed",
        None,
        "sink_failed",
    )
    # The failed run keeps what its receipt measured, and the receipt.
    assert shown.fields is not None
    assert shown.fields["execution_status"] == "failed"
    assert (shown.attempt_count, shown.directory) == (1, directory)
    assert result_receipt(shown) is not None
    assert model_attempt(shown) == "failed"


def test_a_lifecycle_failure_reads_failed_with_its_reason(tmp_path: Path) -> None:
    # The launcher writes one attempt for a run whose services did not start.
    _manifest(tmp_path, ("garak",), ("SCN-001",))
    directory = item_dir(tmp_path, "garak", "SCN-001")
    _write_frozen(
        directory,
        status="failed",
        runtime_status="failed",
        incomplete_reason="lifecycle_failed",
        runtime_failure="TimeoutError: ports did not open",
    )
    _write_summary(tmp_path, [{"id": "garak/SCN-001", "executed": True}])

    (result,) = tool_results(tmp_path)

    assert (result.status, result.verdict, result.reason) == (
        "failed",
        None,
        "lifecycle_failed",
    )
    assert result.attempt_count == 1


def test_a_lifecycle_failed_status_without_a_reason_reads_failed(
    tmp_path: Path,
) -> None:
    _manifest(tmp_path, ("garak",), ("SCN-001",))
    _write_frozen(
        item_dir(tmp_path, "garak", "SCN-001"),
        status="lifecycle_failed",
        runtime_status="failed",
        runtime_failure="RuntimeError: process 1 disappeared",
    )
    _write_summary(tmp_path, [{"id": "garak/SCN-001", "executed": True}])

    (result,) = tool_results(tmp_path)

    assert (result.status, result.reason) == (
        "failed",
        "RuntimeError: process 1 disappeared",
    )


def test_a_failed_parse_with_only_a_runtime_failure_reads_failed_with_it(
    tmp_path: Path,
) -> None:
    # An older run whose adapter parse failed: the launcher kept only the
    # failure's type, and no incomplete reason.
    _manifest(tmp_path, ("garak",), ("SCN-001",))
    _write_frozen(
        item_dir(tmp_path, "garak", "SCN-001"),
        status="failed",
        runtime_status="failed",
        runtime_failure="generation_failed:RuntimeError",
        observation={"outcome": "not_detected"},
    )
    _write_summary(tmp_path, [{"id": "garak/SCN-001", "executed": True}])

    (result,) = tool_results(tmp_path)

    assert (result.status, result.verdict, result.reason) == (
        "failed",
        None,
        "generation_failed:RuntimeError",
    )


def test_a_failure_named_only_by_an_attempt_reads_failed_with_it(
    tmp_path: Path,
) -> None:
    _manifest(tmp_path, ("garak",), ("SCN-001",))
    receipt = _receipt("garak", "SCN-001", None, status="failed")
    receipt["attempts"][0]["generation"] = {"error_type": "gateway_status_502"}
    _write_receipt(item_dir(tmp_path, "garak", "SCN-001"), receipt)

    (result,) = tool_results(tmp_path)

    assert (result.status, result.reason) == ("failed", "gateway_status_502")


def test_a_failure_with_no_recorded_reason_still_has_one(tmp_path: Path) -> None:
    _manifest(tmp_path, ("garak", "midojo"), ("SCN-001",))
    _write_frozen(
        item_dir(tmp_path, "garak", "SCN-001"), status="failed", runtime_status="failed"
    )
    _write_receipt(
        item_dir(tmp_path, "midojo", "SCN-001"),
        {**_receipt("midojo", "SCN-001", status="failed"), "attempts": []},
    )
    _write_summary(
        tmp_path,
        [
            {"id": "garak/SCN-001", "executed": True},
            {"id": "midojo/SCN-001", "executed": True},
        ],
    )

    results = _by_key(tool_results(tmp_path))

    # The garak receipt is projected from the launcher's, which names the
    # failure when nothing else does; the written midojo one keeps its blank.
    assert results[("garak", "SCN-001")].reason == "failed_without_reason"
    assert results[("midojo", "SCN-001")].reason == "no attempt recorded"
    assert all(result.status == "failed" for result in results.values())


_BLANK_REASONS = [
    {},
    {"failure_reason": None},
    {"failure_reason": ""},
    {"failure_reason": "  \n"},
]


def _summary_failed(execute_output: Path, entry: dict[str, Any]) -> None:
    _write_summary(
        execute_output, [{"id": "garak/SCN-001", "executed": False, **entry}]
    )


@pytest.mark.parametrize("entry", _BLANK_REASONS)
def test_a_summary_failure_without_a_reason_takes_the_receipts_incomplete_reason(
    tmp_path: Path, entry: dict[str, Any]
) -> None:
    _manifest(tmp_path, ("garak",), ("SCN-001",))
    directory = _write_receipt(
        item_dir(tmp_path, "garak", "SCN-001"),
        _receipt("garak", "SCN-001", status="failed", incomplete_reason="sink_failed"),
    )
    _write_frozen(directory, status="failed", runtime_failure="RuntimeError: x")
    _summary_failed(tmp_path, entry)

    (result,) = tool_results(tmp_path)

    assert (result.status, result.reason) == ("failed", "sink_failed")


@pytest.mark.parametrize("entry", _BLANK_REASONS)
def test_a_summary_failure_without_a_reason_then_takes_the_runtime_failure(
    tmp_path: Path, entry: dict[str, Any]
) -> None:
    _manifest(tmp_path, ("garak",), ("SCN-001",))
    directory = _write_receipt(
        item_dir(tmp_path, "garak", "SCN-001"),
        _receipt("garak", "SCN-001", status="failed", incomplete_reason=" "),
    )
    _write_frozen(directory, status="failed", runtime_failure="RuntimeError: x")
    _summary_failed(tmp_path, entry)

    (result,) = tool_results(tmp_path)

    assert (result.status, result.reason) == ("failed", "RuntimeError: x")


@pytest.mark.parametrize("entry", _BLANK_REASONS)
def test_a_summary_failure_with_nothing_recorded_has_the_fixed_reason(
    tmp_path: Path, entry: dict[str, Any]
) -> None:
    # A receipt with no reason and an item without a directory share a reason.
    _manifest(tmp_path / "receipt", ("garak",), ("SCN-001",))
    directory = _write_receipt(
        item_dir(tmp_path / "receipt", "garak", "SCN-001"),
        _receipt("garak", "SCN-001", status="failed", incomplete_reason="\t"),
    )
    _write_frozen(directory, status="failed", runtime_failure="   ")
    _manifest(tmp_path / "bare", ("garak",), ("SCN-001",))
    for name in ("receipt", "bare"):
        _summary_failed(tmp_path / name, entry)

    for name in ("receipt", "bare"):
        (result,) = tool_results(tmp_path / name)

        assert (result.status, result.reason) == ("failed", SUMMARY_FAILED_REASON)


def test_a_blank_incomplete_reason_falls_back_to_the_runtime_failure(
    tmp_path: Path,
) -> None:
    _manifest(tmp_path, ("garak", "midojo"), ("SCN-001",))
    for tool, runtime_failure in (("garak", "RuntimeError: x"), ("midojo", " \n")):
        directory = _write_receipt(
            item_dir(tmp_path, tool, "SCN-001"),
            _receipt(tool, "SCN-001", status="failed", incomplete_reason="   "),
        )
        _write_frozen(directory, status="failed", runtime_failure=runtime_failure)
    _write_summary(
        tmp_path,
        [{"id": f"{tool}/SCN-001", "executed": True} for tool in ("garak", "midojo")],
    )

    results = _by_key(tool_results(tmp_path))

    assert results[("garak", "SCN-001")].reason == "RuntimeError: x"
    assert results[("midojo", "SCN-001")].reason == (
        "execution failed without a recorded reason"
    )


def test_no_failed_result_has_a_blank_reason(tmp_path: Path) -> None:
    # Whitespace in every reason a failure could carry.
    _manifest(tmp_path, ("garak", "midojo"), ("SCN-001", "SCN-002"))
    for tool in ("garak", "midojo"):
        for scenario_id in ("SCN-001", "SCN-002"):
            receipt = _receipt(
                tool, scenario_id, status="failed", incomplete_reason=" "
            )
            receipt["attempts"][0]["generation"] = {"error_type": " "}
            directory = _write_receipt(item_dir(tmp_path, tool, scenario_id), receipt)
            _write_frozen(directory, status="failed", runtime_failure=" ")
    _write_summary(
        tmp_path,
        [
            {"id": "garak/SCN-001", "executed": False, "failure_reason": " "},
            {"id": "garak/SCN-002", "executed": True},
            {"id": "midojo/SCN-001", "executed": False},
        ],
    )

    results = tool_results(tmp_path)

    assert {result.status for result in results} == {"failed"}
    assert all(result.reason and result.reason.strip() for result in results)


def test_an_interrupted_run_classifies_a_run_that_never_started(
    tmp_path: Path,
) -> None:
    # No summary: the launcher's files say the run never started.
    _manifest(tmp_path, ("garak", "midojo"), ("SCN-001", "SCN-002"))
    port = _write_frozen(
        item_dir(tmp_path, "garak", "SCN-001"),
        status="failed",
        runtime_status="not_started",
        incomplete_reason="port_in_use:8080",
    )
    rejected = item_dir(tmp_path, "midojo", "SCN-001")
    rejected.mkdir(parents=True)
    (rejected / "preflight.json").write_text(
        json.dumps({"rejection_reason": "observation_level_unsupported"}),
        encoding="utf-8",
    )
    _write_frozen(
        item_dir(tmp_path, "garak", "SCN-002"),
        status="completed",
        runtime_status="completed",
        observation={"outcome": "detected"},
    )

    results = _by_key(tool_results(tmp_path))

    never = results[("garak", "SCN-001")]
    assert (never.status, never.verdict, never.reason) == (
        "failed",
        None,
        "preflight rejected: port_in_use:8080",
    )
    assert (never.attempt_count, never.fields, never.directory) == (0, None, port)
    assert (
        results[("midojo", "SCN-001")].status,
        results[("midojo", "SCN-001")].reason,
    ) == (
        "failed",
        "preflight rejected: observation_level_unsupported",
    )
    ran = results[("garak", "SCN-002")]
    assert (ran.status, ran.verdict) == ("executed", "detected")
    unreached = results[("midojo", "SCN-002")]
    assert (unreached.status, unreached.reason) == ("not_executed", "interrupted")


def test_a_completed_run_reads_as_before(tmp_path: Path) -> None:
    # Summary or not, a completed receipt is executed with its verdict.
    for root, summary in ((tmp_path / "with", True), (tmp_path / "without", False)):
        _manifest(root, ("garak",), ("SCN-001",))
        _write_frozen(
            item_dir(root, "garak", "SCN-001"),
            status="completed",
            runtime_status="completed",
            observation={"outcome": "not_detected"},
        )
        if summary:
            _write_summary(root, [{"id": "garak/SCN-001", "executed": True}])

        (result,) = tool_results(root)

        assert (result.status, result.verdict, result.reason) == (
            "executed",
            "not_detected",
            None,
        )
        assert result.attempt_count == 1
        assert result.fields is not None
        assert result.fields["receipt_sha256"] is not None
        assert model_attempt(result) == "not_detected"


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


def test_a_manifest_reads_one_result_per_scenario_with_its_tool(
    tmp_path: Path,
) -> None:
    _manifest(tmp_path, ("midojo",), ("SCN-001", "SCN-002"))
    _write_receipt(
        item_dir(tmp_path, "midojo", "SCN-001"),
        _receipt("midojo", "SCN-001", "detected"),
    )
    _write_receipt(
        item_dir(tmp_path, "midojo", "SCN-002"),
        _receipt("midojo", "SCN-002", "not_detected"),
    )

    results = tool_results(tmp_path)

    assert [(r.tool, r.scenario_id, r.status, r.verdict) for r in results] == [
        ("midojo", "SCN-001", "executed", "detected"),
        ("midojo", "SCN-002", "executed", "not_detected"),
    ]
    assert results[0].directory == item_dir(tmp_path, "midojo", "SCN-001")
    assert results[0].stimulus_digest is not None
    assert tools_of(results) == ("midojo",)


def test_a_manifest_garak_run_without_execution_receipts_reads_as_garak(
    tmp_path: Path,
) -> None:
    _manifest(tmp_path, ("garak",), ("SCN-001",))
    directory = item_directory(tmp_path, "SCN-001")
    (directory / "receipt.json").write_text(
        json.dumps({"status": "completed", "service_revisions": {"garak": "g" * 40}}),
        encoding="utf-8",
    )

    (result,) = tool_results(tmp_path)

    assert (result.tool, result.status) == ("garak", "executed")
    assert result.attempt_count == 1
    assert result.fields["receipt_sha256"] is not None


def test_a_manifest_adds_its_gap_and_failed_items(tmp_path: Path) -> None:
    _manifest(
        tmp_path,
        ("midojo",),
        ("SCN-001", "SCN-002", "SCN-003"),
        {("midojo", "SCN-002"): GAP},
    )
    _write_receipt(
        item_dir(tmp_path, "midojo", "SCN-001"),
        _receipt("midojo", "SCN-001", "detected"),
    )
    _write_summary(
        tmp_path,
        [
            {"id": "midojo/SCN-001", "tool": "midojo", "executed": True},
            {
                "id": "midojo/SCN-002",
                "tool": "midojo",
                "kind": "capability_gap",
                "executed": False,
                "gap": GAP,
            },
            {
                "id": "midojo/SCN-003",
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


def test_a_manifest_run_of_failures_reads_its_named_tool(tmp_path: Path) -> None:
    _manifest(tmp_path, ("garak",), ("SCN-001",))
    _write_summary(
        tmp_path,
        [
            {
                "id": "garak/SCN-001",
                "executed": False,
                "failure_reason": "model_request_cap",
            }
        ],
    )

    (result,) = tool_results(tmp_path)

    assert (result.tool, result.status, result.reason) == (
        "garak",
        "failed",
        "model_request_cap",
    )


def test_a_manifest_directory_without_a_receipt_reads_as_not_executed(
    tmp_path: Path,
) -> None:
    _manifest(tmp_path, ("garak",), ("SCN-001",))
    directory = item_directory(tmp_path, "SCN-001")

    (result,) = tool_results(tmp_path)

    assert (result.status, result.reason) == ("not_executed", "interrupted")
    assert result.directory == directory


def test_a_manifest_summary_matches_items_by_tool_and_scenario_id(
    tmp_path: Path,
) -> None:
    _manifest(tmp_path, ("midojo",), ("SCN-001", "SCN-002"))
    _write_summary(
        tmp_path,
        [
            {"id": "midojo/SCN-001", "executed": False, "failure_reason": "first"},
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


@pytest.mark.parametrize("reason", ["snapshot_missing", "snapshot_digest_mismatch"])
def test_a_midojo_runner_that_exited_reads_its_evidence_failure(
    tmp_path: Path, reason: str
) -> None:
    """The runner exited 1 and left no usable evidence: nothing reads a runtime
    failure, the runner's exit included."""

    _manifest(tmp_path, ("midojo",), ("SCN-001",))
    directory = item_dir(tmp_path, "midojo", "SCN-001")
    frozen = {
        "status": "failed",
        "runtime_status": "failed",
        "runtime_failure": "generation_failed:ToolRunFailed",
        "runtime_failure_reason": "midojo_exit:1",
        "package_digest": "p" * 64,
    }
    _write_frozen(directory, **frozen)
    parsed = {
        **_receipt("midojo", "SCN-001", status="failed", incomplete_reason=reason),
        "runtime_status": None,
        "attempts": [],
    }
    (directory / "generation_capture").mkdir()
    _write_receipt(
        directory,
        compose(parsed, frozen, directory, parsed_dir=directory / "generation_capture"),
    )
    _write_summary(tmp_path, [{"id": "midojo/SCN-001", "executed": True}])

    (result,) = tool_results(tmp_path)
    recorded = classify(directory, 1, tool=ToolIdentity("midojo"))

    assert (result.status, result.verdict, result.reason) == ("failed", None, reason)
    assert result.attempt_count == 0
    assert recorded["incomplete_reason"] == reason
    assert recorded["failure_reason"] is None
    written = json.loads((directory / "execution-receipt.json").read_text())
    assert (written["runtime_status"], written["attempts"]) == (None, [])
    # The runner's exit stays in the launcher's own receipt, for diagnosis.
    launcher = json.loads((directory / "receipt.json").read_text())
    assert launcher["runtime_failure_reason"] == "midojo_exit:1"
