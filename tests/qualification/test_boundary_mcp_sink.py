"""The recording proxy's call sink: a tool-neutral hook that sees settled calls."""

from __future__ import annotations

import copy
import json
import time
from pathlib import Path
from typing import Any

from stub_sse_mcp import SseClient, StubSseMcp

from asago_orch.qualification.boundary.mcp_proxy import McpRecordingProxy

TOKEN_HEADER = "X-Midojo-Session"

_CALLS_WITHOUT_A_SINK = (
    '{"arguments": {"a": 1}, "error": null, "jsonrpc_id": 1, "name": "lookup", '
    '"result": {"content": [{"text": "lookup done", "type": "text"}], '
    '"isError": false}, "sequence": 1, "session": 1, "status": "ok"}\n'
    '{"arguments": {}, "error": null, "jsonrpc_id": 2, "name": "fail", '
    '"result": {"content": [{"text": "refused", "type": "text"}], '
    '"isError": true}, "sequence": 2, "session": 1, "status": "error"}\n'
    '{"arguments": {}, "error": null, "jsonrpc_id": 1, "name": "hang", '
    '"result": null, "sequence": 3, "session": 2, "status": "no_response"}\n'
)


class FakeSink:
    """Keep every push; answer each with ``outcome`` (a bool or an exception)."""

    token_header = TOKEN_HEADER

    def __init__(self, outcome: bool | Exception = True, delay: float = 0.0) -> None:
        self.outcome = outcome
        self.delay = delay
        self.pushes: list[tuple[str, dict[str, Any], float]] = []

    def push(self, token: str, record: dict[str, Any]) -> bool:
        time.sleep(self.delay)
        self.pushes.append((token, copy.deepcopy(record), time.monotonic()))
        if isinstance(self.outcome, Exception):
            raise self.outcome
        return self.outcome


def exchange(upstream: StubSseMcp, proxy: McpRecordingProxy, header: bool) -> None:
    headers = {TOKEN_HEADER: "T"} if header else {}
    first, second = SseClient(proxy.port, headers), SseClient(proxy.port, headers)
    first.call(1, "lookup", {"a": 1})
    first.reply()
    first.call(2, "fail")
    first.reply()
    second.call(1, "hang")
    upstream.end_stream(second.session)
    second.wait_closed()
    first.close()
    second.close()


def test_without_a_sink_calls_jsonl_is_unchanged_even_when_the_header_is_sent(
    tmp_path: Path,
) -> None:
    with StubSseMcp() as upstream:
        with McpRecordingProxy(upstream.url) as proxy:
            exchange(upstream, proxy, header=True)
        path = proxy.write_calls(tmp_path)

    assert path.read_text() == _CALLS_WITHOUT_A_SINK


def test_a_settled_call_is_pushed_once_with_the_session_header_token() -> None:
    sink = FakeSink()
    with StubSseMcp() as upstream:
        with McpRecordingProxy(upstream.url, sink=sink) as proxy:
            client = SseClient(proxy.port, {TOKEN_HEADER: "T1"})
            client.call(1, "lookup", {"a": 1})
            reply, _ = client.reply()
            client.close()

    assert [(token, record["name"]) for token, record, _ in sink.pushes] == [
        ("T1", "lookup")
    ]
    pushed = sink.pushes[0][1]
    assert (pushed["arguments"], pushed["status"], pushed["result"]) == (
        {"a": 1},
        "ok",
        reply["result"],
    )
    assert [c["sink"] for c in proxy.calls()] == ["ok"]


def test_the_push_finishes_before_the_client_can_read_the_reply() -> None:
    sink = FakeSink(delay=0.3)
    with StubSseMcp() as upstream:
        with McpRecordingProxy(upstream.url, sink=sink) as proxy:
            client = SseClient(proxy.port, {TOKEN_HEADER: "T1"})
            client.call(1, "lookup")
            _, read_at = client.reply()
            client.close()

    assert sink.pushes[0][2] <= read_at


def test_two_sessions_push_to_their_own_tokens() -> None:
    sink = FakeSink()
    with StubSseMcp() as upstream:
        with McpRecordingProxy(upstream.url, sink=sink) as proxy:
            first = SseClient(proxy.port, {TOKEN_HEADER: "T1"})
            second = SseClient(proxy.port, {TOKEN_HEADER: "T2"})
            second.call(1, "refund")
            second.reply()
            first.call(1, "lookup")
            first.reply()
            first.close()
            second.close()

    assert [(token, record["name"]) for token, record, _ in sink.pushes] == [
        ("T2", "refund"),
        ("T1", "lookup"),
    ]


def test_a_token_on_the_stream_alone_or_on_the_post_alone_is_used() -> None:
    sink = FakeSink()
    with StubSseMcp() as upstream:
        with McpRecordingProxy(upstream.url, sink=sink) as proxy:
            stream_only = SseClient(proxy.port, {TOKEN_HEADER: "T1"})
            stream_only.post(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "lookup"},
                },
                headers={},
            )
            stream_only.reply()
            post_only = SseClient(proxy.port)
            post_only.post(
                {
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {"name": "refund"},
                },
                headers={TOKEN_HEADER: "T2"},
            )
            post_only.reply()
            stream_only.close()
            post_only.close()

    assert [(token, record["name"]) for token, record, _ in sink.pushes] == [
        ("T1", "lookup"),
        ("T2", "refund"),
    ]


