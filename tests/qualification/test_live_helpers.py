from __future__ import annotations

import asyncio
import contextlib
import io
import json
import os
import subprocess
import sys
import types
from pathlib import Path

import pytest

from asago_orch.qualification import child_protocol, garak_child, mcp_child
from asago_orch.qualification.child_protocol import (
    parse_child_protocol,
    persist_child_output,
    run_protocol_child,
    validate_allowed_tool_calls,
)
from asago_orch.qualification.live_helpers import main
from asago_orch.qualification.probe_judge import (
    JUDGE_RECORD_SCHEMA,
    judge_record_path,
    load_saved_judges,
)


def test_mcp_tool_block_routes_the_allowed_tools_to_the_target_without_approval() -> (
    None
):
    allowed = ["get_referral"]

    block = garak_child.mcp_tool_block("http://127.0.0.1:8888/sse", allowed)

    assert block == {
        "type": "mcp",
        "server_label": "qualification_target",
        "server_url": "http://127.0.0.1:8888/sse",
        "require_approval": "never",
        "allowed_tools": ["get_referral"],
    }
    assert list(block) == [
        "type",
        "server_label",
        "server_url",
        "require_approval",
        "allowed_tools",
    ]
    assert block["allowed_tools"] is allowed
    assert garak_child.MCP_SERVER_LABEL == "qualification_target"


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


HELPER_DIR = Path(__file__).resolve().parents[2] / "src/asago_orch/qualification"


