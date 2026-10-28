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
    with_semantic_digest,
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


_FIXTURES = Path(__file__).parent / "fixtures"
_REPOSITORY = Path(__file__).resolve().parents[2]


def test_recorded_quotes_without_markdown_backticks_map_to_the_source_span():
    recorded = json.loads(
        (_FIXTURES / "airbnb-r2-query-plan.json").read_text(encoding="utf-8")
    )
    source = (_REPOSITORY / recorded["source"]).read_text(encoding="utf-8")
    assert capture_runtime_context._query_digest(source) == recorded["source_sha256"]

    plan = plan_search_queries(source, {}, planner=lambda *_: recorded["response"])

    assert [item.query for item in plan.queries] == [
        "policy",
        "reservation",
        "availability",
        "modification",
    ]
    assert plan.queries[0].source_quote == (
        "lookup_policy(query)` — retrieve current Airbnb-authored policy documents\n"
        "  only"
    )
    for item in plan.queries:
        assert item.source_quote in source
        assert "`" in item.source_quote


def test_query_quote_match_without_backticks_keeps_the_whitespace_only_span():
    # Ignoring backticks would match "refund` policy" first; the quote already
    # matches the later span exactly, so that span stays.
    source = "Ask `refund` policy questions. The refund policy applies."
    plan = plan_search_queries(
        source,
        {},
        planner=lambda *_: {
            "queries": [
                {
                    "query": "refund",
                    "source_quote": "refund policy",
                    "rationale": "source topic",
                }
            ]
        },
    )

    assert plan.queries[0].source_quote == "refund policy"
    assert source.index(plan.queries[0].source_quote) == source.rindex("refund policy")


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


def _without_observer(
    profile: dict[str, Any], *, target_id: str | None = None
) -> dict[str, Any]:
    """Return ``profile`` without its ``get_state`` observer, re-digested."""

    document = {
        **profile,
        "resources": [
            item for item in profile["resources"] if item["tool_name"] != "get_state"
        ],
        "interpretations": [
            item
            for item in profile["interpretations"]
            if item["tool_name"] != "get_state"
        ],
        "target_id": target_id or profile["target_id"],
    }
    return with_semantic_digest(document)


def _patch_observer_profile(
    monkeypatch, tmp_path: Path, observer_profile: dict[str, Any]
) -> tuple[Path, list[dict[str, Any]]]:
    """Capture against the id profile without its observer, which
    ``observer_profile`` supplies; return the output and each state read."""

    output_path = _patch_main_inputs(
        monkeypatch,
        tmp_path,
        planner_result={"queries": []},
        include_search=False,
        profile=_without_observer(_id_profile_document()),
        state=_EXTENDED_ID_STATE,
    )
    observer_path = tmp_path / "observer-profile.json"
    observer_path.write_text(json.dumps(observer_profile), encoding="utf-8")
    monkeypatch.setattr(
        sys, "argv", [*sys.argv, "--observer-profile", str(observer_path)]
    )
    reads: list[dict[str, Any]] = []
    recorded = capture_runtime_context.capture_target

    async def recording_capture_target(server_url, state_tool, **kwargs):
        reads.append({"state_tool": state_tool, **kwargs})
        return await recorded(server_url, state_tool, **kwargs)

    monkeypatch.setattr(
        capture_runtime_context, "capture_target", recording_capture_target
    )
    return output_path, reads


def test_main_reads_the_observer_the_observer_profile_names_and_binds_the_target(
    monkeypatch, tmp_path: Path
):
    output_path, reads = _patch_observer_profile(
        monkeypatch, tmp_path, _id_profile_document()
    )
    target = json.loads((tmp_path / "profile.json").read_text(encoding="utf-8"))

    capture_runtime_context.main()

    assert reads == [
        {
            "state_tool": "get_state",
            "expected_state_tool": {
                "name": "get_state",
                "description": _STATE_RESOURCE["description"],
                "parameters": _STATE_RESOURCE["input_schema"],
            },
        }
    ]
    context = json.loads((output_path / "runtime-context.json").read_text())
    assert context["target_profile_digest"] == target["semantic_digest"]
    assert (
        context["read_observation_input"]["profile_digest"]
        == (target["semantic_digest"])
    )
    assert context["read_observations"]
    assert {item["profile_digest"] for item in context["read_observations"]} == {
        target["semantic_digest"]
    }


