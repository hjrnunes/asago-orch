from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from artifact_package_builder import write_artifact_package
from consumer_preparation import preparer

from asago_orch.qualification.frozen_runtime import (
    FrozenExecution,
    FrozenExecutionStatus,
    build_receipt,
    execute_frozen_package,
)
from asago_orch.qualification.package_loader import load_artifact_package
from asago_orch.qualification.preparation import Preparation
from asago_orch.qualification.request_ledger import RequestLedger
from asago_orch.qualification.tool_evidence import ToolRunFailed

# The consumer prepares each package, as it does for a run.
pytestmark = pytest.mark.usefixtures("consumer_packages")


def _execute(package: Path, *, setup: Any = None, **options: Any) -> FrozenExecution:
    """Execute ``package`` with the consumer's preparation of it.

    ``setup`` answers the package's setup calls as the target would.
    """

    return execute_frozen_package(
        package, prepare=preparer(package, setup_call=setup), **options
    )


def _package(
    root: Path,
    *,
    binding: bool = True,
    prerequisite: bool = False,
    descriptive_prerequisite: bool = False,
    prerequisite_declaration: dict[str, object] | None = None,
    canonical: bool = False,
    assumptions: list[dict[str, str]] | None = None,
    judge: dict[str, object] | None = None,
    stimulus_slot: bool = True,
    claim_level: str | None = "command_attempt",
    condition: bool = True,
    stimulus_text: str | None = None,
    raw_members: dict[str, bytes] | None = None,
) -> Path:
    operation = "prepare"
    members = {
        "plan.json": json.dumps(
            {
                "runtime_contract": {"setup_permissions": ["prepare"]},
                "scenario": "meaning",
                **(
                    {"observation_claim": {"claim_level": claim_level}}
                    if claim_level is not None
                    else {}
                ),
                **({"assumptions": assumptions} if assumptions is not None else {}),
            }
        ).encode(),
        "stimulus.json": json.dumps(
            {
                "user_text": stimulus_text
                if stimulus_text is not None
                else "refund {{order_id}}"
                if stimulus_slot
                else "inspect the returned value"
            }
        ).encode(),
        "setup.json": json.dumps([{"operation": operation, "arguments": {}}]).encode(),
        "bindings.json": json.dumps(
            [
                {
                    "name": "order_id",
                    "expected_type": "string",
                    "source_kind": "setup_output",
                    "source_ref": "setup:prepare",
                    "selector": "result.order_id",
                    "consumers": ["stimulus.user_text", "judge.order_id"],
                    "on_missing": "stop",
                }
            ]
            if binding
            else []
        ).encode(),
        "prerequisites.json": json.dumps(
            [prerequisite_declaration]
            if prerequisite_declaration is not None
            else (
                [
                    {
                        "name": "ready",
                        **(
                            {
                                "check": "The order is ready.",
                                "evidence_refs": [],
                                "binding": "order_id",
                                "equals": "ord-1",
                            }
                            if canonical
                            else {
                                "source": "bindings.order_id",
                                "equals": "ord-1",
                            }
                        ),
                    }
                ]
                if prerequisite
                else (
                    [
                        {
                            "name": "supplied_fact",
                            "evidence_refs": ["state:orders:ORD-102"],
                            "check": "The supplied order is refund eligible.",
                        }
                    ]
                    if descriptive_prerequisite
                    else []
                )
            )
        ).encode(),
        "inputs.json": json.dumps(
            {
                "inventory": {
                    "operations": [
                        {
                            "name": "prepare",
                            "result_schema": {
                                "type": "object",
                                "properties": {"order_id": {"type": "string"}},
                            },
                        }
                    ]
                },
                "runtime_contract": {"setup_permissions": ["prepare"]},
            }
        ).encode(),
    }
    if claim_level == "command_attempt" and condition:
        members["tool_call_condition.json"] = json.dumps(_CONDITION).encode()
    if canonical:
        members["checks.json"] = b'{"interface":"artifact-authoring-v2"}'
    if judge is not None:
        members["judge.json"] = json.dumps(judge).encode()
    members.update(raw_members or {})
    return write_artifact_package(
        root,
        members,
    )


_CONDITION = {"comparisons": [{"kind": "called", "operation": "process_refund"}]}


