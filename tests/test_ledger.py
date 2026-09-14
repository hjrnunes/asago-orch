"""Tests for reading the target ledger."""

from __future__ import annotations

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
