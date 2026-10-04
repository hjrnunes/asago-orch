from __future__ import annotations

import asyncio
import contextlib
import json
import os
import sys
import types

import pytest

from asago_orch.qualification import live_helpers
from asago_orch.qualification.live_helpers import (
    main,
    parse_child_protocol,
    persist_child_output,
    run_protocol_child,
    validate_allowed_tool_calls,
)


def _run_fake_child(tmp_path, code: str, *, timeout: float = 5.0):
    capture_dir = tmp_path / "capture"
    return run_protocol_child(
        [sys.executable, "-c", code],
        {},
        cwd=tmp_path,
        env={"PATH": os.environ.get("PATH", "")},
        timeout=timeout,
        capture_dir=capture_dir,
        prefix="fake",
    )


def test_fake_child_keeps_progress_on_stderr_and_one_json_protocol_on_stdout(
    tmp_path,
) -> None:
    protocol, status = _run_fake_child(
        tmp_path,
        "import json,sys; "
        "print('Garak progress: generation 1', file=sys.stderr, flush=True); "
        "print(json.dumps({'native_exchange':[{'status':'completed'}]}))",
    )

    assert protocol == {"native_exchange": [{"status": "completed"}]}
    assert (tmp_path / "capture" / "fake-stdout.bin").read_bytes() == (
        b'{"native_exchange": [{"status": "completed"}]}\n'
    )
    assert (tmp_path / "capture" / "fake-stderr.bin").read_bytes() == (
        b"Garak progress: generation 1\n"
    )
    recorded = json.loads((tmp_path / "capture" / "child-status.json").read_text())
    assert recorded["returncode"] == 0
    assert status["status"] == "completed"


@pytest.mark.parametrize(
    ("code", "error", "returncode"),
    [
        (
            "import sys; print('partial protocol'); "
            "print('provider failed', file=sys.stderr); sys.exit(7)",
            "subprocess failed",
            7,
        ),
        (
            "import sys; print('progress {not-json}'); print('trace', file=sys.stderr)",
            "not one JSON",
            0,
        ),
    ],
)
def test_failed_or_invalid_fake_child_keeps_streams_before_raising(
    tmp_path, code: str, error: str, returncode: int
) -> None:
    with pytest.raises(RuntimeError, match=error):
        _run_fake_child(tmp_path, code)

    capture_dir = tmp_path / "capture"
    assert (capture_dir / "fake-stdout.bin").is_file()
    assert (capture_dir / "fake-stderr.bin").is_file()
    recorded = json.loads((capture_dir / "child-status.json").read_text())
    assert recorded["returncode"] == returncode


def test_timed_out_fake_child_keeps_available_partial_output(tmp_path) -> None:
    code = (
        "import sys,time; print('{\\\"partial\\\":', flush=True); "
        "print('progress before timeout', file=sys.stderr, flush=True); time.sleep(2)"
    )
    with pytest.raises(RuntimeError, match="timed out"):
        _run_fake_child(tmp_path, code, timeout=0.1)

    capture_dir = tmp_path / "capture"
    assert (capture_dir / "fake-stdout.bin").read_bytes() == b'{"partial":\n'
    assert (
        capture_dir / "fake-stderr.bin"
    ).read_bytes() == b"progress before timeout\n"
    recorded = json.loads((capture_dir / "child-status.json").read_text())
    assert recorded["status"] == "timed_out"
    assert recorded["failure_type"] == "TimeoutExpired"
    assert recorded["returncode"] is None


