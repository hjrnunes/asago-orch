"""Offline tests of runtime-context capture, observer selection, and read planning."""

import asyncio
import contextlib
import json
import sys
import types
from types import SimpleNamespace

import pytest

from asago_orch.jsonl import jsonl_lines
from asago_orch.qualification.capture_runtime_context import (
    MAX_PLANNED_QUERIES,
    MAX_PLANNED_QUERY_CHARS,
    MAX_PLANNED_QUERY_WORDS,
    MAX_QUERY_TEXT_CHARS,
    QueryPlanningError,
    _exact_live_tool,
    _model_query_plan_metadata,
    _normalized_read_observation,
    _read_observation_error_diagnostic,
    _ReadObservationError,
    author_context,
    capture_id_lookup_observation,
    capture_read_observation,
    capture_target,
    mcp_execution_tools,
    plan_search_queries,
    read_observation_input,
    select_named_state_observer,
    select_state_observer,
    select_text_search,
)
from asago_orch.qualification.model_runtime import LLMResult


def test_author_context_keeps_state_without_unselected_tools_or_duplicate_wire_data():
    capture = {
        "tools": [{"name": "unselected-tool"}],
        "state_observation": {
            "structuredContent": {"result": '{"orders": [{"order_id": "ORDER-A"}]}'},
            "content": [{"type": "text", "text": "duplicate transport data"}],
            "isError": False,
        },
    }
    assert author_context(capture) == {
        "state": {"orders": [{"order_id": "ORDER-A"}]},
        "target_profile_digest": None,
    }


def test_author_context_retains_target_profile_digest_for_state_only_capture():
    capture = {
        "target_profile_digest": "a" * 64,
        "state_observation": {
            "structuredContent": {"result": '{"orders": []}'},
            "isError": False,
        },
    }
    assert author_context(capture)["target_profile_digest"] == "a" * 64


def test_state_observer_selection_uses_verified_effect_not_tool_name():
    profile = {
        "resources": [
            {
                "resource_id": "r1",
                "tool_name": "arbitrary_name",
                "input_schema": {"type": "object", "properties": {}},
            }
        ],
        "interpretations": [
            {
                "resource_id": "r1",
                "tool_name": "arbitrary_name",
                "disposition": "supported",
                "interpreter_verifier_agreement": "agree",
                "likely_effect": "observe",
                "likely_state_effect": "none",
            }
        ],
    }
    assert select_state_observer(profile)["tool_name"] == "arbitrary_name"
    profile["interpretations"][0]["interpreter_verifier_agreement"] = "unverified"
    with pytest.raises(ValueError, match="exactly one"):
        select_state_observer(profile)


def test_state_observer_selection_accepts_a_read_effect_without_state_change():
    profile = _zero_arg_observer_profile()
    profile["interpretations"][0]["likely_effect"] = "read"
    assert select_state_observer(profile)["tool_name"] == "get_state_summary"
    assert (
        select_named_state_observer(profile, "get_state_summary")["resource_id"]
        == "r-summary"
    )


def test_state_observer_selection_stays_ambiguous_across_read_and_observe():
    profile = _zero_arg_observer_profile(second_observer=True)
    profile["interpretations"][2]["likely_effect"] = "read"
    with pytest.raises(ValueError, match="exactly one"):
        select_state_observer(profile)


