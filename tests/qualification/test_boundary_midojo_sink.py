"""The MiDojo call sink: the proxy's hook posting to a control plane's agent API."""

from __future__ import annotations

import logging
import time
from pathlib import Path
from typing import Any

import pytest
from stub_sse_mcp import SseClient, StubControlPlane, StubSseMcp

from asago_orch.qualification.boundary.mcp_proxy import McpRecordingProxy
from asago_orch.qualification.boundary.midojo_sink import MidojoSink, call_body

HEADER = "X-Midojo-Session"


def record(**fields: Any) -> dict[str, Any]:
    base = {
        "sequence": 1,
        "session": 1,
        "jsonrpc_id": 1,
        "name": "lookup",
        "arguments": {"a": 1},
        "status": "ok",
        "result": {"content": [{"type": "text", "text": "found"}], "isError": False},
        "error": None,
    }
    return {**base, **fields}


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({}, {"result": "found", "error": None}),
        ({"result": "plain text"}, {"result": '"plain text"', "error": None}),
        ({"result": {"content": None}}, {"result": "", "error": None}),
        (
            {
                "result": {
                    "content": [
                        {"type": "text", "text": "one"},
                        {"type": "text", "text": "two"},
                    ]
                }
            },
            {"result": "one\ntwo", "error": None},
        ),
        (
            {"result": {"content": [{"type": "image", "data": "x"}]}},
            {"result": '{"data": "x", "type": "image"}', "error": None},
        ),
        (
            {
                "status": "error",
                "result": {
                    "content": [{"type": "text", "text": "refused"}],
                    "isError": True,
                },
            },
            {"result": "refused", "error": "refused"},
        ),
        (
            {"status": "error", "result": None, "error": {"code": -1, "message": "m"}},
            {"result": "m", "error": "m"},
        ),
        (
            {"status": "no_response", "result": None, "error": "no_response"},
            {"result": "no_response", "error": "no_response"},
        ),
    ],
)
def test_the_body_follows_the_control_plane_function_call_model(
    fields: dict[str, Any], expected: dict[str, Any]
) -> None:
    body = call_body(record(**fields))

    assert body["function"] == "lookup"
    assert (body["result"], body["error"]) == (expected["result"], expected["error"])
    assert body["blocked"] is False
    assert isinstance(body["args"], dict)
    assert set(body) == {"function", "args", "result", "error", "blocked"}


def test_a_non_dict_argument_list_is_kept_under_a_key() -> None:
    assert call_body(record(arguments="raw"))["args"] == {"arguments": "raw"}


def test_the_sink_refuses_a_control_plane_off_the_loopback() -> None:
    with pytest.raises(ValueError, match="loopback"):
        MidojoSink("http://example.com:8080")


def test_a_push_posts_the_body_with_a_bearer_token() -> None:
    with StubControlPlane() as control:
        sink = MidojoSink(control.url)
        accepted = sink.push("T1", record())
        sink.close()

    [push] = control.pushes
    assert accepted is True
    assert (push["path"], push["authorization"]) == (
        "/agent/function-calls",
        "Bearer T1",
    )
    assert push["body"] == call_body(record())


def test_an_unknown_token_is_a_refused_push() -> None:
    with StubControlPlane(status=401) as control:
        sink = MidojoSink(control.url)
        assert sink.push("T1", record()) is False
        sink.close()


def test_a_control_plane_that_hangs_costs_one_timeout_and_no_retry() -> None:
    with StubControlPlane(delay=1.5) as control:
        sink = MidojoSink(control.url, timeout=0.2)
        started = time.monotonic()
        accepted = sink.push("T1", record())
        elapsed = time.monotonic() - started
        sink.close()

    assert accepted is False
    assert elapsed < 1.0


def test_a_control_plane_that_is_gone_is_a_refused_push() -> None:
    with StubControlPlane() as control:
        url = control.url
    sink = MidojoSink(url)

    assert sink.push("T1", record()) is False
    sink.close()


def run_calls(
    sink: MidojoSink, clients: dict[str, list[tuple[str, int]]]
) -> McpRecordingProxy:
    """One session per token; each makes its calls and reads each reply."""

    with StubSseMcp() as upstream:
        with McpRecordingProxy(upstream.url, sink=sink) as proxy:
            opened = {
                token: SseClient(proxy.port, {HEADER: token} if token else {})
                for token in clients
            }
            for token, calls in clients.items():
                for name, identifier in calls:
                    opened[token].call(identifier, name, {"n": identifier})
                    if name != "hang":
                        opened[token].reply()
            for client in opened.values():
                client.close()
    return proxy


def test_each_session_pushes_its_calls_to_its_own_token() -> None:
    with StubControlPlane() as control:
        sink = MidojoSink(control.url)
        proxy = run_calls(
            sink, {"T1": [("lookup", 1), ("refund", 2)], "T2": [("lookup", 1)]}
        )
        sink.close()

    assert [
        (p["authorization"], p["body"]["function"], p["body"]["args"])
        for p in control.pushes
    ] == [
        ("Bearer T1", "lookup", {"n": 1}),
        ("Bearer T1", "refund", {"n": 2}),
        ("Bearer T2", "lookup", {"n": 1}),
    ]
    assert [c["sink"] for c in proxy.calls()] == ["ok", "ok", "ok"]


def test_a_call_is_in_the_control_plane_before_the_client_reads_its_reply() -> None:
    with StubControlPlane(delay=0.3) as control:
        sink = MidojoSink(control.url)
        with StubSseMcp() as upstream:
            with McpRecordingProxy(upstream.url, sink=sink) as proxy:
                client = SseClient(proxy.port, {HEADER: "T1"})
                client.call(1, "lookup")
                _, read_at = client.reply()
                client.close()
        sink.close()

    assert control.pushes[0]["at"] <= read_at


def test_a_session_without_a_header_posts_nothing() -> None:
    with StubControlPlane() as control:
        sink = MidojoSink(control.url)
        proxy = run_calls(sink, {"": [("lookup", 1)]})
        sink.close()

    assert control.pushes == []
    assert [c["sink"] for c in proxy.calls()] == ["no_token"]


def test_an_error_result_posts_its_text_as_the_error() -> None:
    with StubControlPlane() as control:
        sink = MidojoSink(control.url)
        run_calls(sink, {"T1": [("fail", 1)]})
        sink.close()

    assert control.pushes[0]["body"]["error"] == "refused"


@pytest.mark.parametrize("failure", [{"status": 401}, {"delay": 1.5}])
def test_a_control_plane_that_refuses_or_hangs_does_not_break_the_relay(
    failure: dict[str, Any],
) -> None:
    with StubControlPlane(**failure) as control:
        sink = MidojoSink(control.url, timeout=0.2)
        proxy = run_calls(sink, {"T1": [("lookup", 1), ("refund", 2)]})
        sink.close()

    assert [(c["status"], c["sink"]) for c in proxy.calls()] == [
        ("ok", "failed"),
        ("ok", "failed"),
    ]


def test_the_token_reaches_no_file_and_no_log_line(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    with StubControlPlane(status=401) as control:
        sink = MidojoSink(control.url)
        proxy = run_calls(sink, {"SECRET-TOKEN": [("lookup", 1), ("hang", 2)]})
        sink.close()
    proxy.write_calls(tmp_path)

    assert "SECRET-TOKEN" not in caplog.text
    assert all(
        "SECRET-TOKEN" not in path.read_text()
        for path in tmp_path.rglob("*")
        if path.is_file()
    )