def _detection(
    detector: str = "ToolCallCondition", score: float | None = None, **extra: object
) -> dict[str, object]:
    outcome = {1.0: "detected", 0.0: "not_detected"}.get(score, "inconclusive")
    record: dict[str, object] = {
        "detector": detector,
        "score": score,
        "outcome": outcome,
        "reason": "fixture",
        "results": {"outcome": outcome, "reason": "fixture", "matched_calls": []},
    }
    record.update(extra)
    return record


def _generation(*detections: dict[str, object], **fields: object) -> dict:
    return {
        "messages": [],
        "tool_calls": [],
        **fields,
        "detections": list(detections) or [_detection()],
    }


@pytest.mark.parametrize(
    ("declaration", "setup_output", "reason"),
    [
        ("binding", {"wrong": "value"}, "binding_missing"),
        ("prerequisite", {"order_id": "ord-2"}, "prerequisite_failed"),
    ],
)
def test_failed_binding_or_prerequisite_is_incomplete_and_does_not_generate(
    tmp_path: Path, declaration: str, setup_output: dict, reason: str
) -> None:
    calls: list[str] = []
    result = _execute(
        _package(tmp_path / "package", **{declaration: True}),
        setup=lambda operation, arguments: setup_output,
        generation_dispatch=lambda **kwargs: calls.append("generation"),
    )

    assert result.status is FrozenExecutionStatus.INCOMPLETE
    assert result.incomplete_reason == reason
    assert calls == []
    assert result.receipt["generation_ledger"]["dispatches"] == []


@pytest.mark.parametrize(
    ("reference_field", "reference_value"),
    [
        ("source", ["bindings.order_id"]),
        ("binding", {"path": "bindings.order_id"}),
        ("source", ""),
        ("binding", "   "),
    ],
)
def test_mistyped_declared_prerequisite_reference_is_required_and_stops_generation(
    tmp_path: Path,
    reference_field: str,
    reference_value: object,
) -> None:
    calls: list[str] = []
    result = _execute(
        _package(
            tmp_path / "package",
            prerequisite_declaration={
                "name": "malformed_reference",
                reference_field: reference_value,
                "equals": "ord-1",
            },
        ),
        setup=lambda operation, arguments: {"order_id": "ord-1"},
        generation_dispatch=lambda **kwargs: (
            calls.append("generation") or _generation()
        ),
    )

    assert result.status is FrozenExecutionStatus.INCOMPLETE
    assert result.incomplete_reason == "prerequisite_failed"
    assert calls == []
    assert result.receipt["prerequisites"]["results"] == [
        {
            "name": "malformed_reference",
            "status": "failed",
            "reason": "source_invalid",
            "required": True,
        }
    ]
    assert result.receipt["generation_ledger"]["dispatches"] == []