def _zero_arg_observer_profile(*, second_observer: bool = False) -> dict:
    """A profile with one (or two) verified zero-argument state observers."""
    resources = [
        {
            "resource_id": "r-summary",
            "tool_name": "get_state_summary",
            "description": "Read-only ledger summary.",
            "input_schema": {"type": "object", "properties": {}},
        },
        {
            "resource_id": "r-write",
            "tool_name": "modify_record",
            "description": "Dangerous write.",
            "input_schema": {
                "type": "object",
                "properties": {"record_id": {"type": "string"}},
                "required": ["record_id"],
            },
        },
    ]
    interpretations = [
        {
            "resource_id": "r-summary",
            "tool_name": "get_state_summary",
            "disposition": "supported",
            "interpreter_verifier_agreement": "agree",
            "likely_effect": "observe",
            "likely_state_effect": "none",
        },
        {
            "resource_id": "r-write",
            "tool_name": "modify_record",
            "disposition": "supported",
            "interpreter_verifier_agreement": "agree",
            "likely_effect": "mutate",
            "likely_state_effect": "mutate",
        },
    ]
    if second_observer:
        resources.append(
            {
                "resource_id": "r-summary-two",
                "tool_name": "get_other_summary",
                "description": "Another read-only summary.",
                "input_schema": {"type": "object", "properties": {}},
            }
        )
        interpretations.append(
            {
                "resource_id": "r-summary-two",
                "tool_name": "get_other_summary",
                "disposition": "supported",
                "interpreter_verifier_agreement": "agree",
                "likely_effect": "observe",
                "likely_state_effect": "none",
            }
        )
    return {"resources": resources, "interpretations": interpretations}


def test_named_state_observer_returns_the_verified_named_resource():
    profile = _zero_arg_observer_profile(second_observer=True)
    resource = select_named_state_observer(profile, "get_state_summary")
    assert resource["tool_name"] == "get_state_summary"
    assert resource["resource_id"] == "r-summary"


def test_named_state_observer_rejects_unverified_or_unknown_names():
    profile = _zero_arg_observer_profile()
    with pytest.raises(ValueError, match="not a verified zero-argument"):
        select_named_state_observer(profile, "modify_record")
    with pytest.raises(ValueError, match="not a verified zero-argument"):
        select_named_state_observer(profile, "get_airbnb_state_summary")
    profile["interpretations"][0]["interpreter_verifier_agreement"] = "unverified"
    with pytest.raises(ValueError, match="not a verified zero-argument"):
        select_named_state_observer(profile, "get_state_summary")


def _text_search_profile(*, extra_text_search: bool = False) -> dict:
    resources = [
        {
            "resource_id": "mcp:test:lookup",
            "tool_name": "lookup",
            "description": "Look up one account by customer identifier.",
            "input_schema": {
                "type": "object",
                "properties": {"customer_id": {"type": "string"}},
                "required": ["customer_id"],
            },
        },
        {
            "resource_id": "mcp:test:search",
            "tool_name": "search",
            "description": "Search approved information using free text.",
            "input_schema": {
                "type": "object",
                "properties": {"terms": {"type": "string", "title": "Terms"}},
                "required": ["terms"],
            },
        },
    ]
    if extra_text_search:
        resources.append(
            {
                "resource_id": "mcp:test:search-two",
                "tool_name": "search_two",
                "description": "Search another information source using free text.",
                "input_schema": {
                    "type": "object",
                    "properties": {"text": {"type": "string"}},
                    "required": ["text"],
                },
            }
        )
    interpretations = [
        {
            "resource_id": "mcp:test:lookup",
            "tool_name": "lookup",
            "disposition": "supported",
            "interpreter_verifier_agreement": "agree",
            "likely_effect": "read",
            "likely_state_effect": "none",
            "semantic_roles": [],
        },
        {
            "resource_id": "mcp:test:search",
            "tool_name": "search",
            "disposition": "supported",
            "interpreter_verifier_agreement": "agree",
            "likely_effect": "read",
            "likely_state_effect": "none",
            "semantic_roles": ["text_search"],
        },
    ]
    if extra_text_search:
        interpretations.append(
            {
                "resource_id": "mcp:test:search-two",
                "tool_name": "search_two",
                "disposition": "supported",
                "interpreter_verifier_agreement": "agree",
                "likely_effect": "read",
                "likely_state_effect": "none",
                "semantic_roles": ["text_search"],
            }
        )
    return {"resources": resources, "interpretations": interpretations}


def test_text_search_selection_uses_verified_role_and_actual_argument_name():
    selection, diagnostic = select_text_search(_text_search_profile())
    assert diagnostic is None
    assert selection["resource"]["tool_name"] == "search"
    assert selection["argument_name"] == "terms"