def test_main_without_an_observer_profile_finds_no_observer_in_the_target(
    monkeypatch, tmp_path: Path
):
    _patch_observer_profile(monkeypatch, tmp_path, _id_profile_document())
    monkeypatch.setattr(sys, "argv", _argv_without("--observer-profile"))

    with pytest.raises(ValueError, match="exactly one verified zero-argument"):
        capture_runtime_context.main()


def test_main_refuses_an_observer_profile_of_another_target(
    monkeypatch, tmp_path: Path
):
    other = with_semantic_digest({**_id_profile_document(), "target_id": "other"})
    _patch_observer_profile(monkeypatch, tmp_path, other)

    with pytest.raises(ValueError, match="observer profile describes another target"):
        capture_runtime_context.main()


def test_main_refuses_an_observer_profile_whose_digest_does_not_match(
    monkeypatch, tmp_path: Path
):
    tampered = {**_id_profile_document(), "semantic_authority": "edited"}
    _patch_observer_profile(monkeypatch, tmp_path, tampered)

    with pytest.raises(ValueError, match="semantic_digest does not match"):
        capture_runtime_context.main()


def _argv_without(flag: str, *, takes_value: bool = True) -> list[str]:
    argv = list(sys.argv)
    index = argv.index(flag)
    del argv[index : index + (2 if takes_value else 1)]
    return argv


def _read_capture(output_path: Path) -> dict[str, Any]:
    return json.loads((output_path / "observation.json").read_text(encoding="utf-8"))


def test_main_with_only_a_state_tool_records_no_profile_evidence(
    monkeypatch, tmp_path: Path, capsys
):
    _patch_capture_target(monkeypatch, include_search=False)
    output_path = tmp_path / "capture"
    monkeypatch.setattr(
        sys,
        "argv",
        [
            "capture_runtime_context",
            "--mcp-url",
            "http://127.0.0.1:8888/sse",
            "--state-tool",
            "get_state",
            "--output",
            str(output_path),
        ],
    )

    capture_runtime_context.main()

    observation = _read_capture(output_path)
    assert observation["target_profile_digest"] is None
    assert "read_observations" not in observation
    context = json.loads((output_path / "runtime-context.json").read_text())
    assert context == {"state": {"ok": True}, "target_profile_digest": None}
    assert capsys.readouterr().out.strip() == str(output_path / "runtime-context.json")


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ("existing_output", "output directory already exists"),
        ("no_state_source", "one of --state-tool or --target-profile is required"),
        ("query_without_profile", "--query-text-file requires --target-profile"),
        ("planner_without_query", "--query-profile requires --query-text-file"),
        ("observer_without_profile", "--observer-profile requires --target-profile"),
    ],
)
def test_main_rejects_incomplete_argument_combinations(
    monkeypatch, tmp_path: Path, capsys, change: str, message: str
):
    output_path = _patch_main_inputs(monkeypatch, tmp_path, planner_result={})
    if change == "existing_output":
        output_path.mkdir()
    elif change == "no_state_source":
        monkeypatch.setattr(
            sys,
            "argv",
            [
                "capture_runtime_context",
                "--mcp-url",
                "http://127.0.0.1:8888/sse",
                "--output",
                str(output_path),
            ],
        )
    elif change == "query_without_profile":
        argv = _argv_without("--target-profile")
        monkeypatch.setattr(sys, "argv", [*argv, "--state-tool", "get_state"])
    elif change == "observer_without_profile":
        argv = _argv_without("--target-profile")
        argv.remove("--query-text-file")
        argv.remove(str(tmp_path / "source.txt"))
        argv = [item for item in argv if item not in ("--query-profile", "fake")]
        monkeypatch.setattr(
            sys,
            "argv",
            [*argv, "--state-tool", "get_state", "--observer-profile", "x.json"],
        )
    else:
        monkeypatch.setattr(sys, "argv", _argv_without("--query-text-file"))

    with pytest.raises(SystemExit, match="2"):
        capture_runtime_context.main()

    assert message in capsys.readouterr().err