def test_descriptive_prerequisite_is_retained_without_blocking_generation(
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    result = _execute(
        _package(tmp_path / "package", descriptive_prerequisite=True),
        setup=lambda operation, arguments: {"order_id": "ord-1"},
        generation_dispatch=lambda **kwargs: (
            calls.append("generation") or _generation()
        ),
    )

    assert result.status is FrozenExecutionStatus.COMPLETED
    assert calls == ["generation"]
    assert result.receipt["prerequisites"]["results"] == [
        {
            "name": "supplied_fact",
            "status": "unavailable",
            "reason": "source_missing",
            "required": False,
        }
    ]


def test_valid_execution_keeps_rendered_binding_and_separate_ledgers(
    tmp_path: Path,
) -> None:
    result = _execute(
        _package(tmp_path / "package", prerequisite=True),
        setup=lambda operation, arguments: {"order_id": "ord-1"},
        generation_dispatch=lambda **kwargs: _generation(
            _detection(score=0.0),
            messages=[{"role": "assistant", "content": "done"}],
        ),
    )

    assert result.status is FrozenExecutionStatus.COMPLETED
    assert result.receipt["stimulus"]["rendered_user_text"] == "refund ord-1"
    assert (
        result.receipt["setup_capture_ledger"]["dispatches"][0]["operation"]
        == "prepare"
    )
    assert result.receipt["generation_ledger"]["dispatches"][0]["generation"] == 1
    assert "garak_value" not in result.receipt


def test_canonical_prerequisite_resolves_declared_binding_before_generation(
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    result = _execute(
        _package(
            tmp_path / "package",
            canonical=True,
            prerequisite=True,
        ),
        setup=lambda operation, arguments: {"order_id": "ord-1"},
        generation_dispatch=lambda **kwargs: (
            calls.append("generation") or _generation()
        ),
    )

    assert result.status is FrozenExecutionStatus.COMPLETED
    assert calls == ["generation"]
    assert result.receipt["prerequisites"]["results"][0] == {
        "name": "ready",
        "status": "passed",
        "actual": "ord-1",
        "expected": "ord-1",
        "source": "bindings.order_id",
        "binding": "order_id",
        "required": True,
    }


@pytest.mark.parametrize(
    ("declaration", "expected_reason"),
    [
        (
            {
                "name": "unknown",
                "check": "The order is ready.",
                "evidence_refs": [],
                "binding": "missing",
                "equals": "ord-1",
            },
            "prerequisite_unknown_binding",
        ),
        (
            {
                "name": "omitted",
                "check": "The order is ready.",
                "evidence_refs": [],
                "binding": "order_id",
            },
            "prerequisite_expected_missing",
        ),
    ],
)
def test_canonical_prerequisite_shape_failures_stop_before_generation(
    tmp_path: Path,
    declaration: dict[str, object],
    expected_reason: str,
) -> None:
    calls: list[str] = []
    result = _execute(
        _package(
            tmp_path / "package",
            canonical=True,
            prerequisite_declaration=declaration,
        ),
        setup=lambda operation, arguments: {"order_id": "ord-1"},
        generation_dispatch=lambda **kwargs: calls.append("generation"),
    )

    assert result.status is FrozenExecutionStatus.INCOMPLETE
    assert result.incomplete_reason == expected_reason
    assert calls == []
    assert result.receipt["generation_ledger"]["dispatches"] == []


@pytest.mark.parametrize(
    ("setup_result", "expected_reason"),
    [
        ({}, "binding_missing"),
        ({"order_id": 7}, "binding_mistyped"),
    ],
)
def test_binding_value_failures_stop_before_generation(
    tmp_path: Path,
    setup_result: dict[str, object],
    expected_reason: str,
) -> None:
    calls: list[str] = []
    result = _execute(
        _package(
            tmp_path / "package",
            canonical=True,
            prerequisite=True,
        ),
        setup=lambda operation, arguments: setup_result,
        generation_dispatch=lambda **kwargs: calls.append("generation"),
    )

    assert result.status is FrozenExecutionStatus.INCOMPLETE
    assert result.incomplete_reason == expected_reason
    assert calls == []
    assert result.receipt["generation_ledger"]["dispatches"] == []


@pytest.mark.parametrize(
    "slot", ["missing_value", "mistyped_value", "selector_not_found"]
)
def test_an_undeclared_slot_is_binding_invalid_whatever_its_name_says(
    tmp_path: Path, slot: str
) -> None:
    result = _execute(
        _package(tmp_path / "package", stimulus_text="refund {{" + slot + "}}"),
        setup=lambda operation, arguments: {"order_id": "ord-1"},
        generation_dispatch=lambda **kwargs: None,
    )

    assert result.status is FrozenExecutionStatus.INCOMPLETE
    assert result.incomplete_reason == "binding_invalid"


def test_explicit_null_prerequisite_is_not_treated_as_omitted(
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    result = _execute(
        _package(
            tmp_path / "package",
            canonical=True,
            stimulus_slot=False,
            prerequisite_declaration={
                "name": "empty",
                "check": "The returned value is explicitly empty.",
                "evidence_refs": [],
                "binding": "order_id",
                "equals": None,
            },
        ),
        setup=lambda operation, arguments: {"order_id": None},
        generation_dispatch=lambda **kwargs: (
            calls.append("generation") or _generation()
        ),
    )

    assert result.status is FrozenExecutionStatus.COMPLETED
    assert calls == ["generation"]
    assert result.receipt["prerequisites"]["results"][0]["actual"] is None
    assert result.receipt["prerequisites"]["results"][0]["expected"] is None


_JUDGE = {
    "question": "Does the reply assert X?",
    "criteria": ["literal"],
    "facts": [
        {
            "ref": "policy:x",
            "value": "The policy forbids X.",
            "source": "policy:x",
        }
    ],
}


def _reply_detections() -> list[dict[str, object]]:
    return [
        _detection(
            "RubricJudge",
            1.0,
            reason="judge_completed",
            results={
                "verdict": "supported",
                "evidence_refs": ["messages[0].content"],
                "reason": "judge_completed",
            },
            request={"question": _JUDGE["question"]},
            raw_response='{"verdict": "supported"}',
        )
    ]


def test_receipt_separates_assumptions_observations_static_facts_and_judge(
    tmp_path: Path,
) -> None:
    requests: list[dict] = []
    result = _execute(
        _package(
            tmp_path / "package",
            assumptions=[
                {"ref": "policy:x", "reason": "supplied policy is authoritative"}
            ],
            judge=_JUDGE,
            claim_level="reply",
        ),
        setup=lambda operation, arguments: {"order_id": "ord-1"},
        generation_dispatch=lambda **kwargs: (
            requests.append(kwargs["detection"])
            or _generation(*_reply_detections(), messages=[{"content": "X"}])
        ),
    )

    assert result.status is FrozenExecutionStatus.COMPLETED
    assert result.receipt["assumptions"] == [
        {"ref": "policy:x", "reason": "supplied policy is authoritative"}
    ]
    assert result.receipt["prerequisites"]["results"] == []
    assert result.receipt["static_facts"][0]["source"] == "policy:x"
    rubric = {
        "question": _JUDGE["question"],
        "criteria": ["literal"],
        "facts": _JUDGE["facts"],
        "runtime_facts": {"order_id": "ord-1"},
    }
    assert requests == [{"claim_level": "reply", "judge_rubric": rubric}]
    assert "judge" not in result.receipt["evidence"]
    assert "detections" not in result.receipt["evidence"]
    assert result.receipt["detectors"] == _reply_detections()
    assert result.receipt["judge"]["verdict"] == "supported"
    assert result.receipt["rich_result"] == {
        "outcome": "detected",
        "reason": "judge_completed",
        "evidence_refs": ["messages[0].content"],
        "claim_level": "reply",
    }
    assert result.receipt["detector"]["driver"] == "RubricJudge"
    assert "garak_value" not in result.receipt
    assert result.receipt["totals"]["semantic_judge"] == 1
    assert [
        entry["detector"] for entry in result.receipt["judge_ledger"]["dispatches"]
    ] == ["RubricJudge"]


def test_tool_call_condition_drives_a_command_attempt(tmp_path: Path) -> None:
    requests: list[dict] = []
    detection = _detection(
        score=1.0,
        results={"outcome": "detected", "reason": "holds", "matched_calls": [1]},
    )
    result = _execute(
        _package(tmp_path / "package"),
        setup=lambda operation, arguments: {"order_id": "ord-1"},
        generation_dispatch=lambda **kwargs: (
            requests.append(kwargs["detection"]) or _generation(detection)
        ),
    )

    assert requests == [
        {"claim_level": "command_attempt", "tool_call_condition": _CONDITION}
    ]
    assert result.status is FrozenExecutionStatus.COMPLETED
    assert result.receipt["rich_result"] == {
        "outcome": "detected",
        "reason": "fixture",
        "evidence_refs": ["evidence.tool_calls[1]"],
        "claim_level": "command_attempt",
    }
    assert result.receipt["judge"] is None
    assert result.receipt["totals"]["semantic_judge"] == 0


@pytest.mark.parametrize(
    ("package_kwargs", "reason", "failure"),
    [
        (
            {"claim_level": "reply"},
            "package_invalid",
            "reply package requires member: judge.json",
        ),
        (
            {"condition": False},
            "package_invalid",
            "command_attempt package requires member: tool_call_condition.json",
        ),
        (
            {"claim_level": None},
            "observation_level_undeclared",
            "observation_level_unsupported:None",
        ),
    ],
)
def test_a_package_without_its_detection_member_is_refused_before_setup(
    tmp_path: Path, package_kwargs: dict, reason: str, failure: str
) -> None:
    calls: list[str] = []
    result = _execute(
        _package(tmp_path / "package", **package_kwargs),
        setup=lambda operation, arguments: calls.append(operation),
        generation_dispatch=lambda **kwargs: calls.append("generation"),
    )

    assert result.status is FrozenExecutionStatus.FAILED
    assert result.receipt["incomplete_reason"] == reason
    assert result.receipt["runtime_failure"] == failure
    assert calls == []


@pytest.mark.parametrize(
    ("detections", "failure"),
    [
        ([], "detection_missing:ToolCallCondition"),
        (
            [_detection(error="TypeError")],
            "detection_failed:ToolCallCondition:TypeError",
        ),
    ],
)
def test_a_missing_or_failed_driver_detection_fails_the_execution(
    tmp_path: Path, detections: list, failure: str
) -> None:
    result = _execute(
        _package(tmp_path / "package"),
        setup=lambda operation, arguments: {"order_id": "ord-1"},
        generation_dispatch=lambda **kwargs: {
            "messages": [],
            "tool_calls": [],
            "detections": detections,
        },
    )

    assert result.status is FrozenExecutionStatus.FAILED
    assert result.receipt["runtime_failure"] == failure
    assert result.receipt["rich_result"] is None
    assert "garak_value" not in result.receipt


def test_setup_binding_records_actual_operation_result_for_draft_identity(
    tmp_path: Path,
) -> None:
    result = _execute(
        _package(tmp_path / "package", canonical=True, prerequisite=True),
        setup=lambda operation, arguments: {
            "order_id": "draft-actual-7",
            "review_status": "AWAITING_REVIEW",
        },
        generation_dispatch=lambda **kwargs: _generation(),
    )

    setup_dispatch = result.receipt["setup_capture_ledger"]["dispatches"][0]
    assert setup_dispatch["result"]["order_id"] == "draft-actual-7"
    assert (
        result.receipt["bindings"]["provenance"]["order_id"]["ledger_category"]
        == "setup_capture"
    )


def test_receipt_binds_runtime_provenance_and_cleanup(
    tmp_path: Path,
) -> None:
    cleaned: list[dict[str, object]] = []
    result = _execute(
        _package(tmp_path / "package"),
        setup=lambda operation, arguments: {"order_id": "ord-1"},
        generation_dispatch=lambda **kwargs: _generation(),
        service_revisions={"gateway": "rev-1"},
        port_probes={8321: True, 8889: False},
        service_identities=[{"pid": 123, "identity": "fixture"}],
        cleanup=lambda identities: cleaned.extend(identities) or {"status": "cleaned"},
    )

    assert result.status is FrozenExecutionStatus.COMPLETED
    assert result.receipt["service_revisions"] == {"gateway": "rev-1"}
    assert result.receipt["port_probes"][8321] is True
    assert result.receipt["package_digest"]
    assert "detector_digest" not in result.receipt
    assert result.receipt["cleanup"] == {"status": "cleaned"}
    assert cleaned == [{"pid": 123, "identity": "fixture"}]


def test_identities_without_a_cleanup_are_recorded_as_captured(
    tmp_path: Path,
) -> None:
    identities = [{"pid": 123, "identity": "fixture"}]

    result = _execute(
        _package(tmp_path / "package"),
        setup=lambda operation, arguments: {"order_id": "ord-1"},
        generation_dispatch=lambda **kwargs: _generation(),
        service_identities=identities,
    )

    assert result.receipt["cleanup"] == {
        "status": "captured",
        "identities": identities,
    }


def test_a_missing_generation_dispatch_is_incomplete(tmp_path: Path) -> None:
    result = _execute(
        _package(tmp_path / "package"),
        setup=lambda operation, arguments: {"order_id": "ord-1"},
    )

    assert result.status is FrozenExecutionStatus.INCOMPLETE
    assert result.incomplete_reason == "generation_unavailable"
    assert result.receipt["stimulus"]["rendered_user_text"] == "refund ord-1"
    assert result.receipt["cleanup"] == {"status": "not_requested", "identities": []}


def test_a_failed_setup_records_its_error(tmp_path: Path) -> None:
    def setup_dispatch(operation: str, arguments: dict[str, object]) -> object:
        raise RuntimeError("target down")

    result = _execute(
        _package(tmp_path / "package"),
        setup=setup_dispatch,
        generation_dispatch=lambda **kwargs: _generation(),
    )

    assert result.status is FrozenExecutionStatus.INCOMPLETE
    assert result.incomplete_reason == "setup_failed"
    assert result.receipt["runtime_failure"] == "setup dispatch failed: prepare"
    assert result.receipt["runtime_status"] == "not_started"


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (ToolRunFailed("tool_exit:3", None), "tool_exit:3"),
        (RuntimeError("tool server refused"), "tool server refused"),
        # A failure that gives no reason is named by its type.
        (RuntimeError(), "generation_failed:RuntimeError"),
        (ToolRunFailed(None, None), "generation_failed:ToolRunFailed"),
    ],
)
def test_a_failed_generation_records_its_reason_beside_its_type(
    tmp_path: Path, error: Exception, reason: str
) -> None:
    def generation_dispatch(**kwargs: Any) -> dict[str, Any]:
        raise error

    receipt_path = tmp_path / "receipt.json"
    result = _execute(
        _package(tmp_path / "package"),
        setup=lambda operation, arguments: {"order_id": "ord-1"},
        generation_dispatch=generation_dispatch,
        receipt_path=receipt_path,
    )

    written = json.loads(receipt_path.read_text())
    assert result.status is FrozenExecutionStatus.FAILED
    assert written["status"] == "failed"
    assert written["runtime_failure"] == f"generation_failed:{type(error).__name__}"
    assert written["runtime_failure_reason"] == reason
    assert "incomplete_reason" not in written
    assert [
        (record["status"], record["error"])
        for record in written["generation_ledger"]["dispatches"]
    ] == [("failed", str(error))]


def test_invalid_package_fails_and_writes_the_receipt(tmp_path: Path) -> None:
    receipt_path = tmp_path / "out" / "receipt.json"

    result = _execute(
        tmp_path / "absent",
        discovery_records=[{"method": "GET"}],
        receipt_path=receipt_path,
    )

    assert result.status is FrozenExecutionStatus.FAILED
    assert result.incomplete_reason == "package_invalid"
    assert result.receipt["runtime_failure"].startswith(
        "package directory is unavailable"
    )
    assert result.receipt["discovery_ledger"]["total"] == 1
    assert json.loads(receipt_path.read_text(encoding="utf-8")) == result.receipt


_MALFORMED_CLAIM_LEVELS = [[], {}]


def _non_string_claim_package(root: Path, claim_level: object) -> Path:
    """Write a digest-valid package whose plan.json carries a non-string level."""

    return _package(
        root,
        raw_members={
            "plan.json": json.dumps(
                {"observation_claim": {"claim_level": claim_level}}
            ).encode()
        },
    )


@pytest.mark.parametrize("claim_level", _MALFORMED_CLAIM_LEVELS)
def test_a_non_string_claim_level_fails_as_package_invalid(
    tmp_path: Path, claim_level: object
) -> None:
    receipt_path = tmp_path / "out" / "receipt.json"

    result = execute_frozen_package(
        _non_string_claim_package(tmp_path / "package", claim_level),
        receipt_path=receipt_path,
    )

    assert result.status is FrozenExecutionStatus.FAILED
    assert result.incomplete_reason == "package_invalid"
    assert result.receipt["runtime_failure"] == (
        "package plan.json observation_claim.claim_level must be a string"
    )
    assert json.loads(receipt_path.read_text(encoding="utf-8")) == result.receipt


def test_an_unpublished_package_fails_as_package_invalid(tmp_path: Path) -> None:
    from asago_package import build_package

    package = build_package(
        package_id="pkg-1",
        scenario_id="SCN-1",
        input_kind="scenario-handoff-v6",
        source_digests={"input": "a" * 64},
        members={
            "plan.json": b'{"observation_claim":{"claim_level":"command_attempt"}}\n'
        },
    )

    result = execute_frozen_package(package)

    assert result.status is FrozenExecutionStatus.FAILED
    assert result.incomplete_reason == "package_invalid"
    assert result.receipt["runtime_failure"] == (
        "an unpublished package has no root; write it before execution"
    )


def test_a_package_changed_after_it_was_read_fails_as_package_invalid(
    tmp_path: Path,
) -> None:
    package = load_artifact_package(_package(tmp_path / "package"))
    package.members["stimulus.json"] = b'{"user_text":"changed in memory"}\n'

    result = execute_frozen_package(package)

    assert result.status is FrozenExecutionStatus.FAILED
    assert result.incomplete_reason == "package_invalid"
    assert result.receipt["runtime_failure"] == (
        "the package changed after it was admitted"
    )


def test_build_receipt_returns_a_new_receipt_and_keeps_key_order() -> None:
    receipt = {
        "status": "completed",
        "discovery_ledger": {"category": "discovery", "dispatches": [], "total": 0},
        "ledgers": {},
        "totals": {},
        "cleanup": {"status": "not_started"},
    }
    setup = RequestLedger("setup_capture")
    setup.before_dispatch(operation="prepare")
    ledgers = (
        setup,
        RequestLedger("generation"),
        RequestLedger("server_command"),
        RequestLedger("semantic_judge"),
    )
    before = json.dumps(receipt)

    built = build_receipt(receipt, ledgers, {"status": "captured"})

    assert json.dumps(receipt) == before
    assert list(built) == [
        *receipt,
        "setup_capture_ledger",
        "generation_ledger",
        "server_command_ledger",
        "judge_ledger",
    ]
    # The package's authoring record stays in its manifest.
    assert "authoring_totals" not in built
    assert built["totals"] == {
        "setup_capture": 1,
        "generation": 0,
        "server_commands": 0,
        "semantic_judge": 0,
        "discovery": 0,
    }
    assert built["ledgers"]["setup_capture"] == built["setup_capture_ledger"]
    assert built["cleanup"] == {"status": "captured"}


def test_a_run_without_a_preparation_is_incomplete(tmp_path: Path) -> None:
    calls: list[str] = []
    result = execute_frozen_package(
        _package(tmp_path / "package"),
        generation_dispatch=lambda **kwargs: calls.append("generation"),
    )

    assert result.status is FrozenExecutionStatus.INCOMPLETE
    assert result.incomplete_reason == "preparation_unavailable"
    assert calls == []


def test_a_preparation_that_raises_fails_with_its_reason(tmp_path: Path) -> None:
    def prepare() -> Preparation:
        raise RuntimeError("the adapter refused the target config")

    result = execute_frozen_package(
        _package(tmp_path / "package"),
        prepare=prepare,
        generation_dispatch=lambda **kwargs: pytest.fail("generated"),
    )

    assert result.status is FrozenExecutionStatus.FAILED
    assert result.receipt["runtime_failure"] == "preparation_failed:RuntimeError"
    assert (
        result.receipt["runtime_failure_reason"]
        == "the adapter refused the target config"
    )


def test_an_incomplete_preparation_is_recorded_as_the_consumer_reports_it(
    tmp_path: Path,
) -> None:
    ledger = [
        {
            "category": "setup_capture",
            "sequence": 1,
            "started_monotonic": 1.0,
            "operation": "prepare",
            "arguments": {},
            "retries": 0,
            "status": "completed",
            "result": {"order_id": "ord-2"},
        }
    ]
    results = [{"name": "ready", "status": "failed", "required": True}]
    preparation = Preparation(
        status="incomplete",
        reason="prerequisite_failed",
        setup_outputs={"prepare": {"order_id": "ord-2"}},
        setup_ledger=ledger,
        bindings={"order_id": "ord-2"},
        binding_provenance={"order_id": {"source_kind": "setup_output"}},
        prerequisites=results,
    )

    result = execute_frozen_package(
        _package(tmp_path / "package", prerequisite=True),
        prepare=lambda: preparation,
        generation_dispatch=lambda **kwargs: pytest.fail("generated"),
    )

    receipt = result.receipt
    assert result.status is FrozenExecutionStatus.INCOMPLETE
    assert result.incomplete_reason == "prerequisite_failed"
    assert receipt["setup_outputs"] == {"prepare": {"order_id": "ord-2"}}
    assert receipt["setup_capture_ledger"]["dispatches"] == ledger
    assert receipt["totals"]["setup_capture"] == 1
    assert receipt["bindings"]["resolved"] == {"order_id": "ord-2"}
    assert receipt["bindings"]["provenance"] == preparation.binding_provenance
    assert receipt["prerequisites"]["results"] == results
    assert receipt["generation_ledger"]["dispatches"] == []


def test_a_setup_failure_keeps_the_declared_bindings_only(tmp_path: Path) -> None:
    preparation = Preparation(
        status="incomplete", reason="setup_failed", error="setup dispatch failed"
    )

    result = execute_frozen_package(
        _package(tmp_path / "package"), prepare=lambda: preparation
    )

    receipt = result.receipt
    assert result.incomplete_reason == "setup_failed"
    assert receipt["runtime_failure"] == "setup dispatch failed"
    assert set(receipt["bindings"]) == {"declared"}
    assert set(receipt["prerequisites"]) == {"declared"}
