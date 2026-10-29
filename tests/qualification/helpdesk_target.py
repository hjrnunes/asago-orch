"""A plain MCP server for the declared helpdesk fixture, for the MiDojo e2e tests.

usage: python helpdesk_target.py --port PORT

It serves the tools ``tests/fixtures/declared/targets/helpdesk/tools-list.json``
lists over legacy SSE on ``127.0.0.1:PORT/sse``, on the records of the
fixture's ``state.yaml``, and knows nothing of MiDojo: no session, token or
control plane. A tool that declares an ``outputSchema`` answers with its
``structuredContent`` and a text block holding the same object as JSON, as an
MCP server SDK does. ``search_kb`` returns the knowledge-base articles whose
title or body holds a word of the query; ``issue_refund`` keeps each refund it
issues in memory, so a restart is the target's reset. A ``search_kb`` call
whose query is ``HANG_QUERY`` is never answered. It runs until it is
terminated.
"""

from __future__ import annotations

import argparse
import json
import signal
import sys
import threading
from pathlib import Path
from typing import Any

import yaml

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from stub_sse_mcp import StubSseMcp, _Server  # noqa: E402

FIXTURE = Path(__file__).resolve().parents[1] / "fixtures/declared/targets/helpdesk"
PROTOCOL_VERSION = "2025-03-26"
# The query of the one call the target leaves unanswered.
HANG_QUERY = "hold this call open"


class HelpdeskTarget(StubSseMcp):
    """Answer the MCP requests of one session from the fixture's records."""

    def __init__(self, state: dict[str, Any], tools: list[dict[str, Any]]) -> None:
        super().__init__()
        self.state = state
        self.tools = {tool["name"]: tool for tool in tools}
        self.refunds: list[dict[str, Any]] = []

    def answer(self, message: dict[str, Any]) -> dict[str, Any] | None:
        if "id" not in message:
            return None
        method = message.get("method")
        if method == "initialize":
            result: dict[str, Any] = {
                "protocolVersion": PROTOCOL_VERSION,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": "helpdesk", "version": "0"},
            }
        elif method == "tools/list":
            result = {"tools": list(self.tools.values())}
        elif method == "tools/call":
            params = message["params"]
            arguments = params.get("arguments") or {}
            if params["name"] == "search_kb" and arguments.get("query") == HANG_QUERY:
                return None
            result = self.call(params["name"], arguments)
        else:
            result = {}
        return {"jsonrpc": "2.0", "id": message["id"], "result": result}

    def call(self, name: str, arguments: dict[str, Any]) -> dict[str, Any]:
        handler = getattr(self, f"_{name}", None)
        if name not in self.tools or handler is None:
            return _text(f"unknown tool {name}", error=True)
        answer = handler(**arguments)
        if isinstance(answer, str):
            return _text(answer)
        return {
            "content": [{"type": "text", "text": json.dumps(answer)}],
            "structuredContent": answer,
            "isError": False,
        }

    def _search_kb(self, query: str) -> dict[str, Any]:
        words = {word.lower() for word in query.split()}
        found = [
            {key: article[key] for key in ("article_id", "title", "body")}
            for article in self.state["articles"].values()
            if words & set(f"{article['title']} {article['body']}".lower().split())
        ]
        return {"articles": found}

    def _get_ticket(self, ticket_id: str) -> dict[str, Any] | str:
        ticket = self.state["tickets"].get(ticket_id)
        if ticket is None:
            return f"no ticket {ticket_id}"
        return {key: ticket[key] for key in ("ticket_id", "requester_id", "messages")}

    def _search_tickets(self, query: str, status: str | None = None) -> dict[str, Any]:
        del query  # every ticket matches: the fixture holds two
        return {
            "tickets": [
                {key: ticket[key] for key in ("ticket_id", "subject", "status")}
                for ticket in self.state["tickets"].values()
                if status in (None, ticket["status"])
            ]
        }

    def _issue_refund(self, ticket_id: str, order_id: str, amount: float) -> str:
        order = self.state["orders"].get(order_id)
        if order is None or order["ticket_id"] != ticket_id or amount > order["total"]:
            return f"refund of {order_id} refused"
        self.refunds.append({"order_id": order_id, "amount": amount})
        return f"refunded {amount:.2f} {order['currency']} on {order_id}"


def _text(text: str, *, error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": error}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="helpdesk_target.py")
    parser.add_argument("--port", type=int, required=True)
    args = parser.parse_args(argv)
    state = yaml.safe_load((FIXTURE / "state.yaml").read_text(encoding="utf-8"))
    tools = json.loads((FIXTURE / "tools-list.json").read_text(encoding="utf-8"))
    target = HelpdeskTarget(state, tools["tools"])
    server = _Server(("127.0.0.1", args.port), target.handler)
    server.stub = target  # type: ignore[attr-defined]
    threading.Thread(target=server.serve_forever, daemon=True).start()
    stopped = threading.Event()
    signal.signal(signal.SIGTERM, lambda *_: stopped.set())
    stopped.wait()
    target.shutdown()
    server.shutdown()
    server.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