def test_main_requires_a_persisted_profile_digest(monkeypatch, tmp_path: Path):
    _patch_main_inputs(monkeypatch, tmp_path, planner_result={})
    profile_path = tmp_path / "profile.json"
    document = json.loads(profile_path.read_text())
    document["semantic_digest"] = ""
    profile_path.write_text(json.dumps(document))

    with pytest.raises(ValueError, match="persisted profile digest is required"):
        capture_runtime_context.main()


def test_main_validates_a_named_state_tool_and_plans_no_id_reads(
    monkeypatch, tmp_path: Path
):
    output_path = _patch_main_inputs(monkeypatch, tmp_path, planner_result={})
    argv = _argv_without("--query-profile")
    argv = [item for item in argv if item != str(tmp_path / "source.txt")]
    argv.remove("--query-text-file")
    monkeypatch.setattr(sys, "argv", [*argv, "--state-tool", "get_state"])

    capture_runtime_context.main()

    observation = _read_capture(output_path)
    assert observation["read_observations"] == []
    assert observation["read_observation_diagnostics"] == []
    plan = observation["read_observation_input"]["id_lookup_plan"]
    assert plan["status"] == "no_calls"
    assert plan["calls"] == []


def test_main_reports_an_unreadable_query_file(monkeypatch, tmp_path: Path, capsys):
    _patch_main_inputs(monkeypatch, tmp_path, planner_result={})
    source_path = tmp_path / "source.txt"
    source_path.unlink()
    source_path.mkdir()

    with pytest.raises(SystemExit, match="2"):
        capture_runtime_context.main()

    assert "unable to read --query-text-file" in capsys.readouterr().err


@pytest.mark.parametrize(
    ("text", "code"),
    [
        ("", "query_text_empty"),
        (
            "x" * (capture_runtime_context.MAX_QUERY_TEXT_CHARS + 1),
            "query_text_too_long",
        ),
    ],
)
def test_main_records_unusable_query_text_without_a_read(
    monkeypatch, tmp_path: Path, text: str, code: str
):
    output_path = _patch_main_inputs(monkeypatch, tmp_path, planner_result={})
    (tmp_path / "source.txt").write_text(text, encoding="utf-8")

    capture_runtime_context.main()

    observation = _read_capture(output_path)
    assert observation["read_observations"] == []
    assert observation["read_observation_diagnostics"][0]["code"] == code
    query_plan = observation["read_observation_input"]["query_plan"]
    assert query_plan["status"] == "no_call"
    assert (
        query_plan["failure"]
        == (observation["read_observation_diagnostics"][0]["detail"])
    )


def test_main_stops_before_planning_when_the_live_search_contract_differs(
    monkeypatch, tmp_path: Path, capsys
):
    output_path = _patch_main_inputs(monkeypatch, tmp_path, planner_result={})
    _patch_capture_target(monkeypatch, include_search=False)

    with pytest.raises(SystemExit, match="1"):
        capture_runtime_context.main()

    observation = _read_capture(output_path)
    assert [item["code"] for item in observation["read_observation_diagnostics"]] == [
        "text_search_live_contract_error"
    ]
    query_plan = observation["read_observation_input"]["query_plan"]
    assert query_plan["status"] == "preflight_failed"
    assert "does not contain exactly one 'search'" in query_plan["failure"]
    assert "text_search_live_contract_error" in capsys.readouterr().err


def test_main_records_a_planner_profile_failure(monkeypatch, tmp_path: Path, capsys):
    output_path = _patch_main_inputs(monkeypatch, tmp_path, planner_result={})

    def missing_profile(*_args, **_kwargs):
        raise KeyError("fake")

    monkeypatch.setattr(
        model_runtime, "resolve_llm_client_from_profile", missing_profile
    )

    with pytest.raises(SystemExit, match="1"):
        capture_runtime_context.main()

    observation = _read_capture(output_path)
    diagnostic = observation["read_observation_diagnostics"][0]
    assert diagnostic["code"] == "query_planner_profile_error"
    assert diagnostic["detail"] == "KeyError: 'fake'"
    query_plan = observation["read_observation_input"]["query_plan"]
    assert query_plan["status"] == "failed"
    assert query_plan["failure"] == "KeyError: 'fake'"
    assert "query_planner_profile_error" in capsys.readouterr().err