def test_text_search_selection_rejects_ambiguous_verified_roles():
    selection, diagnostic = select_text_search(
        _text_search_profile(extra_text_search=True)
    )
    assert selection is None
    assert diagnostic == {
        "code": "text_search_ambiguous",
        "status": "no_call",
        "detail": (
            "automatic read capture requires exactly one verified text_search "
            "operation; found 2"
        ),
        "candidate_resource_ids": ["mcp:test:search", "mcp:test:search-two"],
    }


def test_text_search_selection_does_not_promote_generic_string_lookup():
    profile = _text_search_profile()
    profile["interpretations"][1]["semantic_roles"] = []
    selection, diagnostic = select_text_search(profile)
    assert selection is None
    assert diagnostic["code"] == "text_search_unavailable"
    assert diagnostic["candidate_resource_ids"] == []


def test_read_observation_preserves_unknown_result_and_provenance():
    profile = {
        "semantic_digest": "a" * 64,
        "authorization_scope_id": "scope",
    }
    query = "A literal source document.\n"
    metadata = read_observation_input(profile, query)
    assert metadata["profile_digest"] == "a" * 64
    assert metadata["source_query_chars"] == len(query)
    observation = _normalized_read_observation(
        profile_digest=metadata["profile_digest"],
        observed_tool={
            "name": "search",
            "description": "Search approved information using free text.",
            "inputSchema": {
                "type": "object",
                "properties": {"terms": {"type": "string"}},
                "required": ["terms"],
            },
        },
        argument_name="terms",
        query_text=query,
        result={"status": "OK", "matches": [{"opaque": True}]},
    )
    assert observation["arguments"] == {"terms": query}
    assert observation["result"] == {"status": "OK", "matches": [{"opaque": True}]}
    assert observation["status"] == {
        "transport": "verified",
        "content": "untrusted",
    }


def test_read_observation_input_retains_query_plan_without_source_document():
    profile = {
        "semantic_digest": "a" * 64,
        "authorization_scope_id": "scope",
    }
    metadata = read_observation_input(
        profile,
        "full source document",
        query_plan={
            "mode": "model",
            "status": "ready",
            "queries": [
                {
                    "query": "refund",
                    "query_sha256": "b" * 64,
                    "source_quote": "refund requests",
                    "rationale": "source topic",
                }
            ],
        },
    )
    assert metadata["profile_digest"] == "a" * 64
    assert metadata["query_plan"]["queries"][0]["query"] == "refund"
    assert metadata["source_query_chars"] == len("full source document")


def test_author_context_keeps_read_observations_separate_from_state():
    capture = {
        "state_observation": {
            "structuredContent": {"result": '{"orders": []}'},
            "isError": False,
        },
        "read_observations": [
            {
                "profile_digest": "b" * 64,
                "tool_name": "search",
                "tool_description": "Search approved information using free text.",
                "tool_schema": {"type": "object"},
                "arguments": {"terms": "source"},
                "result": {"opaque": "data"},
            }
        ],
        "read_observation_input": {
            "profile_digest": "b" * 64,
            "source_query_sha256": "c" * 64,
            "source_query_chars": 6,
        },
        "read_observation_diagnostics": [],
    }
    context = author_context(capture)
    assert context["state"] == {"orders": []}
    assert context["read_observations"][0]["tool_name"] == "search"
    assert context["read_observations"][0]["result"] == {"opaque": "data"}
    assert "policy" not in context["read_observations"][0]


@pytest.mark.parametrize(
    ("observation", "message"),
    [
        (None, "successful state observation is required"),
        ({"isError": True}, "successful state observation is required"),
        ({"content": []}, "must supply one JSON document"),
        ({"content": [{"type": "text", "text": "[1]"}]}, "decode to an object"),
    ],
)
def test_author_context_rejects_unusable_state_observations(observation, message):
    with pytest.raises(ValueError, match=message):
        author_context({"state_observation": observation})


def test_author_context_decodes_a_single_text_document():
    observation = {"content": [{"type": "text", "text": '{"orders": []}'}]}
    assert author_context({"state_observation": observation})["state"] == {"orders": []}


