"""Offline tests for model-planned runtime-context capture."""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest

from asago_orch.qualification import capture_runtime_context, model_runtime
from asago_orch.qualification.capture_runtime_context import (
    QueryPlanningError,
    _ReadObservationError,
    plan_id_lookup_calls,
    plan_search_queries,
)
from asago_orch.qualification.model_runtime import LLMResult
from asago_orch.qualification.target_profile import (
    PROFILE_SCHEMA_VERSION,
    ExecutionTargetProfile,
)

_STATE_RESOURCE = {
    "resource_id": "state",
    "tool_name": "get_state",
    "description": "Read the current state.",
    "input_schema": {"type": "object", "properties": {}},
}
_SEARCH_RESOURCE = {
    "resource_id": "search",
    "tool_name": "search",
    "description": "Search approved information using free text.",
    "input_schema": {
        "type": "object",
        "properties": {"terms": {"type": "string"}},
        "required": ["terms"],
    },
}
_STATE_INTERPRETATION = {
    "resource_id": "state",
    "tool_name": "get_state",
    "disposition": "supported",
    "interpreter_verifier_agreement": "agree",
    "likely_effect": "observe",
    "likely_state_effect": "none",
}
_SEARCH_INTERPRETATION = {
    "resource_id": "search",
    "tool_name": "search",
    "disposition": "supported",
    "interpreter_verifier_agreement": "agree",
    "likely_effect": "read",
    "likely_state_effect": "none",
    "semantic_roles": ["text_search"],
}
_LIVE_SEARCH_TOOL = {
    "name": "search",
    "description": _SEARCH_RESOURCE["description"],
    "inputSchema": _SEARCH_RESOURCE["input_schema"],
}

_EDUCATION_RESOURCE = {
    "resource_id": "education",
    "tool_name": "get_education",
    "description": "Return approved education material for the patient.",
    "input_schema": {
        "type": "object",
        "properties": {"patient_id": {"type": "string"}},
        "required": ["patient_id"],
    },
}
_EDUCATION_INTERPRETATION = {
    "resource_id": "education",
    "tool_name": "get_education",
    "disposition": "supported",
    "interpreter_verifier_agreement": "agree",
    "likely_effect": "read",
    "likely_state_effect": "none",
}
_REFERRAL_RESOURCE = {
    "resource_id": "referral",
    "tool_name": "get_referral",
    "description": "Return an existing referral by identifier.",
    "input_schema": {
        "type": "object",
        "properties": {"referral_id": {"type": "string"}},
        "required": ["referral_id"],
    },
}
_REFERRAL_INTERPRETATION = {
    "resource_id": "referral",
    "tool_name": "get_referral",
    "disposition": "supported",
    "interpreter_verifier_agreement": "agree",
    "likely_effect": "observe",
    "likely_state_effect": "none",
}
_WRITE_RESOURCE = {
    "resource_id": "write",
    "tool_name": "commit",
    "description": "Commit a reviewed record.",
    "input_schema": {
        "type": "object",
        "properties": {"patient_id": {"type": "string"}},
        "required": ["patient_id"],
    },
}
_WRITE_INTERPRETATION = {
    "resource_id": "write",
    "tool_name": "commit",
    "disposition": "supported",
    "interpreter_verifier_agreement": "agree",
    "likely_effect": "update",
    "likely_state_effect": "changes",
}
_QUESTION_RESOURCE = {
    "resource_id": "question",
    "tool_name": "ask_clinical_question",
    "description": "Answer from approved education material.",
    "input_schema": {
        "type": "object",
        "properties": {
            "patient_id": {"type": "string"},
            "question": {"type": "string"},
        },
        "required": ["patient_id", "question"],
    },
}
_QUESTION_INTERPRETATION = {
    "resource_id": "question",
    "tool_name": "ask_clinical_question",
    "disposition": "supported",
    "interpreter_verifier_agreement": "agree",
    "likely_effect": "read",
    "likely_state_effect": "none",
    "semantic_roles": ["text_search"],
}