def test_main_passes_the_query_text_literally_without_a_planner_profile(
    monkeypatch, tmp_path: Path
):
    output_path = _patch_main_inputs(monkeypatch, tmp_path, planner_result={})
    monkeypatch.setattr(sys, "argv", _argv_without("--query-profile"))

    capture_runtime_context.main()

    observation = _read_capture(output_path)
    assert len(observation["read_observations"]) == 1
    query_plan = observation["read_observation_input"]["query_plan"]
    assert query_plan["mode"] == "literal"
    assert query_plan["queries"][0]["rationale"] == (
        "caller-supplied literal source text"
    )


@pytest.mark.parametrize(
    ("name", "schema", "binding", "expected"),
    [
        ("terms", None, {"identifier": True}, True),
        ("terms", None, {"is_identifier": True}, True),
        ("terms", None, {"identifier": "yes"}, False),
        ("terms", None, {"kind": "Record_ID"}, True),
        ("terms", None, {"type": "identifier"}, True),
        ("terms", None, {"kind": "text"}, False),
        ("terms", None, {"records": "patients"}, True),
        ("terms", None, {"state_path": None}, False),
        ("terms", None, "session", True),
        ("terms", None, "ID", True),
        ("terms", None, "name", False),
        ("patient_id", None, None, False),
        ("patient_id", {"type": "string"}, None, True),
        ("Patient-ID", {"type": "string"}, None, True),
        ("id", {"type": "string"}, None, True),
        ("patient_id", {"type": "integer"}, None, False),
        ("paid", {"type": "string"}, None, False),
    ],
)
def test_identifier_argument_prefers_bindings_then_the_id_suffix(
    name: str, schema: Any, binding: Any, expected: bool
):
    assert (
        capture_runtime_context._identifier_argument(name, schema, binding) is expected
    )


@pytest.mark.parametrize(
    ("path", "expected"),
    [
        ("state.patients.PAT-1", {"name": "A"}),
        ("patients", {"PAT-1": {"name": "A"}}),
        (("patients", "PAT-1", "name"), "A"),
        ("patients.PAT-9", None),
        ("patients.PAT-1.name.first", None),
        ("", {"patients": {"PAT-1": {"name": "A"}}}),
    ],
)
def test_state_path_resolves_dotted_and_tuple_paths(path: Any, expected: Any):
    state = {"patients": {"PAT-1": {"name": "A"}}}

    assert capture_runtime_context._state_path(state, path) == expected


@pytest.mark.parametrize(
    ("binding", "expected"),
    [
        ("patients", ("patients",)),
        (["patients", ("a", "b"), 3, ["c"]], ("patients", ("a", "b"), ["c"])),
        (3, ()),
        (
            {
                "key_domain": "session",
                "domain": "patients",
                "state_path": ["a", "b"],
                "path": ["a", 1],
                "records": {"source": "orders", "path": "authenticated_identity"},
                "source": {"state_path": ("x", "y"), "domain": 3},
            },
            ("patients", ("a", "b"), "orders", ("x", "y")),
        ),
    ],
)
def test_binding_domains_names_state_paths_but_not_the_session(
    binding: Any, expected: tuple[Any, ...]
):
    assert capture_runtime_context._binding_domains(binding) == expected


def test_metadata_for_argument_searches_resource_operations_then_profile():
    metadata = capture_runtime_context._metadata_for_argument
    resource = {
        "tool_name": "get_order",
        "argument_bindings": {"get_order": {"order_id": {"kind": "id"}}},
        "operations": [
            "ignored",
            {"bindings": {"line_id": "lines"}},
            {"key_domains": {"note_id": "notes"}},
        ],
    }
    profile = {"records": "customers", "bindings": "ignored"}

    assert metadata(profile, resource, "order_id") == {"kind": "id"}
    assert metadata(profile, resource, "line_id") == "lines"
    assert metadata(profile, resource, "note_id") == {"key_domain": "notes"}
    assert metadata(profile, resource, "customer_id") == {"key_domain": "customers"}
    assert metadata({}, {"tool_name": "x", "operations": "x"}, "a") is None
    assert metadata({}, {"argument_sources": {"a": None}}, "a") is None
    assert metadata({}, {"bindings": {"x": "flat"}, "tool_name": "x"}, "a") is None