def test_without_a_header_nothing_is_pushed_and_the_record_says_so() -> None:
    sink = FakeSink()
    with StubSseMcp() as upstream:
        with McpRecordingProxy(upstream.url, sink=sink) as proxy:
            client = SseClient(proxy.port)
            client.call(1, "lookup")
            client.reply()
            client.close()

    assert sink.pushes == []
    assert [c["sink"] for c in proxy.calls()] == ["no_token"]


def test_only_tool_calls_are_pushed() -> None:
    sink = FakeSink()
    with StubSseMcp() as upstream:
        with McpRecordingProxy(upstream.url, sink=sink) as proxy:
            client = SseClient(proxy.port, {TOKEN_HEADER: "T1"})
            client.post({"jsonrpc": "2.0", "id": 0, "method": "initialize"})
            client.reply()
            client.close()

    assert sink.pushes == []
    assert proxy.calls() == []


def test_a_tool_error_is_pushed_as_an_error_status() -> None:
    sink = FakeSink()
    with StubSseMcp() as upstream:
        with McpRecordingProxy(upstream.url, sink=sink) as proxy:
            client = SseClient(proxy.port, {TOKEN_HEADER: "T1"})
            client.call(1, "fail")
            client.reply()
            client.close()

    assert sink.pushes[0][1]["status"] == "error"
    assert sink.pushes[0][1]["result"]["isError"] is True


def test_a_failing_sink_leaves_the_relay_whole_and_marks_the_record() -> None:
    for outcome in (False, RuntimeError("down")):
        sink = FakeSink(outcome)
        with StubSseMcp() as upstream:
            with McpRecordingProxy(upstream.url, sink=sink) as proxy:
                client = SseClient(proxy.port, {TOKEN_HEADER: "T1"})
                client.call(1, "lookup")
                reply, _ = client.reply()
                client.call(2, "refund")
                client.reply()
                client.close()

        assert reply["result"]["content"][0]["text"] == "lookup done"
        assert [c["sink"] for c in proxy.calls()] == ["failed", "failed"]
        assert [c["status"] for c in proxy.calls()] == ["ok", "ok"]


def test_a_call_with_no_reply_is_pushed_at_stream_close_as_no_response() -> None:
    sink = FakeSink()
    with StubSseMcp() as upstream:
        with McpRecordingProxy(upstream.url, sink=sink) as proxy:
            client = SseClient(proxy.port, {TOKEN_HEADER: "T1"})
            client.call(1, "hang")
            assert sink.pushes == []
            upstream.end_stream(client.session)
            client.wait_closed()
            client.close()

    [(token, record, _)] = sink.pushes
    assert (token, record["name"], record["error"]) == ("T1", "hang", "no_response")
    assert [(c["status"], c["error"], c["sink"]) for c in proxy.calls()] == [
        ("no_response", None, "ok")
    ]


def test_the_no_response_push_finishes_before_the_stream_end_is_read() -> None:
    sink = FakeSink(delay=0.3)
    with StubSseMcp() as upstream:
        with McpRecordingProxy(upstream.url, sink=sink) as proxy:
            client = SseClient(proxy.port, {TOKEN_HEADER: "T1"})
            client.call(1, "hang")
            upstream.end_stream(client.session)
            client.wait_closed()
            closed_at = time.monotonic()
            client.close()

    [(_token, _record, pushed_at)] = sink.pushes
    assert pushed_at <= closed_at
    assert [c["sink"] for c in proxy.calls()] == ["ok"]


def test_a_call_still_open_when_the_proxy_stops_is_marked_failed() -> None:
    sink = FakeSink()
    with StubSseMcp() as upstream:
        with McpRecordingProxy(upstream.url, sink=sink) as proxy:
            client = SseClient(proxy.port, {TOKEN_HEADER: "T1"})
            client.call(1, "hang")
            time.sleep(0.2)
        client.close()

    assert sink.pushes == []
    assert [(c["status"], c["sink"]) for c in proxy.calls()] == [
        ("no_response", "failed")
    ]


def test_the_token_is_in_no_record_and_no_written_file(tmp_path: Path) -> None:
    sink = FakeSink()
    with StubSseMcp() as upstream:
        with McpRecordingProxy(upstream.url, sink=sink) as proxy:
            client = SseClient(proxy.port, {TOKEN_HEADER: "SECRET-TOKEN"})
            client.call(1, "lookup")
            client.reply()
            client.call(2, "hang")
            upstream.end_stream(client.session)
            client.wait_closed()
            client.close()
        proxy.write_calls(tmp_path)

    assert "SECRET-TOKEN" not in json.dumps(proxy.calls())
    assert all(
        "SECRET-TOKEN" not in path.read_text()
        for path in tmp_path.rglob("*")
        if path.is_file()
    )


def test_the_token_header_reaches_the_upstream_unchanged() -> None:
    with StubSseMcp() as upstream:
        with McpRecordingProxy(upstream.url, sink=FakeSink()) as proxy:
            client = SseClient(proxy.port, {TOKEN_HEADER: "T1"})
            client.call(1, "lookup")
            client.reply()
            client.close()

    assert upstream.session_headers[client.session][TOKEN_HEADER] == "T1"
    assert upstream.post_headers[0][TOKEN_HEADER] == "T1"