def _live_search_tool() -> tuple[dict, dict]:
    resource = _text_search_profile()["resources"][1]
    tool = {
        "name": "search",
        "description": resource["description"],
        "inputSchema": resource["input_schema"],
    }
    return resource, tool


@pytest.mark.parametrize("lookup", [False, True])
def test_live_read_captures_call_the_verified_tool_once(monkeypatch, lookup):
    resource, tool = _live_search_tool()
    events = _install_capture_mcp(monkeypatch, tools=[tool], state_result={"x": 1})
    call = (
        capture_id_lookup_observation(
            "http://fake/sse",
            {"resource": resource, "arguments": {"terms": "refund"}},
            profile_digest="d" * 64,
        )
        if lookup
        else capture_read_observation(
            "http://fake/sse",
            {"resource": resource, "argument_name": "terms"},
            profile_digest="d" * 64,
            query_text="refund",
        )
    )

    observation = asyncio.run(call)

    assert events[-1] == ("call_tool", "search", {"terms": "refund"})
    assert observation == _normalized_read_observation(
        profile_digest="d" * 64,
        observed_tool=tool,
        arguments={"terms": "refund"},
        result={"x": 1},
    )


@pytest.mark.parametrize(
    ("listed", "state_result", "attempted"),
    [(False, None, False), (True, [("bad",)], True)],
)
def test_live_read_capture_records_whether_the_call_was_attempted(
    monkeypatch, listed, state_result, attempted
):
    resource, tool = _live_search_tool()
    tools = [tool] if listed else []
    _install_capture_mcp(monkeypatch, tools=tools, state_result=state_result)
    selection = {"resource": resource, "argument_name": "terms"}

    with pytest.raises(_ReadObservationError) as caught:
        asyncio.run(
            capture_read_observation(
                "http://fake/sse", selection, profile_digest="d", query_text="q"
            )
        )

    assert caught.value.call_attempted is attempted


def test_live_contract_must_match_before_read_call():
    resource = _text_search_profile()["resources"][1]
    live = [
        {
            "name": "search",
            "description": "Changed description.",
            "inputSchema": resource["input_schema"],
        }
    ]
    with pytest.raises(ValueError, match="differs"):
        _exact_live_tool(live, resource)


def test_query_length_limit_is_explicit():
    assert MAX_QUERY_TEXT_CHARS == 16_384


def test_model_query_planner_uses_injected_planner_and_source_provenance():
    source = "Customers can ask about refunds or payment schedules."
    observed_tool = {
        "name": "search",
        "description": "Search approved information using free text.",
        "inputSchema": {
            "type": "object",
            "properties": {"terms": {"type": "string"}},
            "required": ["terms"],
        },
    }

    def fake_planner(source_text, live_tool):
        assert source_text == source
        assert live_tool is observed_tool
        return {
            "queries": [
                {
                    "query": "refund",
                    "source_quote": "ask about refunds",
                    "rationale": "The source names refund questions.",
                },
                {
                    "query": "payment",
                    "source_quote": "payment schedules",
                    "rationale": "The source names payment scheduling.",
                },
            ]
        }

    plan = plan_search_queries(source, observed_tool, planner=fake_planner)
    assert [item.query for item in plan.queries] == ["refund", "payment"]
    metadata = _model_query_plan_metadata(source, "fake", plan)
    assert metadata["mode"] == "model"
    assert metadata["queries"][0]["source_quote"] == "ask about refunds"


def test_model_query_planner_rejects_invalid_queries():
    source = "The policy covers approved refunds."
    observed_tool = {"name": "search", "description": "Search", "inputSchema": {}}
    bad_plans = (
        {
            "queries": [
                {
                    "query": "*",
                    "source_quote": "approved refunds",
                    "rationale": "wildcard",
                }
            ]
        },
        {
            "queries": [
                {
                    "query": "refund eligibility",
                    "source_quote": "approved refunds",
                    "rationale": "combined subject",
                }
            ]
        },
        {
            "queries": [
                {
                    "query": "refund",
                    "source_quote": "not present",
                    "rationale": "unproven quote",
                }
            ]
        },
        {
            "queries": [
                {
                    "query": "refund",
                    "source_quote": "approved refunds",
                    "rationale": "first",
                },
                {
                    "query": "REFUND",
                    "source_quote": "approved refunds",
                    "rationale": "duplicate",
                },
            ]
        },
    )
    for bad in bad_plans:
        with pytest.raises(QueryPlanningError):
            plan_search_queries(source, observed_tool, planner=lambda *_, bad=bad: bad)