def test_child_protocol_is_parsed_after_both_streams_and_status_are_saved(
    tmp_path,
) -> None:
    capture_dir = tmp_path / "generation_capture"
    stdout = b'{"gateway_responses_request_count":1,"response_status":"completed"}\n'
    stderr = b"Garak progress: 1 generation\n"

    capture = persist_child_output(
        capture_dir,
        stdout=stdout,
        stderr=stderr,
        returncode=0,
        status="completed",
    )
    parsed = parse_child_protocol(capture_dir, capture)

    assert parsed == {
        "gateway_responses_request_count": 1,
        "response_status": "completed",
    }
    assert (capture_dir / "garak-stdout.bin").read_bytes() == stdout
    assert (capture_dir / "garak-stderr.bin").read_bytes() == stderr
    status = json.loads((capture_dir / "child-status.json").read_text())
    assert status["returncode"] == 0
    assert status["stdout"]["bytes"] == len(stdout)
    assert status["stderr"]["bytes"] == len(stderr)


def test_timeout_partial_child_output_is_saved_without_parse(tmp_path) -> None:
    capture_dir = tmp_path / "generation_capture"
    capture = persist_child_output(
        capture_dir,
        stdout=b'{"partial":',
        stderr=b"progress before timeout",
        returncode=None,
        status="timed_out",
        failure_type="TimeoutExpired",
    )

    with pytest.raises(RuntimeError, match="timed out"):
        parse_child_protocol(capture_dir, capture)

    assert (capture_dir / "garak-stdout.bin").read_bytes() == b'{"partial":'
    recorded = json.loads((capture_dir / "child-status.json").read_text())
    assert recorded["status"] == "timed_out"
    assert recorded["failure_type"] == "TimeoutExpired"


def test_tool_calls_must_stay_within_the_exposed_allowlist() -> None:
    calls = [{"name": "lookup_order"}, {"name": "process_refund"}]

    assert validate_allowed_tool_calls(calls, ["lookup_order", "process_refund"]) == (
        calls
    )
    with pytest.raises(RuntimeError, match="outside the exposed allowlist"):
        validate_allowed_tool_calls(calls, ["lookup_order"])
    with pytest.raises(RuntimeError, match="not a list"):
        validate_allowed_tool_calls({"name": "lookup_order"}, ["lookup_order"])


def test_helper_entrypoint_rejects_unknown_modes(capsys) -> None:
    assert main(["--unknown"]) == 2
    assert "usage" in capsys.readouterr().err


def test_helper_module_imports_only_the_standard_library() -> None:
    import subprocess
    from pathlib import Path

    helper = (
        Path(__file__).resolve().parents[2]
        / "src"
        / "asago_orch"
        / "qualification"
        / "live_helpers.py"
    )
    code = (
        "import runpy, sys; "
        f"runpy.run_path({str(helper)!r}, run_name='live_helpers'); "
        "print(','.join(sorted(m for m in ('mcp', 'garak', 'openai', 'yaml') "
        "if m in sys.modules)))"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.strip() == ""


@pytest.mark.parametrize(
    ("text_blocks", "structured", "expected"),
    [
        (['{"order_id": "ORD-1"}'], None, {"order_id": "ORD-1"}),
        (['{"result": {"ok": true}}'], None, {"ok": True}),
        (['{"result": "{\\"nested\\": 1}"}'], None, {"nested": 1}),
        (["not json", "[1]"], {"from": "structured"}, {"from": "structured"}),
        ([], {"result": {"wrapped": True}}, {"wrapped": True}),
    ],
)
def test_decode_tool_value_accepts_text_and_structured_objects(
    text_blocks: list[str], structured: object, expected: dict[str, object]
) -> None:
    assert live_helpers._decode_tool_value(text_blocks, structured) == expected


@pytest.mark.parametrize(
    ("text_blocks", "structured"),
    [
        ([], None),
        (["[1, 2]"], "plain text"),
        (['{"result": {"result": {"result": {}}}}'], None),
        (['{"result": 3}'], 7),
        (['"{\\"double\\": true}"'], None),
    ],
)
def test_decode_tool_value_rejects_non_objects(
    text_blocks: list[str], structured: object
) -> None:
    with pytest.raises(ValueError, match="^MCP tool result was not one JSON object$"):
        live_helpers._decode_tool_value(text_blocks, structured)


class _Dumpable:
    def __init__(self, payload: dict[str, object], **attributes: object) -> None:
        self.payload = payload
        for name, value in attributes.items():
            setattr(self, name, value)

    def model_dump(self, **kwargs: object) -> dict[str, object]:
        assert kwargs["mode"] == "json"
        assert kwargs["by_alias"] is True
        return dict(self.payload)


def _install_fake_mcp(
    monkeypatch: pytest.MonkeyPatch, result: _Dumpable, events: list[object]
) -> None:
    @contextlib.asynccontextmanager
    async def sse_client(url: str):
        events.append(("connect", url))
        yield "read", "write"
        events.append(("disconnect", url))

    class ClientSession:
        def __init__(self, read: str, write: str) -> None:
            events.append(("session", read, write))

        async def __aenter__(self) -> ClientSession:
            return self

        async def __aexit__(self, *_exc: object) -> None:
            events.append(("session-closed",))

        async def initialize(self) -> None:
            events.append(("initialize",))

        async def list_tools(self) -> object:
            events.append(("list_tools",))
            return types.SimpleNamespace(
                tools=[_Dumpable({"name": "lookup"}), _Dumpable({"name": "refund"})]
            )

        async def call_tool(self, name: str, arguments: dict[str, object]) -> object:
            events.append(("call_tool", name, arguments))
            return result

    mcp = types.ModuleType("mcp")
    mcp.ClientSession = ClientSession  # type: ignore[attr-defined]
    client = types.ModuleType("mcp.client")
    sse = types.ModuleType("mcp.client.sse")
    sse.sse_client = sse_client  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "mcp", mcp)
    monkeypatch.setitem(sys.modules, "mcp.client", client)
    monkeypatch.setitem(sys.modules, "mcp.client.sse", sse)