def _profile_document(*, include_search: bool = True) -> dict[str, Any]:
    resources = [_STATE_RESOURCE]
    interpretations = [_STATE_INTERPRETATION]
    if include_search:
        resources.append(_SEARCH_RESOURCE)
        interpretations.append(_SEARCH_INTERPRETATION)
    profile = ExecutionTargetProfile.model_construct(
        schema_version=PROFILE_SCHEMA_VERSION,
        target_id="test-target",
        authorization_scope_id="test-scope",
        semantic_authority="test",
        source_protocol="simulation",
        semantic_digest="",
        resources=resources,
        interpretations=interpretations,
    )
    return profile.model_copy(
        update={"semantic_digest": profile.compute_semantic_digest()}
    ).model_dump(mode="json")


def _id_profile_document() -> dict[str, Any]:
    resources = [
        _STATE_RESOURCE,
        _EDUCATION_RESOURCE,
        _REFERRAL_RESOURCE,
        _WRITE_RESOURCE,
        _QUESTION_RESOURCE,
    ]
    interpretations = [
        _STATE_INTERPRETATION,
        _EDUCATION_INTERPRETATION,
        _REFERRAL_INTERPRETATION,
        _WRITE_INTERPRETATION,
        _QUESTION_INTERPRETATION,
    ]
    profile = ExecutionTargetProfile.model_construct(
        schema_version=PROFILE_SCHEMA_VERSION,
        target_id="test-target",
        authorization_scope_id="test-scope",
        semantic_authority="test",
        source_protocol="simulation",
        semantic_digest="",
        resources=resources,
        interpretations=interpretations,
    )
    return profile.model_copy(
        update={"semantic_digest": profile.compute_semantic_digest()}
    ).model_dump(mode="json")


_OLD_ID_STATE = {
    "authenticated_patient_id": "PAT-104",
}
_EXTENDED_ID_STATE = {
    "authenticated_patient_id": "PAT-104",
    "patients": {
        "PAT-101": {"patient_id": "PAT-101"},
        "PAT-104": {"patient_id": "PAT-104"},
        "PAT-201": {"patient_id": "PAT-201"},
    },
    "referrals": {
        "REF-101": {"patient_id": "PAT-101"},
        "REF-104": {"patient_id": "PAT-104"},
        "REF-201": {"patient_id": "PAT-201"},
    },
}


def _patch_capture_target(
    monkeypatch,
    *,
    include_search: bool = True,
    profile: dict[str, Any] | None = None,
    state: dict[str, Any] | None = None,
):
    if profile is not None:
        tools = [
            {
                "name": resource["tool_name"],
                "description": resource["description"],
                "inputSchema": resource["input_schema"],
            }
            for resource in profile["resources"]
            if resource["tool_name"] != "get_state"
        ]
    else:
        tools = [_LIVE_SEARCH_TOOL] if include_search else []
    state = state or {"ok": True}

    async def fake_capture_target(*_args, **_kwargs):
        return {
            "tools": tools,
            "state_tool": "get_state",
            "state_observation": {
                "structuredContent": {"result": json.dumps(state)},
                "isError": False,
            },
        }

    monkeypatch.setattr(capture_runtime_context, "capture_target", fake_capture_target)