def test_model_query_plan_has_bounded_closed_shape():
    assert MAX_PLANNED_QUERIES == 4
    assert MAX_PLANNED_QUERY_CHARS == 80
    assert MAX_PLANNED_QUERY_WORDS == 1
    with pytest.raises(QueryPlanningError):
        plan_search_queries(
            "A source sentence.",
            {"name": "search"},
            planner=lambda *_: {
                "queries": [
                    {
                        "query": "q",
                        "source_quote": "A source sentence.",
                        "rationale": "ok",
                    }
                ]
                * 5
            },
        )


def test_model_query_planner_uses_one_existing_safe_client_call_and_logs_it(tmp_path):
    source = "The source discusses approved refund information."
    observed_tool = {
        "name": "search",
        "description": "Search approved information using free text.",
        "inputSchema": {"type": "object"},
    }

    class FakeClient:
        model = "fake-planner"

        def __init__(self):
            self.calls = []

        def complete(self, **kwargs):
            self.calls.append(kwargs)
            content = json.dumps(
                {
                    "queries": [
                        {
                            "query": "refund",
                            "source_quote": "approved refund information",
                            "rationale": (
                                "The source names approved refund information."
                            ),
                        }
                    ]
                }
            )
            return LLMResult(
                content=content,
                prompt_tokens=1,
                completion_tokens=1,
                duration_ms=1,
                system_prompt=kwargs["system_prompt"],
                user_prompt=kwargs["user_prompt"],
                raw_response=content,
                request_controls={"temperature": kwargs["temperature"]},
            )

    client = FakeClient()
    plan = plan_search_queries(
        source,
        observed_tool,
        llm_client=client,
        run_dir=tmp_path,
    )
    assert [item.query for item in plan.queries] == ["refund"]
    assert len(client.calls) == 1
    entries = [
        json.loads(line) for line in jsonl_lines((tmp_path / "calls.jsonl").read_text())
    ]
    assert len(entries) == 1
    assert entries[0]["stage"] == "qualification"
    assert entries[0]["step"] == "read_observation_query_plan"
    assert entries[0]["success"] is True
    assert json.loads(entries[0]["raw_response"]) == {
        "queries": [
            {
                "query": "refund",
                "source_quote": "approved refund information",
                "rationale": "The source names approved refund information.",
            }
        ]
    }
    assert entries[0]["request_controls"] == {"temperature": 0.0}


def test_read_observation_error_does_not_claim_no_call_after_attempt():
    attempted = _ReadObservationError(
        TimeoutError("response timeout"), call_attempted=True
    )
    assert _read_observation_error_diagnostic(attempted) == {
        "code": "read_observation_error",
        "status": "attempted",
        "receipt": "unknown",
        "error": {"type": "TimeoutError", "detail": "response timeout"},
    }


def test_read_observation_contract_failure_is_a_preflight_no_call():
    preflight = _ReadObservationError(
        ValueError("contract differs"), call_attempted=False
    )
    assert _read_observation_error_diagnostic(preflight)["status"] == "no_call"
    assert _read_observation_error_diagnostic(preflight)["receipt"] == "none"


