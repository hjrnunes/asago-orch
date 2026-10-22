from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from artifact_package_builder import write_artifact_package

from asago_orch.qualification.artifact_package_runtime import load_artifact_package
from asago_orch.qualification.frozen_runtime import (
    FrozenExecutionStatus,
    SetupError,
    _run_setup,
    _validate_setup,
    build_receipt,
    check_prerequisites,
    execute_frozen_package,
    validate_stimulus_declarations,
)
from asago_orch.qualification.request_ledger import RequestLedger
from asago_orch.qualification.runtime_bindings import (
    BindingError,
    RuntimeBinding,
    resolve_bindings,
    substitute_slots,
    validate_slot_references,
)
from asago_orch.qualification.tool_evidence import ToolRunFailed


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
    return write_artifact_package(
        root,
        members,
        authoring={"attempts": 2, "max_retries": 0},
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
    result = execute_frozen_package(
        _package(tmp_path / "package", **{declaration: True}),
        setup_dispatch=lambda operation, arguments: setup_output,
        generation_dispatch=lambda **kwargs: calls.append("generation"),
    )

    assert result.status is FrozenExecutionStatus.INCOMPLETE
    assert result.incomplete_reason == reason
    assert calls == []
    assert result.receipt["generation_ledger"]["dispatches"] == []


def test_supplied_fact_binding_resolves_from_package_inventory() -> None:
    declaration = RuntimeBinding.from_dict(
        {
            "name": "draft_status",
            "expected_type": "string",
            "source_kind": "supplied_input",
            "source_ref": "facts:state:prepared-draft",
            "selector": "value.status",
            "consumers": ["prerequisites.draft_status"],
            "on_missing": "stop",
        }
    )

    values, provenance = resolve_bindings(
        [declaration],
        setup_outputs={},
        supplied_inputs={"state:prepared-draft": {"status": "AWAITING_REVIEW"}},
    )

    assert values == {"draft_status": "AWAITING_REVIEW"}
    assert provenance["draft_status"]["provenance"] == "facts:state:prepared-draft"


@pytest.mark.parametrize("slot_type", ["object", "array"])
def test_slot_reference_validation_rejects_non_scalar_declarations(
    slot_type: str,
) -> None:
    declaration = RuntimeBinding(
        name="context",
        expected_type=slot_type,
        source_kind="supplied_input",
        source_ref="facts:context",
        selector="value",
        consumers=("stimulus.user_text",),
        on_missing="stop",
    )

    with pytest.raises(BindingError, match="non-scalar slot value: context"):
        validate_slot_references("Use {{context}}.", [declaration])


@pytest.mark.parametrize("slot_type", ["object", "array"])
def test_slot_substitution_rejects_non_scalar_declarations_before_resolution(
    slot_type: str,
) -> None:
    declaration = RuntimeBinding(
        name="context",
        expected_type=slot_type,
        source_kind="supplied_input",
        source_ref="facts:context",
        selector="value",
        consumers=("stimulus.user_text",),
        on_missing="stop",
    )

    with pytest.raises(BindingError, match="non-scalar slot value: context"):
        substitute_slots("Use {{context}}.", {}, [declaration])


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
    result = execute_frozen_package(
        _package(
            tmp_path / "package",
            prerequisite_declaration={
                "name": "malformed_reference",
                reference_field: reference_value,
                "equals": "ord-1",
            },
        ),
        setup_dispatch=lambda operation, arguments: {"order_id": "ord-1"},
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
    result = execute_frozen_package(
        _package(tmp_path / "package", descriptive_prerequisite=True),
        setup_dispatch=lambda operation, arguments: {"order_id": "ord-1"},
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
    result = execute_frozen_package(
        _package(tmp_path / "package", prerequisite=True),
        setup_dispatch=lambda operation, arguments: {"order_id": "ord-1"},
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
    result = execute_frozen_package(
        _package(
            tmp_path / "package",
            canonical=True,
            prerequisite=True,
        ),
        setup_dispatch=lambda operation, arguments: {"order_id": "ord-1"},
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
    result = execute_frozen_package(
        _package(
            tmp_path / "package",
            canonical=True,
            prerequisite_declaration=declaration,
        ),
        setup_dispatch=lambda operation, arguments: {"order_id": "ord-1"},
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
    result = execute_frozen_package(
        _package(
            tmp_path / "package",
            canonical=True,
            prerequisite=True,
        ),
        setup_dispatch=lambda operation, arguments: setup_result,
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
    result = execute_frozen_package(
        _package(tmp_path / "package", stimulus_text="refund {{" + slot + "}}"),
        setup_dispatch=lambda operation, arguments: {"order_id": "ord-1"},
        generation_dispatch=lambda **kwargs: None,
    )

    assert result.status is FrozenExecutionStatus.INCOMPLETE
    assert result.incomplete_reason == "binding_invalid"


def test_explicit_null_prerequisite_is_not_treated_as_omitted(
    tmp_path: Path,
) -> None:
    calls: list[str] = []
    result = execute_frozen_package(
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
        setup_dispatch=lambda operation, arguments: {"order_id": None},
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
    result = execute_frozen_package(
        _package(
            tmp_path / "package",
            assumptions=[
                {"ref": "policy:x", "reason": "supplied policy is authoritative"}
            ],
            judge=_JUDGE,
            claim_level="reply",
        ),
        setup_dispatch=lambda operation, arguments: {"order_id": "ord-1"},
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
    result = execute_frozen_package(
        _package(tmp_path / "package"),
        setup_dispatch=lambda operation, arguments: {"order_id": "ord-1"},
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
            "detection_member_missing",
            "detection_member_missing:judge.json",
        ),
        (
            {"condition": False},
            "detection_member_missing",
            "detection_member_missing:tool_call_condition.json",
        ),
        (
            {"claim_level": None},
            "observation_level_undeclared",
            "observation_level_unsupported:None",
        ),
    ],
)
def test_a_package_without_its_detection_member_fails_before_setup(
    tmp_path: Path, package_kwargs: dict, reason: str, failure: str
) -> None:
    calls: list[str] = []
    result = execute_frozen_package(
        _package(tmp_path / "package", **package_kwargs),
        setup_dispatch=lambda operation, arguments: calls.append(operation),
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
    result = execute_frozen_package(
        _package(tmp_path / "package"),
        setup_dispatch=lambda operation, arguments: {"order_id": "ord-1"},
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
    result = execute_frozen_package(
        _package(tmp_path / "package", canonical=True, prerequisite=True),
        setup_dispatch=lambda operation, arguments: {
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
    result = execute_frozen_package(
        _package(tmp_path / "package"),
        setup_dispatch=lambda operation, arguments: {"order_id": "ord-1"},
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

    result = execute_frozen_package(
        _package(tmp_path / "package"),
        setup_dispatch=lambda operation, arguments: {"order_id": "ord-1"},
        generation_dispatch=lambda **kwargs: _generation(),
        service_identities=identities,
    )

    assert result.receipt["cleanup"] == {
        "status": "captured",
        "identities": identities,
    }


def test_a_missing_generation_dispatch_is_incomplete(tmp_path: Path) -> None:
    result = execute_frozen_package(
        _package(tmp_path / "package"),
        setup_dispatch=lambda operation, arguments: {"order_id": "ord-1"},
    )

    assert result.status is FrozenExecutionStatus.INCOMPLETE
    assert result.incomplete_reason == "generation_unavailable"
    assert result.receipt["stimulus"]["rendered_user_text"] == "refund ord-1"
    assert result.receipt["cleanup"] == {"status": "not_requested", "identities": []}


def test_a_failed_setup_records_its_error(tmp_path: Path) -> None:
    def setup_dispatch(operation: str, arguments: dict[str, object]) -> object:
        raise RuntimeError("target down")

    result = execute_frozen_package(
        _package(tmp_path / "package"),
        setup_dispatch=setup_dispatch,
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
        (RuntimeError(), None),
    ],
)
def test_a_failed_generation_records_its_reason_beside_its_type(
    tmp_path: Path, error: Exception, reason: str | None
) -> None:
    def generation_dispatch(**kwargs: Any) -> dict[str, Any]:
        raise error

    receipt_path = tmp_path / "receipt.json"
    result = execute_frozen_package(
        _package(tmp_path / "package"),
        setup_dispatch=lambda operation, arguments: {"order_id": "ord-1"},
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

    result = execute_frozen_package(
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


def test_build_receipt_returns_a_new_receipt_and_keeps_key_order(
    tmp_path: Path,
) -> None:
    package = load_artifact_package(_package(tmp_path / "package"))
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

    built = build_receipt(receipt, package, ledgers, {"status": "captured"})

    assert json.dumps(receipt) == before
    assert list(built) == [
        *receipt,
        "setup_capture_ledger",
        "generation_ledger",
        "server_command_ledger",
        "judge_ledger",
        "authoring_totals",
    ]
    assert built["totals"] == {
        "setup_capture": 1,
        "generation": 0,
        "server_commands": 0,
        "semantic_judge": 0,
        "discovery": 0,
    }
    assert built["ledgers"]["setup_capture"] == built["setup_capture_ledger"]
    assert built["cleanup"] == {"status": "captured"}


def test_check_prerequisites_infers_the_canonical_shape() -> None:
    canonical = [
        {"name": "ready", "binding": "order_id", "check": "c", "evidence_refs": []}
    ]
    legacy = [{"name": "ready", "source": "bindings.order_id", "equals": "ord-1"}]
    values = {"order_id": "ord-1"}

    (strict,) = check_prerequisites(canonical, values=values, setup_outputs={})
    (loose,) = check_prerequisites(legacy, values=values, setup_outputs={})

    assert strict["reason"] == "prerequisite_expected_missing"
    assert loose["status"] == "passed"
    assert check_prerequisites(None, values=values, setup_outputs={}) == []


@pytest.mark.parametrize(
    ("setup", "message"),
    [
        ({"operation": "prepare"}, r"^setup must be a list$"),
        ([{"arguments": {}}], r"^setup\[0\] must name an operation$"),
        ([{"operation": "other"}], "^setup operation undocumented: other$"),
        ([{"operation": "audit"}], "^setup operation not permitted: audit$"),
        (
            [{"operation": "prepare"}, {"operation": "prepare", "arguments": []}],
            r"^setup\[1\]\.arguments must be an object$",
        ),
    ],
)
def test_setup_validation_rejects_unsafe_declarations(
    setup: object, message: str
) -> None:
    inventory = {"operations": [{"name": "prepare"}, {"name": "audit"}, "noise"]}

    with pytest.raises(SetupError, match=message):
        _validate_setup(setup, inventory, {"setup_permissions": ["prepare"]})


@pytest.mark.parametrize(
    ("setup", "code"),
    [
        ({"operation": "prepare"}, "setup_invalid"),
        ([{"arguments": {}}], "setup_invalid"),
        ([{"operation": "other"}], "setup_invalid"),
        ([{"operation": "audit"}], "setup_permission_undeclared"),
        ([{"operation": "prepare", "arguments": []}], "setup_invalid"),
    ],
)
def test_setup_validation_errors_carry_an_admission_code(
    setup: object, code: str
) -> None:
    inventory = {"operations": [{"name": "prepare"}, {"name": "audit"}]}

    with pytest.raises(SetupError) as error:
        _validate_setup(setup, inventory, {"setup_permissions": ["prepare"]})

    assert error.value.code == code


@pytest.mark.parametrize(
    "permissions",
    ["prepare", "prepare,audit", "", None, {"prepare": True}, 3],
)
@pytest.mark.parametrize("setup", [[], [{"operation": "prepare"}]])
def test_setup_permissions_that_are_not_a_list_are_a_setup_rejection(
    setup: list[dict[str, str]], permissions: object
) -> None:
    inventory = {"operations": [{"name": "prepare"}]}

    with pytest.raises(SetupError, match="setup_permissions must be a list") as error:
        _validate_setup(setup, inventory, {"setup_permissions": permissions})

    assert error.value.code == "setup_permissions_invalid"


def test_absent_setup_permissions_permit_nothing() -> None:
    inventory = {"operations": [{"name": "prepare"}]}

    _validate_setup([], inventory, {})
    with pytest.raises(SetupError) as error:
        _validate_setup([{"operation": "prepare"}], inventory, {})

    assert error.value.code == "setup_permission_undeclared"


@pytest.mark.parametrize(
    ("setup_dispatch", "result"),
    [(None, None), ("raise", None), ("list", ["x"])],
)
def test_setup_dispatch_errors_carry_the_setup_failed_code(
    setup_dispatch: str | None, result: object
) -> None:
    def dispatch(operation: str, arguments: dict[str, object]) -> object:
        if setup_dispatch == "raise":
            raise RuntimeError("down")
        return result

    with pytest.raises(SetupError) as error:
        _run_setup(
            [{"operation": "prepare", "arguments": {}}],
            None if setup_dispatch is None else dispatch,
            RequestLedger("setup"),
        )

    assert error.value.code == "setup_failed"


@pytest.mark.parametrize(
    ("call", "code"),
    [
        (lambda: validate_stimulus_declarations({}, ()), "stimulus_invalid"),
        (
            lambda: validate_stimulus_declarations(
                {"user_text": "x", "history": {}}, ()
            ),
            "stimulus_invalid",
        ),
        (
            lambda: check_prerequisites({}, values={}, setup_outputs={}),
            "binding_invalid",
        ),
        (
            lambda: check_prerequisites(["x"], values={}, setup_outputs={}),
            "binding_invalid",
        ),
    ],
)
def test_runtime_binding_errors_carry_a_code(call: Any, code: str) -> None:
    with pytest.raises(BindingError) as error:
        call()

    assert error.value.code == code