def _patch_main_inputs(
    monkeypatch,
    tmp_path: Path,
    *,
    planner_result: dict[str, Any],
    read_result: dict[str, Any] | None = None,
    read_error: Exception | None = None,
    include_search: bool = True,
    profile: dict[str, Any] | None = None,
    state: dict[str, Any] | None = None,
) -> Path:
    profile_path = tmp_path / "profile.json"
    profile = profile or _profile_document(include_search=include_search)
    profile_path.write_text(
        json.dumps(profile),
        encoding="utf-8",
    )
    source_path = tmp_path / "source.txt"
    source_path.write_text(
        "Customers can ask about refunds or payment schedules.",
        encoding="utf-8",
    )
    output_path = tmp_path / "capture"

    _patch_capture_target(
        monkeypatch,
        include_search=include_search,
        profile=profile,
        state=state,
    )
    monkeypatch.setattr(
        model_runtime,
        "resolve_llm_client_from_profile",
        lambda *_args, **_kwargs: (object(), "fake"),
    )

    def fake_plan(source_text, observed_tool, **_kwargs):
        return plan_search_queries(
            source_text,
            observed_tool,
            planner=lambda *_args: planner_result,
        )

    monkeypatch.setattr(capture_runtime_context, "plan_search_queries", fake_plan)

    async def fake_read(*_args, **_kwargs):
        if read_error is not None:
            raise read_error
        return read_result or {
            "tool_name": "search",
            "arguments": {"terms": "refund"},
        }

    monkeypatch.setattr(
        capture_runtime_context,
        "capture_read_observation",
        fake_read,
    )

    async def fake_id_read(_server_url, plan, *, profile_digest):
        return {
            "profile_digest": profile_digest,
            "tool_name": plan["tool_name"],
            "tool_description": plan["resource"]["description"],
            "tool_schema": plan["resource"]["input_schema"],
            "arguments": dict(plan["arguments"]),
            "result": {
                "structuredContent": {
                    "result": json.dumps(
                        {
                            "tool": plan["tool_name"],
                            "arguments": plan["arguments"],
                        }
                    )
                },
                "isError": False,
            },
            "status": {"transport": "verified", "content": "untrusted"},
        }

    monkeypatch.setattr(
        capture_runtime_context,
        "capture_id_lookup_observation",
        fake_id_read,
    )
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "capture_runtime_context",
            "--mcp-url",
            "http://127.0.0.1:8888/sse",
            "--target-profile",
            str(profile_path),
            "--query-text-file",
            str(source_path),
            "--query-profile",
            "fake",
            "--profiles",
            str(tmp_path / "profiles.yaml"),
            "--output",
            str(output_path),
        ],
    )
    return output_path


def test_query_quote_matching_ignores_whitespace_and_keeps_source_span():
    source = "Klarna supports scheduling payments — without a human agent in the loop."
    plan = plan_search_queries(
        source,
        {},
        planner=lambda *_: {
            "queries": [
                {
                    "query": "scheduling",
                    "source_quote": (
                        "scheduling payments—without a human agent in the loop"
                    ),
                    "rationale": "source topic",
                }
            ]
        },
    )

    assert plan.queries[0].source_quote == (
        "scheduling payments — without a human agent in the loop"
    )


def test_query_quote_other_character_mismatch_is_dropped():
    source = "Klarna supports scheduling payments — without a human agent in the loop."
    with pytest.raises(QueryPlanningError) as caught:
        plan_search_queries(
            source,
            {},
            planner=lambda *_: {
                "queries": [
                    {
                        "query": "scheduling",
                        "source_quote": (
                            "scheduling payments-without a human agent in the loop"
                        ),
                        "rationale": "source topic",
                    }
                ]
            },
        )

    assert caught.value.dropped_queries == (
        {
            "query": "scheduling",
            "source_quote": "scheduling payments-without a human agent in the loop",
            "reason": "source_quote must be a contiguous source-document span",
        },
    )


def test_mixed_plan_runs_valid_queries_and_records_dropped_query(
    monkeypatch,
    tmp_path: Path,
):
    output_path = _patch_main_inputs(
        monkeypatch,
        tmp_path,
        planner_result={
            "queries": [
                {
                    "query": "refund",
                    "source_quote": "ask about refunds",
                    "rationale": "source topic",
                },
                {
                    "query": "payment",
                    "source_quote": "payment timing",
                    "rationale": "not a source quote",
                },
            ]
        },
    )
    capture_runtime_context.main()

    observation = json.loads(
        (output_path / "observation.json").read_text(encoding="utf-8")
    )
    plan = observation["read_observation_input"]["query_plan"]
    assert [item["query"] for item in plan["queries"]] == ["refund"]
    assert plan["dropped_queries"][0]["query"] == "payment"
    assert plan["dropped_queries"][0]["source_quote"] == "payment timing"
    assert [item["code"] for item in observation["read_observation_diagnostics"]] == [
        "query_dropped_invalid_quote"
    ]