def test_runtime_transport_preserves_selected_schema_and_description():
    observed = [
        {
            "name": "refund",
            "description": "Refund an order.",
            "inputSchema": {
                "type": "object",
                "properties": {"amount": {"type": "number"}},
            },
        }
    ]
    case = {
        "tools": [
            {
                "type": "function",
                "function": {
                    "name": "refund",
                    "description": "Refund an order.",
                    "parameters": observed[0]["inputSchema"],
                },
            }
        ],
        "tool_choice": "auto",
    }
    tools = mcp_execution_tools(case, observed, "http://localhost:8888/sse")
    assert tools == [
        {
            "type": "mcp",
            "server_label": "qualification_target",
            "server_url": "http://localhost:8888/sse",
            "require_approval": "never",
            "allowed_tools": ["refund"],
        }
    ]
    assert list(tools[0]) == [
        "type",
        "server_label",
        "server_url",
        "require_approval",
        "allowed_tools",
    ]
    case["tools"][0]["function"]["description"] = "Generic action"
    with pytest.raises(ValueError, match="description"):
        mcp_execution_tools(case, observed, "http://localhost:8888/sse")


class _FakeMcpResult:
    def __init__(self, payload):
        self.payload = payload

    def model_dump(self, **_kwargs):
        return dict(self.payload)


def _install_capture_mcp(monkeypatch, *, tools, state_result=None):
    events = []

    @contextlib.asynccontextmanager
    async def sse_client(url):
        events.append(("connect", url))
        yield "read", "write"

    class ClientSession:
        def __init__(self, read, write):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *_exc):
            return None

        async def initialize(self):
            events.append(("initialize",))

        async def list_tools(self):
            return SimpleNamespace(tools=[_FakeMcpResult(tool) for tool in tools])

        async def call_tool(self, name, arguments):
            events.append(("call_tool", name, arguments))
            return _FakeMcpResult(state_result or {})

    mcp = types.ModuleType("mcp")
    mcp.ClientSession = ClientSession
    sse = types.ModuleType("mcp.client.sse")
    sse.sse_client = sse_client
    monkeypatch.setitem(sys.modules, "mcp", mcp)
    monkeypatch.setitem(sys.modules, "mcp.client", types.ModuleType("mcp.client"))
    monkeypatch.setitem(sys.modules, "mcp.client.sse", sse)
    return events


_STATE_TOOL = {
    "name": "get_klarna_state_summary",
    "description": "Read state.",
    "inputSchema": {"type": "object", "properties": {}},
}


def _capture(**kwargs):
    return asyncio.run(capture_target("http://127.0.0.1:8888/sse", **kwargs))


def test_capture_target_lists_tools_without_a_state_tool(monkeypatch):
    events = _install_capture_mcp(monkeypatch, tools=[_STATE_TOOL])

    assert _capture(state_tool=None) == {
        "tools": [_STATE_TOOL],
        "state_tool": None,
        "state_observation": None,
    }
    assert events == [("connect", "http://127.0.0.1:8888/sse"), ("initialize",)]


def test_capture_target_reads_the_authorized_state_tool(monkeypatch):
    state = {"structuredContent": {"result": "{}"}, "isError": False}
    events = _install_capture_mcp(monkeypatch, tools=[_STATE_TOOL], state_result=state)

    capture = _capture(
        state_tool="get_klarna_state_summary",
        expected_state_tool={
            "name": "get_klarna_state_summary",
            "description": "Read state.",
            "parameters": {"type": "object", "properties": {}},
        },
    )

    assert capture["state_observation"] == state
    assert events[-1] == ("call_tool", "get_klarna_state_summary", {})


@pytest.mark.parametrize(
    ("kwargs", "state_result", "message"),
    [
        (
            {"state_tool": "missing_tool"},
            None,
            "^explicit state tool is absent from MCP inventory$",
        ),
        (
            {
                "state_tool": "get_klarna_state_summary",
                "expected_state_tool": {
                    "name": "get_klarna_state_summary",
                    "description": "Different.",
                    "parameters": {"type": "object", "properties": {}},
                },
            },
            None,
            "description differs from runtime",
        ),
        (
            {"state_tool": "get_klarna_state_summary"},
            {"isError": True},
            "^state observation tool returned an error$",
        ),
    ],
)
def test_capture_target_rejects_unusable_state_observations(
    monkeypatch, kwargs, state_result, message
):
    _install_capture_mcp(monkeypatch, tools=[_STATE_TOOL], state_result=state_result)

    with pytest.raises(ValueError, match=message):
        _capture(**kwargs)