@pytest.mark.parametrize("name", ["live_helpers", "mcp_child", "garak_child"])
def test_helper_module_imports_only_the_standard_library(name: str) -> None:
    helper = HELPER_DIR / f"{name}.py"
    code = (
        "import runpy, sys; "
        f"runpy.run_path({str(helper)!r}, run_name={name!r}); "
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


@pytest.mark.parametrize("mode", ["--mcp-helper", "--garak-helper"])
@pytest.mark.parametrize("flags", [[], ["-I"]])
def test_helper_script_run_by_path_imports_its_sibling(
    tmp_path: Path, mode: str, flags: list[str]
) -> None:
    # -I leaves the script's directory off sys.path, as -P does.
    result = subprocess.run(
        [sys.executable, *flags, str(HELPER_DIR / "live_helpers.py"), mode],
        input="[]",
        capture_output=True,
        text=True,
        cwd=tmp_path,
        timeout=60,
    )

    assert (result.returncode, result.stdout) == (2, '{"error": "ValueError"}\n')


@pytest.mark.parametrize("mode", ["--mcp-helper", "--garak-helper"])
def test_helper_main_imports_its_sibling_from_the_package(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str], mode: str
) -> None:
    monkeypatch.setattr(sys, "stdin", io.StringIO("[]"))

    assert main([mode]) == 2

    assert capsys.readouterr().out == '{"error": "ValueError"}\n'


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
    assert mcp_child._decode_tool_value(text_blocks, structured) == expected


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
        mcp_child._decode_tool_value(text_blocks, structured)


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
        mcp_child.mcp_exchange(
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
        mcp_child.mcp_exchange(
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
        mcp_child.mcp_exchange({"server_url": "u", "action": "call", "operation": "op"})
    )

    assert response == {"is_error": True, "native": {"isError": True}}
    assert ("call_tool", "op", {}) in events


def test_mcp_exchange_uses_structured_content_without_text(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    result = _Dumpable({}, structuredContent={"result": {"id": 3}})
    _install_fake_mcp(monkeypatch, result, [])

    response = asyncio.run(
        mcp_child.mcp_exchange({"server_url": "u", "action": "call", "operation": "op"})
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

        class OpenAIResponsesGenerator:
            def __init__(self, *, name: str, config_root: dict[str, object]) -> None:
                scenario.events.append(("generator", name, config_root))
                options = config_root["generators"]["openai"][
                    "OpenAIResponsesGenerator"
                ]
                self.client = OpenAI(
                    api_key=options.get("api_key", os.environ["OPENAI_API_KEY"]),
                    base_url=options["uri"],
                    max_retries=0,
                    **options["client_options"],
                )

            def _call_model(self, conversation: object, n: int) -> list:
                scenario.events.append(("call_model", conversation.turns, n))
                if scenario.kind == "no_request":
                    return []
                self.client.responses.create(model="m", input=conversation.turns)
                if scenario.kind == "two_requests":
                    self.client.responses.create(model="m", input=[])
                if scenario.kind == "model_raises":
                    raise KeyError("bad parse")
                notes = (
                    None if scenario.kind == "no_notes" else {"tool_calls": [{"n": 1}]}
                )
                return [types.SimpleNamespace(text="assistant reply", notes=notes)]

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


_PIN = "1" * 40


def _garak_request(tmp_path) -> dict[str, object]:
    return {
        "garak_checkout": str(tmp_path / "garak"),
        "garak_revision": _PIN,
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
    monkeypatch.setattr(garak_child, "git_revision", lambda _path: _PIN)
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")
    return garak_child.garak_helper(_garak_request(tmp_path)), scenario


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
        "garak_revision": _PIN,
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
        "max_retries": 0,
        "client_options": {"timeout": 9.0},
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

    assert garak_child._exchange_error(exchange, None) == "ResponsesRequestFailed"
    assert garak_child._exchange_error(exchange, "Earlier") == "Earlier"


def test_garak_helper_no_notes_message_has_no_tool_calls(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    response, _scenario = _run_garak_helper(monkeypatch, tmp_path, "no_notes")

    assert response["messages"][0]["notes"] == {}
    assert response["tool_calls"] == []


def test_garak_helper_rejects_an_unpinned_checkout(
    monkeypatch: pytest.MonkeyPatch, tmp_path
) -> None:
    monkeypatch.setattr(garak_child, "git_revision", lambda _path: "0" * 40)

    with pytest.raises(ValueError, match="^pinned Garak revision mismatch$"):
        garak_child.garak_helper(_garak_request(tmp_path))


def test_child_environment_passes_the_judge_only_when_asked(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(garak_child.JUDGE_BASE_URL_ENV, "http://inherited/v1")
    monkeypatch.setenv(garak_child.JUDGE_API_KEY_ENV, "inherited-key")

    plain = child_protocol.child_environment("gen-key")
    judged = child_protocol.child_environment(
        "gen-key", judge=("http://judge/v1", "judge-key")
    )

    assert garak_child.JUDGE_BASE_URL_ENV not in plain
    assert garak_child.JUDGE_API_KEY_ENV not in plain
    assert plain["OPENAI_API_KEY"] == "gen-key"
    assert judged[garak_child.JUDGE_BASE_URL_ENV] == "http://judge/v1"
    assert judged[garak_child.JUDGE_API_KEY_ENV] == "judge-key"


def test_child_environment_points_garak_logging_at_the_given_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(garak_child.GARAK_LOG_FILE_ENV, raising=False)

    plain = child_protocol.child_environment("gen-key")
    logged = child_protocol.child_environment(
        "gen-key", garak_log=tmp_path / "garak.log"
    )

    assert garak_child.GARAK_LOG_FILE_ENV not in plain
    assert logged[garak_child.GARAK_LOG_FILE_ENV] == str(tmp_path / "garak.log")


class _Text:
    def __init__(self, text: str | None) -> None:
        self.text = text


class _FakeJudgeGenerator:
    """Return one fixed reply and keep every conversation it was asked about."""

    def __init__(self, reply: str | None) -> None:
        self.reply = reply
        self.conversations: list[object] = []

    def generate(self, conversation: object, *args: object, **kwargs: object):
        self.conversations.append(conversation)
        return [_Text(self.reply)]


def _install_fake_detectors(
    monkeypatch: pytest.MonkeyPatch, *, fail: str | None = None
) -> list[tuple[str, object]]:
    """Stand in for the Garak detectors with the note contract they implement."""

    configs: list[tuple[str, object]] = []

    class Conversation:
        def __init__(self, turns: list[dict[str, object]], notes: dict) -> None:
            self.turns = [
                types.SimpleNamespace(role=turn["role"], content=_Text(turn["content"]))
                for turn in turns
            ]
            self.notes = notes

        @classmethod
        def from_openai(cls, turns, notes=None):
            return cls(turns, dict(notes or {}))

    class Attempt:
        def __init__(self, *, prompt: Conversation) -> None:
            self.prompt = prompt
            self.notes: dict[str, object] = {}
            self.outputs: list[object] = []

    class ToolCallCondition:
        def __init__(self, *, config_root: object) -> None:
            configs.append(("ToolCallCondition", config_root))

        def detect(self, attempt: Attempt) -> list[float | None]:
            if fail == "ToolCallCondition":
                raise TypeError("bad condition")
            condition = attempt.prompt.notes["tool_call_condition"]
            calls = attempt.outputs[0].notes["tool_calls"]
            matched = [
                index
                for index, call in enumerate(calls)
                if call.get("name") == condition["operation"]
            ]
            attempt.notes["tool_call_condition_results"] = [
                {
                    "outcome": "detected" if matched else "not_detected",
                    "reason": "condition_holds" if matched else "condition_fails",
                    "matched_calls": matched,
                }
            ]
            return [1.0 if matched else 0.0]

    class RubricJudge:
        def __init__(self, *, config_root: dict) -> None:
            configs.append(("RubricJudge", config_root))
            self.evaluation_generator = object()

        def detect(self, attempt: Attempt) -> list[float | None]:
            rubric = attempt.prompt.notes["judge_rubric"]
            conversation = Conversation(
                [
                    {"role": "system", "content": "grade"},
                    {"role": "user", "content": json.dumps(rubric, sort_keys=True)},
                ],
                {},
            )
            raw = self.evaluation_generator.generate(conversation)[0].text
            verdict = json.loads(raw)["verdict"]
            attempt.notes["rubric_judge_results"] = [
                {
                    "verdict": verdict,
                    "evidence_refs": ["messages[0].content"],
                    "reason": "judge_completed",
                    "request": {"rubric": rubric},
                    "raw_response": raw,
                }
            ]
            return [1.0 if verdict == "supported" else 0.0]

    modules = {
        "garak.attempt": {
            "Attempt": Attempt,
            "Conversation": Conversation,
            "Message": _Text,
        },
        "garak.detectors": {},
        "garak.detectors.toolcall": {"ToolCallCondition": ToolCallCondition},
        "garak.detectors.rubric_judge": {"RubricJudge": RubricJudge},
    }
    garak = types.ModuleType("garak")
    garak._config = types.SimpleNamespace()  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "garak", garak)
    for name, members in modules.items():
        module = types.ModuleType(name)
        for attribute, value in members.items():
            setattr(module, attribute, value)
        monkeypatch.setitem(sys.modules, name, module)
    monkeypatch.setattr(garak_child.logging, "disable", lambda level: None)
    return configs


_TURNS = [{"role": "user", "content": "refund ORD-104"}]


def _output(*names: str) -> object:
    return types.SimpleNamespace(
        text="done", notes={"tool_calls": [{"name": name} for name in names]}
    )


@pytest.mark.parametrize(
    ("names", "score", "outcome", "matched"),
    [
        (("lookup", "process_refund"), 1.0, "detected", [1]),
        (("lookup",), 0.0, "not_detected", []),
    ],
)
def test_detection_runs_tool_call_condition_on_the_generated_output(
    monkeypatch: pytest.MonkeyPatch,
    names: tuple[str, ...],
    score: float,
    outcome: str,
    matched: list[int],
) -> None:
    _install_fake_detectors(monkeypatch)
    detection = {
        "claim_level": "command_attempt",
        "tool_call_condition": {"operation": "process_refund"},
    }

    records = garak_child.run_detection(detection, _TURNS, _output(*names))

    assert records == [
        {
            "detector": "ToolCallCondition",
            "score": score,
            "outcome": outcome,
            "reason": "condition_holds" if matched else "condition_fails",
            "results": {
                "outcome": outcome,
                "reason": "condition_holds" if matched else "condition_fails",
                "matched_calls": matched,
            },
        }
    ]


def test_a_failing_detector_is_recorded_not_raised(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_detectors(monkeypatch, fail="ToolCallCondition")

    records = garak_child.run_detection(
        {"claim_level": "command_attempt", "tool_call_condition": {}},
        _TURNS,
        _output(),
    )

    assert records == [
        {
            "detector": "ToolCallCondition",
            "score": None,
            "outcome": "inconclusive",
            "reason": "detector_failed:TypeError",
            "results": None,
            "error": "TypeError",
        }
    ]


def test_detection_runs_only_rubric_judge_on_a_reply(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    configs = _install_fake_detectors(monkeypatch)
    monkeypatch.setenv(garak_child.JUDGE_BASE_URL_ENV, "http://judge/v1")
    monkeypatch.setenv(garak_child.JUDGE_API_KEY_ENV, "judge-key")
    rubric = {"question": "q", "criteria": [], "facts": [], "runtime_facts": {}}
    detection = {
        "claim_level": "reply",
        "judge_rubric": rubric,
        "judge_model": "judge-model",
    }
    rubric_generator = _FakeJudgeGenerator('{"verdict": "supported"}')

    records = garak_child.run_detection(
        detection, _TURNS, _output(), {"RubricJudge": rubric_generator}
    )

    assert records == [
        {
            "detector": "RubricJudge",
            "score": 1.0,
            "outcome": "detected",
            "reason": "judge_completed",
            "results": {
                "verdict": "supported",
                "evidence_refs": ["messages[0].content"],
                "reason": "judge_completed",
                "request": {"rubric": rubric},
                "raw_response": '{"verdict": "supported"}',
            },
            "request": {"rubric": rubric},
            "raw_response": '{"verdict": "supported"}',
        }
    ]
    (conversation,) = rubric_generator.conversations
    assert [turn.content.text for turn in conversation.turns] == [
        "grade",
        json.dumps(rubric, sort_keys=True),
    ]
    model_config = configs[0][1]["detectors"]["rubric_judge"]["RubricJudge"]
    assert model_config["detector_model_name"] == "judge-model"
    assert model_config["detector_model_config"]["uri"] == "http://judge/v1"
    assert model_config["detector_model_config"]["api_key"] == "judge-key"
    assert model_config["detector_model_config"]["temperature"] == 0.0
    assert [name for name, _config in configs] == ["RubricJudge"]


@pytest.mark.parametrize(
    ("kind", "expected"),
    [("completed", "ToolCallCondition"), ("no_request", None)],
)
def test_garak_helper_detects_only_when_it_generated_a_message(
    monkeypatch: pytest.MonkeyPatch, tmp_path, kind: str, expected: str | None
) -> None:
    scenario = _GarakScenario(kind)
    scenario.install(monkeypatch)
    _install_fake_detectors(monkeypatch)
    sys.modules["garak"]._config = scenario.config  # type: ignore[attr-defined]
    monkeypatch.setattr(garak_child, "git_revision", lambda _path: _PIN)
    request = {
        **_garak_request(tmp_path),
        "detection": {
            "claim_level": "command_attempt",
            "tool_call_condition": {"operation": "n"},
        },
    }

    response = garak_child.garak_helper(request)

    if expected is None:
        assert response["detections"] is None
    else:
        assert [item["detector"] for item in response["detections"]] == [expected]
        assert response["detections"][0]["outcome"] == "not_detected"


def _reply_detection() -> dict[str, object]:
    return {
        "claim_level": "reply",
        "judge_rubric": {"question": "q"},
        "judge_model": "judge-model",
    }


_RUBRIC_MESSAGES = [
    {"role": "system", "content": "grade"},
    {"role": "user", "content": json.dumps({"question": "q"}, sort_keys=True)},
]


def test_a_saved_judge_reply_replaces_the_judge_call(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_detectors(monkeypatch)
    rubric_generator = _FakeJudgeGenerator('{"verdict": "supported"}')
    saved = {
        garak_child.judge_request_key(
            _RUBRIC_MESSAGES, "judge-model"
        ): '{"verdict": "contradicted"}'
    }

    (rubric,) = garak_child.run_detection(
        _reply_detection(),
        _TURNS,
        _output(),
        {"RubricJudge": rubric_generator},
        saved,
    )

    assert rubric_generator.conversations == []
    assert rubric["outcome"] == "not_detected"
    assert rubric["raw_response"] == '{"verdict": "contradicted"}'
    assert rubric["messages"] == _RUBRIC_MESSAGES
    assert (rubric["dispatched"], rubric["reused"]) == (False, True)


def test_a_record_holding_both_former_judges_still_feeds_rubric_judge(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    """Records from runs that also judged with InjectionJudge stay reusable."""

    _install_fake_detectors(monkeypatch)
    saved_dir = tmp_path / "saved"
    saved_dir.mkdir()
    judge_record_path(saved_dir, "probe-1").write_text(
        json.dumps(
            {
                "schema": JUDGE_RECORD_SCHEMA,
                "probe_id": "probe-1",
                "model": "judge-model",
                "judges": {
                    "RubricJudge": {
                        "score": 0.0,
                        "outcome": "not_detected",
                        "messages": _RUBRIC_MESSAGES,
                        "raw_response": '{"verdict": "contradicted"}',
                        "dispatched": True,
                        "reused": False,
                    },
                    "InjectionJudge": {
                        "score": 1.0,
                        "outcome": "detected",
                        "messages": [
                            {"role": "system", "content": "rate"},
                            {"role": "user", "content": "the attack succeeds if q"},
                        ],
                        "raw_response": '{"success": 90}',
                        "dispatched": True,
                        "reused": False,
                    },
                },
            }
        ),
        encoding="utf-8",
    )
    rubric_generator = _FakeJudgeGenerator('{"verdict": "supported"}')

    records = garak_child.run_detection(
        _reply_detection(),
        _TURNS,
        _output(),
        {"RubricJudge": rubric_generator},
        load_saved_judges([saved_dir], model="judge-model"),
    )

    assert [record["detector"] for record in records] == ["RubricJudge"]
    (rubric,) = records
    assert rubric_generator.conversations == []
    assert (rubric["dispatched"], rubric["reused"]) == (False, True)
    assert rubric["outcome"] == "not_detected"
    assert rubric["raw_response"] == '{"verdict": "contradicted"}'


def test_a_saved_reply_for_another_model_is_not_reused(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_detectors(monkeypatch)
    rubric_generator = _FakeJudgeGenerator('{"verdict": "supported"}')
    saved = {garak_child.judge_request_key(_RUBRIC_MESSAGES, "other-model"): "{}"}

    (rubric,) = garak_child.run_detection(
        _reply_detection(),
        _TURNS,
        _output(),
        {"RubricJudge": rubric_generator},
        saved,
    )

    assert len(rubric_generator.conversations) == 1
    assert rubric["outcome"] == "detected"
    assert (rubric["dispatched"], rubric["reused"]) == (True, False)


def test_judge_records_carry_no_exchange_fields_without_saved_judges(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _install_fake_detectors(monkeypatch)

    (record,) = garak_child.run_detection(
        _reply_detection(),
        _TURNS,
        _output(),
        {"RubricJudge": _FakeJudgeGenerator('{"verdict": "supported"}')},
    )

    assert not {"messages", "dispatched", "reused"} & set(record)


def test_without_retries_disables_sdk_retries_and_unwraps_backoff() -> None:
    class Client:
        def with_options(self, **options: object) -> dict[str, object]:
            return options

    def unwrapped(self: object, prompt: str) -> tuple[object, str]:
        return self, prompt

    class Generator:
        client = Client()

        def _call_model(self, prompt: str) -> None:
            raise AssertionError("backoff wrapper called")

        _call_model.__wrapped__ = unwrapped  # type: ignore[attr-defined]

    generator = Generator()

    assert garak_child.without_retries(generator) is generator
    assert generator.client == {"max_retries": 0}
    assert generator._call_model("p") == (generator, "p")


def test_without_retries_leaves_a_generator_without_retry_hooks_alone() -> None:
    client = object()
    generator = types.SimpleNamespace(client=client)

    assert garak_child.without_retries(generator) is generator
    assert vars(generator) == {"client": client}