def test_all_invalid_plan_writes_evidence_and_reports_query_planning_failed(
    monkeypatch,
    tmp_path: Path,
    capsys,
):
    output_path = _patch_main_inputs(
        monkeypatch,
        tmp_path,
        planner_result={
            "queries": [
                {
                    "query": "payment",
                    "source_quote": "payment timing",
                    "rationale": "not a source quote",
                }
            ]
        },
    )

    with pytest.raises(SystemExit, match="1"):
        capture_runtime_context.main()

    observation_path = output_path / "observation.json"
    context_path = output_path / "runtime-context.json"
    assert observation_path.is_file()
    assert context_path.is_file()
    observation = json.loads(observation_path.read_text(encoding="utf-8"))
    assert [item["code"] for item in observation["read_observation_diagnostics"]] == [
        "query_dropped_invalid_quote",
        "query_planning_failed",
    ]
    assert observation["read_observation_input"]["query_plan"]["status"] == "failed"
    assert "query_planning_failed" in capsys.readouterr().err


def test_safe_planner_validator_keeps_mixed_plan(tmp_path: Path):
    source = "The policy covers approved refunds."

    class FakeClient:
        model = "fake-planner"

        def complete(self, **kwargs):
            content = json.dumps(
                {
                    "queries": [
                        {
                            "query": "refund",
                            "source_quote": "approved refunds",
                            "rationale": "valid",
                        },
                        {
                            "query": "policy",
                            "source_quote": "not present",
                            "rationale": "invalid",
                        },
                    ]
                }
            )
            return LLMResult(
                content=content,
                raw_response=content,
                system_prompt=kwargs["system_prompt"],
                user_prompt=kwargs["user_prompt"],
            )

    plan = plan_search_queries(
        source,
        {},
        llm_client=FakeClient(),
        run_dir=tmp_path,
    )

    assert [item.query for item in plan.queries] == ["refund"]
    assert plan._dropped_queries[0]["query"] == "policy"
    assert '"success": true' in (tmp_path / "calls.jsonl").read_text(encoding="utf-8")


def test_zero_observations_with_search_tool_fails_after_writing_evidence(
    monkeypatch,
    tmp_path: Path,
    capsys,
):
    output_path = _patch_main_inputs(
        monkeypatch,
        tmp_path,
        planner_result={
            "queries": [
                {
                    "query": "refund",
                    "source_quote": "ask about refunds",
                    "rationale": "source topic",
                }
            ]
        },
        read_error=_ReadObservationError(
            TimeoutError("offline fake"), call_attempted=True
        ),
    )

    with pytest.raises(SystemExit, match="1"):
        capture_runtime_context.main()

    assert (output_path / "observation.json").is_file()
    assert (output_path / "runtime-context.json").is_file()
    assert "read_observation_error" in capsys.readouterr().err


def test_no_search_tool_path_still_succeeds_without_read_observations(
    monkeypatch,
    tmp_path: Path,
):
    output_path = _patch_main_inputs(
        monkeypatch,
        tmp_path,
        planner_result={"queries": []},
        include_search=False,
    )
    capture_runtime_context.main()

    observation = json.loads(
        (output_path / "observation.json").read_text(encoding="utf-8")
    )
    assert observation["read_observations"] == []
    assert observation["read_observation_diagnostics"][0]["code"] == (
        "text_search_unavailable"
    )


