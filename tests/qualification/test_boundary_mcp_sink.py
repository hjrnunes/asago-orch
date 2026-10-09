"""The recording proxy's call sink: a tool-neutral hook that sees settled calls."""

from __future__ import annotations

from pathlib import Path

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