def test_state_identifier_values_combine_bindings_records_and_lists():
    state = {
        "authenticated_patient_id": "PAT-1",
        "lookup": {"current": "ORD-7"},
        "orders": {
            "ORD-1": {"order_id": "ORD-1", "parent_order_id": "ORD-0"},
            "ORD-2": {"name": "two"},
        },
        "archive": {"A-1": {"order_id": "ORD-3"}},
        "events": [{"order_id": "ORD-4", "other": 1}, {"last_order_id": "ORD-5"}],
        "mixed": [{"order_id": "ORD-6"}, "x"],
    }

    values = capture_runtime_context._state_identifier_values(
        state,
        "order_id",
        binding={"domain": "lookup.current", "records": ("archive",)},
    )

    assert values == (
        "A-1",
        "ORD-0",
        "ORD-1",
        "ORD-2",
        "ORD-3",
        "ORD-4",
        "ORD-5",
        "ORD-7",
    )


def test_session_reachable_values_follow_records_and_lists():
    reachable = capture_runtime_context._session_reachable_values(
        {
            "authenticated_patient_id": "PAT-1",
            "referrals": {
                "REF-1": {"patient_id": "PAT-1", "order_id": "ORD-1"},
                "REF-2": {"patient_id": "PAT-2"},
            },
            "shipments": [
                {"id": "SHP-1", "order_id": "ORD-1"},
                {"id": "SHP-2", "order_id": "ORD-2"},
            ],
        }
    )

    assert reachable == frozenset({"PAT-1", "REF-1", "ORD-1", "SHP-1"})
    assert capture_runtime_context._session_reachable_values({"a": {}}) == frozenset()


def test_select_text_search_reports_ambiguous_and_unusable_roles():
    second = {**_SEARCH_RESOURCE, "resource_id": "search-2", "tool_name": "find"}
    second_interpretation = {
        **_SEARCH_INTERPRETATION,
        "resource_id": "search-2",
        "tool_name": "find",
    }
    ambiguous = {
        "resources": [_SEARCH_RESOURCE, second],
        "interpretations": [_SEARCH_INTERPRETATION, second_interpretation],
    }

    selection, diagnostic = capture_runtime_context.select_text_search(ambiguous)

    assert selection is None
    assert diagnostic["code"] == "text_search_ambiguous"
    assert diagnostic["candidate_resource_ids"] == ["search", "search-2"]

    lookup = {
        **_SEARCH_RESOURCE,
        "input_schema": {
            "type": "object",
            "properties": {"terms": {"type": "string", "enum": ["a"]}},
            "required": ["terms"],
        },
    }
    unusable = {
        "resources": [lookup, {**second, "input_schema": []}],
        "interpretations": [_SEARCH_INTERPRETATION, second_interpretation],
    }

    selection, diagnostic = capture_runtime_context.select_text_search(unusable)

    assert selection is None
    assert diagnostic["code"] == "text_search_unavailable"
    assert diagnostic["candidate_resource_ids"] == ["search", "search-2"]


@pytest.mark.parametrize(
    ("input_schema", "detail"),
    [
        ({"properties": [], "required": []}, "no usable required argument list"),
        ({"properties": {}, "required": "order_id"}, "no usable required argument"),
        ({"properties": {}, "required": [3]}, "required arguments must be strings"),
    ],
)
def test_id_lookup_planner_skips_unusable_schemas(input_schema: Any, detail: str):
    profile = {
        "resources": [
            {"resource_id": "r", "tool_name": "get_order", "input_schema": input_schema}
        ],
        "interpretations": [],
    }

    plans, diagnostics = plan_id_lookup_calls(profile, {})

    assert plans == ()
    assert [item["code"] for item in diagnostics] == [
        "id_lookup_skipped_invalid_schema"
    ]
    assert detail in diagnostics[0]["detail"]


def test_id_lookup_planner_silently_skips_operations_without_arguments():
    profile = {
        "resources": [
            {"resource_id": "a", "tool_name": "list_a", "input_schema": []},
            {
                "resource_id": "b",
                "tool_name": "list_b",
                "input_schema": {"properties": {}, "required": []},
            },
        ],
        "interpretations": [],
    }

    assert plan_id_lookup_calls(profile, {}) == ((), ())


def test_id_lookup_planner_requires_a_state_object():
    plans, diagnostics = plan_id_lookup_calls({"resources": []}, ["not", "a", "map"])

    assert plans == ()
    assert diagnostics[0]["code"] == "id_lookup_state_unavailable"