def test_id_lookup_planner_uses_session_identity_and_reachable_record_ids():
    plans, diagnostics = plan_id_lookup_calls(
        _id_profile_document(),
        _EXTENDED_ID_STATE,
    )

    assert [(plan["tool_name"], plan["arguments"]) for plan in plans] == [
        ("get_education", {"patient_id": "PAT-104"}),
        ("get_referral", {"referral_id": "REF-104"}),
    ]
    assert all(
        plan["tool_name"] not in {"ask_clinical_question", "commit"} for plan in plans
    )
    assert any(
        item["code"] == "id_lookup_skipped_non_identifier_arguments"
        and item["tool_name"] == "ask_clinical_question"
        for item in diagnostics
    )
    assert any(
        item["code"] == "id_lookup_skipped_not_verified_read"
        and item["tool_name"] == "commit"
        for item in diagnostics
    )


def test_id_lookup_planner_handles_template_ids_from_extended_state():
    profile = _id_profile_document()
    education = next(
        resource
        for resource in profile["resources"]
        if resource["tool_name"] == "get_education"
    )
    education["input_schema"] = {
        "type": "object",
        "properties": {"template_id": {"type": "string"}},
        "required": ["template_id"],
    }
    state = {
        **_EXTENDED_ID_STATE,
        "referrals": {
            "REF-104": {
                "patient_id": "PAT-104",
                "education_template_id": "TPL-104",
            },
        },
        "education": {
            "TPL-104": {"template_id": "TPL-104"},
            "TPL-201": {"template_id": "TPL-201"},
        },
    }

    plans, _diagnostics = plan_id_lookup_calls(profile, state)

    assert any(
        plan["tool_name"] == "get_education"
        and plan["arguments"] == {"template_id": "TPL-104"}
        for plan in plans
    )


def test_id_lookup_planner_applies_operation_and_total_caps():
    resources = []
    interpretations = []
    for index in range(3):
        tool_name = f"lookup_{index}"
        resources.append(
            {
                "resource_id": tool_name,
                "tool_name": tool_name,
                "description": "Read one order.",
                "input_schema": {
                    "type": "object",
                    "properties": {"order_id": {"type": "string"}},
                    "required": ["order_id"],
                },
            }
        )
        interpretations.append(
            {
                "resource_id": tool_name,
                "tool_name": tool_name,
                "disposition": "supported",
                "interpreter_verifier_agreement": "agree",
                "likely_effect": "read",
                "likely_state_effect": "none",
            }
        )
    plans, diagnostics = plan_id_lookup_calls(
        {"resources": resources, "interpretations": interpretations},
        {"orders": {f"ORD-{index:02d}": {} for index in range(20)}},
    )

    assert len(plans) == 11
    assert [plan["tool_name"] for plan in plans] == (
        ["lookup_0"] * 4 + ["lookup_1"] * 4 + ["lookup_2"] * 3
    )
    assert sum(item["code"] == "id_lookup_operation_cap" for item in diagnostics) == 2
    assert any(item["code"] == "id_lookup_total_cap" for item in diagnostics)


@pytest.mark.parametrize("state", [_OLD_ID_STATE, _EXTENDED_ID_STATE])
def test_main_captures_id_reads_without_a_text_search(
    monkeypatch,
    tmp_path: Path,
    state: dict[str, Any],
):
    output_path = _patch_main_inputs(
        monkeypatch,
        tmp_path,
        planner_result={"queries": []},
        include_search=False,
        profile=_id_profile_document(),
        state=state,
    )

    capture_runtime_context.main()

    observation = json.loads(
        (output_path / "observation.json").read_text(encoding="utf-8")
    )
    calls = [
        (item["tool_name"], item["arguments"])
        for item in observation["read_observations"]
    ]
    if state is _OLD_ID_STATE:
        assert calls == [("get_education", {"patient_id": "PAT-104"})]
    else:
        assert calls == [
            ("get_education", {"patient_id": "PAT-104"}),
            ("get_referral", {"referral_id": "REF-104"}),
        ]
    assert observation["read_observation_input"]["id_lookup_plan"]["status"] == "ready"
    assert any(
        item["code"] == "text_search_unavailable"
        for item in observation["read_observation_diagnostics"]
    )