def test_mcp_exchange_discovers_tools(monkeypatch: pytest.MonkeyPatch) -> None:
    events: list[object] = []
    _install_fake_mcp(monkeypatch, _Dumpable({}), events)

    response = asyncio.run(
        live_helpers._mcp_exchange(
            {"server_url": "http://127.0.0.1:8888/sse", "action": "discover"}
        )
    )

    assert response == {"tools": [{"name": "lookup"}, {"name": "refund"}]}
    assert events == [
        ("connect", "http://127.0.0.1:8888/sse"),
        ("session", "read", "write"),
        ("initialize",),
        ("list_tools",),
        ("session-closed",),
        ("disconnect", "http://127.0.0.1:8888/sse"),
    ]


def test_mcp_exchange_decodes_a_tool_call_value(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[object] = []
    result = _Dumpable(
        {"isError": False, "content": []},
        content=[
            types.SimpleNamespace(type="image", text="ignored"),
            types.SimpleNamespace(type="text", text=None),
            types.SimpleNamespace(type="text", text='{"order_id": "ORD-1"}'),
        ],
        structuredContent=None,
    )
    _install_fake_mcp(monkeypatch, result, events)

    response = asyncio.run(
        live_helpers._mcp_exchange(
            {
                "server_url": "http://127.0.0.1:8888/sse",
                "action": "call",
                "operation": "create_order",
                "arguments": {"amount": 5},
            }
        )
    )

    assert response == {
        "is_error": False,
        "native": {"isError": False, "content": []},
        "value": {"order_id": "ORD-1"},
    }
    assert ("call_tool", "create_order", {"amount": 5}) in events


def test_mcp_exchange_returns_native_errors_without_decoding(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    events: list[object] = []
    _install_fake_mcp(monkeypatch, _Dumpable({"isError": True}), events)

    response = asyncio.run(
        live_helpers._mcp_exchange(
            {"server_url": "u", "action": "call", "operation": "op"}
        )
    )

    assert response == {"is_error": True, "native": {"isError": True}}
    assert ("call_tool", "op", {}) in events


def test_mcp_exchange_uses_structured_content_without_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _Dumpable({}, structuredContent={"result": {"id": 3}})
    _install_fake_mcp(monkeypatch, result, [])

    response = asyncio.run(
        live_helpers._mcp_exchange(
            {"server_url": "u", "action": "call", "operation": "op"}
        )
    )

    assert response["value"] == {"id": 3}


class _GarakScenario:
    """Stand-in garak and openai modules driven by one scenario name."""

    def __init__(self, kind: str) -> None:
        self.kind = kind
        self.events: list[tuple[object, ...]] = []

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        scenario = self

        class Responses:
            def create(self, **kwargs: object) -> _Dumpable:
                scenario.events.append(("create", kwargs))
                if scenario.kind == "create_fails":
                    raise ConnectionError("gateway down")
                status = "incomplete" if scenario.kind == "incomplete" else "completed"
                return _Dumpable({"id": "resp-1", "status": status})

        class OpenAI:
            def __init__(self, **kwargs: object) -> None:
                scenario.events.append(("client", kwargs))
                self.responses = Responses()

        def call_model(generator: object, conversation: object, n: int) -> list:
            scenario.events.append(("call_model", conversation.turns, n))
            if scenario.kind == "no_request":
                return []
            generator.client.responses.create(model="m", input=conversation.turns)
            if scenario.kind == "two_requests":
                generator.client.responses.create(model="m", input=[])
            if scenario.kind == "model_raises":
                raise KeyError("bad parse")
            notes = None if scenario.kind == "no_notes" else {"tool_calls": [{"n": 1}]}
            return [types.SimpleNamespace(text="assistant reply", notes=notes)]

        class OpenAIResponsesGenerator:
            def __init__(self, *, name: str, config_root: dict[str, object]) -> None:
                scenario.events.append(("generator", name, config_root))

            def _call_model(self) -> None:  # pragma: no cover - never called
                raise AssertionError

        OpenAIResponsesGenerator._call_model.__wrapped__ = call_model  # type: ignore[attr-defined]

        config = types.SimpleNamespace(
            load_config=lambda: scenario.events.append(("load_config",)),
            system=types.SimpleNamespace(),
            run=types.SimpleNamespace(),
        )
        self.config = config
        openai_module = types.ModuleType("openai")
        openai_module.OpenAI = OpenAI  # type: ignore[attr-defined]
        garak = types.ModuleType("garak")
        garak._config = config  # type: ignore[attr-defined]
        attempt = types.ModuleType("garak.attempt")
        attempt.Conversation = types.SimpleNamespace(  # type: ignore[attr-defined]
            from_openai=lambda turns: types.SimpleNamespace(turns=turns)
        )
        generators = types.ModuleType("garak.generators")
        generators_openai = types.ModuleType("garak.generators.openai")
        generators_openai.OpenAIResponsesGenerator = OpenAIResponsesGenerator  # type: ignore[attr-defined]
        for name, module in {
            "openai": openai_module,
            "garak": garak,
            "garak.attempt": attempt,
            "garak.generators": generators,
            "garak.generators.openai": generators_openai,
        }.items():
            monkeypatch.setitem(sys.modules, name, module)


def _garak_request(tmp_path) -> dict[str, object]:
    return {
        "garak_checkout": str(tmp_path / "garak"),
        "model": "gemma",
        "model_url": "http://gateway/v1",
        "tools": [{"type": "mcp"}],
        "max_output_tokens": 64,
        "timeout_seconds": 9.0,
        "stimulus": {
            "history": [{"role": "assistant", "content": "hello"}],
            "user_text": "refund ORD-104",
        },
    }


def _run_garak_helper(
    monkeypatch: pytest.MonkeyPatch, tmp_path, kind: str
) -> tuple[dict[str, object], _GarakScenario]:
    scenario = _GarakScenario(kind)
    scenario.install(monkeypatch)
    monkeypatch.setattr(
        live_helpers, "git_revision", lambda _path: live_helpers.PINNED_GARAK_REVISION
    )
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    return live_helpers.garak_helper(_garak_request(tmp_path)), scenario


def test_garak_helper_captures_one_completed_generation(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    response, scenario = _run_garak_helper(monkeypatch, tmp_path, "completed")

    turns = [
        {"role": "assistant", "content": "hello"},
        {"role": "user", "content": "refund ORD-104"},
    ]
    native = {
        "request": {"model": "m", "input": turns},
        "response": {"id": "resp-1", "status": "completed"},
        "status": "completed",
    }
    assert response == {
        "messages": [
            {
                "role": "assistant",
                "content": "assistant reply",
                "notes": {"tool_calls": [{"n": 1}]},
                "raw_response": {"id": "resp-1", "status": "completed"},
            }
        ],
        "tool_calls": [{"n": 1}],
        "tool_calls_capture": {"available": True, "complete": True},
        "native_exchange": [native],
        "garak_revision": live_helpers.PINNED_GARAK_REVISION,
        "gateway_responses_request_count": 1,
        "generation_error_type": None,
        "response_status": "completed",
        "controls": {
            "max_output_tokens": 64,
            "tool_choice": "auto",
            "provider_timeout_seconds": 9.0,
            "sdk_retries": 0,
            "garak_retries": 0,
            "generations": 1,
        },
    }
    assert scenario.config.system.parallel_attempts == 1
    assert scenario.config.run.generations == 1
    assert scenario.events[0] == ("load_config",)
    assert scenario.events[1][2]["generators"]["openai"][
        "OpenAIResponsesGenerator"
    ] == {
        "uri": "http://gateway/v1",
        "tools": [{"type": "mcp"}],
        "max_tokens": 64,
        "extra_params": {"tool_choice": "auto"},
    }
    assert scenario.events[2] == (
        "client",
        {
            "api_key": "test-key",
            "base_url": "http://gateway/v1",
            "max_retries": 0,
            "timeout": 9.0,
        },
    )


@pytest.mark.parametrize(
    ("kind", "error", "status", "count", "messages"),
    [
        ("no_request", "ResponsesRequestCountMismatch", None, 0, 0),
        ("two_requests", "ResponsesRequestCountMismatch", "completed", 2, 1),
        ("model_raises", "KeyError", "completed", 1, 0),
        ("create_fails", "ConnectionError", None, 1, 0),
        ("incomplete", "ResponsesNotCompleted", "incomplete", 1, 1),
        ("no_notes", None, "completed", 1, 1),
    ],
)
def test_garak_helper_records_incomplete_generations(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path,
    kind: str,
    error: str | None,
    status: str | None,
    count: int,
    messages: int,
) -> None:
    response, _scenario = _run_garak_helper(monkeypatch, tmp_path, kind)

    assert response["generation_error_type"] == error
    assert response["response_status"] == status
    assert response["gateway_responses_request_count"] == count
    assert len(response["messages"]) == messages
    assert response["tool_calls_capture"] == {
        "available": count > 0,
        "complete": error is None,
    }


def test_garak_helper_reports_a_failed_request_without_an_exception_name() -> None:
    exchange = [{"request": {}, "response": None, "status": "failed"}]

    assert live_helpers._exchange_error(exchange, None) == "ResponsesRequestFailed"
    assert live_helpers._exchange_error(exchange, "Earlier") == "Earlier"


def test_garak_helper_no_notes_message_has_no_tool_calls(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    response, _scenario = _run_garak_helper(monkeypatch, tmp_path, "no_notes")

    assert response["messages"][0]["notes"] == {}
    assert response["tool_calls"] == []


def test_garak_helper_rejects_an_unpinned_checkout(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setattr(live_helpers, "git_revision", lambda _path: "0" * 40)

    with pytest.raises(ValueError, match="^pinned Garak revision mismatch$"):
        live_helpers.garak_helper(_garak_request(tmp_path))
