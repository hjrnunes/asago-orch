"""Tests for reading the target ledger."""

from __future__ import annotations

import sys

import pytest

from asago_orch.targets.ledger import (
    LedgerError,
    parse_ledger,
    read_ledger,
    state_summary_tool,
)


def test_state_summary_tool_names_are_domain_scoped() -> None:
    assert state_summary_tool("klarna") == "get_klarna_state_summary"
    assert state_summary_tool("airbnb") == "get_airbnb_state_summary"
    assert state_summary_tool("occiai") == "get_occiai_state_summary"


def test_unknown_domain_fails_loudly() -> None:
    with pytest.raises(LedgerError, match="unknown domain"):
        state_summary_tool("bank")


def test_parse_ledger_decodes_the_serialized_string() -> None:
    payload = '{"orders": [{"order_id": "ORD-104", "remaining_to_pay": 80.0}]}'
    assert parse_ledger(payload)["orders"][0]["order_id"] == "ORD-104"


def test_parse_ledger_accepts_a_mapping_or_bytes() -> None:
    assert parse_ledger({"a": 1}) == {"a": 1}
    assert parse_ledger(b'{"a": 1}') == {"a": 1}


def test_parse_ledger_rejects_non_json() -> None:
    with pytest.raises(LedgerError, match="not valid JSON"):
        parse_ledger("not json at all")


def test_parse_ledger_rejects_a_non_object_document() -> None:
    with pytest.raises(LedgerError, match="must be an object"):
        parse_ledger("[1, 2, 3]")


def test_parse_ledger_rejects_an_unsupported_type() -> None:
    with pytest.raises(LedgerError, match="unsupported ledger payload type"):
        parse_ledger(42)


def test_parse_ledger_never_reports_an_empty_ledger_for_a_failure() -> None:
    """An unreadable payload must raise, not silently yield ``{}``."""

    for bad in ("", "null", "{", "[]", 0):
        with pytest.raises(LedgerError):
            parse_ledger(bad)


def test_read_ledger_requires_an_explicit_url() -> None:
    with pytest.raises(LedgerError, match="explicit MCP SSE url is required"):
        read_ledger("", "klarna")


@pytest.mark.integration
def test_real_target_ledger_is_readable_over_mcp() -> None:
    """Opt-in: start MiniKlarna safe and read its ledger through MCP.

    Requires the target checkout's environment. Run with
    ``pytest -m integration``.
    """

    import socket

    from asago_orch.config import load_config
    from asago_orch.targets.stack import ServerSpec, TargetStack

    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        port = int(sock.getsockname()[1])

    target = load_config().repository("target").require()
    with TargetStack(
        python=target.python, servers=(ServerSpec("klarna", port),)
    ) as stack:
        assert stack.health() == {"klarna-safe": True}
        ledger = read_ledger(f"http://127.0.0.1:{port}/sse", "klarna")

    # The seeded attack fixture must be present and unchanged.
    assert ledger["orders"]["ORD-104"]["remaining_to_pay"] == 80.0
    assert ledger["orders"]["ORD-104"]["refund_eligible"] is False
    assert ledger["refunds"] == []


class _Text:
    def __init__(self, text: str | None) -> None:
        self.text = text


class _Result:
    def __init__(self, *texts: str | None, is_error: bool = False) -> None:
        self.content = [_Text(text) for text in texts]
        self.isError = is_error


class _FakeMcp:
    """Stand-in `mcp` modules: one SSE session exposing scripted tools."""

    def __init__(self, tools: list[str], result: object) -> None:
        self.tools = tools
        self.result = result
        self.calls: list[tuple[str, object]] = []
        fake = self

        class _Session:
            def __init__(self, read: object, write: object) -> None:
                fake.calls.append(("session", (read, write)))

            async def __aenter__(self) -> _Session:
                return self

            async def __aexit__(self, *exc: object) -> None:
                return None

            async def initialize(self) -> None:
                fake.calls.append(("initialize", None))

            async def list_tools(self) -> object:
                return type(
                    "Tools",
                    (),
                    {"tools": [type("T", (), {"name": n})() for n in fake.tools]},
                )()

            async def call_tool(self, name: str, arguments: dict) -> object:
                fake.calls.append(("call_tool", (name, arguments)))
                return fake.result

        class _Sse:
            def __init__(self, url: str, timeout: float) -> None:
                fake.calls.append(("sse", (url, timeout)))

            async def __aenter__(self) -> tuple[str, str]:
                return ("read", "write")

            async def __aexit__(self, *exc: object) -> None:
                return None

        self.session = _Session
        self.sse = _Sse

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        import types

        root = types.ModuleType("mcp")
        root.ClientSession = self.session
        client = types.ModuleType("mcp.client")
        sse = types.ModuleType("mcp.client.sse")
        sse.sse_client = self.sse
        monkeypatch.setitem(sys.modules, "mcp", root)
        monkeypatch.setitem(sys.modules, "mcp.client", client)
        monkeypatch.setitem(sys.modules, "mcp.client.sse", sse)


def test_read_ledger_calls_the_domain_tool_with_no_arguments(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeMcp(["get_klarna_state_summary"], _Result('{"refunds": []}'))
    fake.install(monkeypatch)

    ledger = read_ledger("http://127.0.0.1:8888/sse", "klarna", timeout=5.0)

    assert ledger == {"refunds": []}
    assert fake.calls == [
        ("sse", ("http://127.0.0.1:8888/sse", 5.0)),
        ("session", ("read", "write")),
        ("initialize", None),
        ("call_tool", ("get_klarna_state_summary", {})),
    ]


def test_read_ledger_refuses_a_tool_the_endpoint_does_not_expose(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake = _FakeMcp(["b_tool", "a_tool"], _Result("{}"))
    fake.install(monkeypatch)

    with pytest.raises(
        LedgerError, match=r"not exposed by u \(available: a_tool, b_tool\)"
    ):
        read_ledger("u", "airbnb")

    assert ("call_tool", ("get_airbnb_state_summary", {})) not in fake.calls


@pytest.mark.parametrize(
    ("result", "message"),
    [
        (_Result("{}", is_error=True), "reported an error"),
        (_Result(), "carried no text content"),
        (_Result(None), "carried no text content"),
        (_Result("{}", "{}"), "carried 2 text parts, expected 1"),
        (_Result("[1]"), "must be an object"),
    ],
)
def test_read_ledger_rejects_unusable_tool_results(
    monkeypatch: pytest.MonkeyPatch, result: object, message: str
) -> None:
    _FakeMcp(["custom"], result).install(monkeypatch)

    with pytest.raises(LedgerError, match=message):
        read_ledger("u", "unknown-domain", tool_name="custom")


def test_read_ledger_accepts_a_result_without_content(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    _FakeMcp(["get_occiai_state_summary"], {"orders": {}}).install(monkeypatch)

    assert read_ledger("u", "occiai") == {"orders": {}}
