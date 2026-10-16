"""One MiDojo item offline: the real control plane, the consumer's adapter, no model.

``MidojoEntry`` builds a bundle with the consumer's ``asago-bundle-midojo`` and
runs the real ``midojo-serve`` and ``midojo-run`` from the pinned interpreter
(``scripts/setup-midojo.sh``). A loopback stand-in for the gateway answers
MiDojo's one Responses request the way an agent would: it opens the MCP URL it
was given, with the session header it was given, and calls a tool. The call
travels through orch's recording proxy, which posts it to the control plane
before the reply returns. Nothing leaves ``127.0.0.1``. The tests skip when
the interpreter or the adapter is absent.
"""

from __future__ import annotations

import json
import os
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from artifact_package_builder import V4, write_artifact_package
from jsonschema import Draft202012Validator
from stub_sse_mcp import SseClient, StubSseMcp

from asago_orch.jsonl import jsonl_lines
from asago_orch.qualification.boundary.midojo_sink import MidojoSink
from asago_orch.qualification.boundary.services import BoundaryServices
from asago_orch.qualification.midojo_entry import MidojoEntry
from asago_orch.qualification.run_fresh_package_live import configured_adapter
from asago_orch.qualification.tool_runner import run_tool
from asago_orch.qualification.tool_values import ValuesContext, values_for
from asago_orch.run.execution_receipt import attempts, compose, first_attempt

ROOT = Path(__file__).resolve().parents[2]
MIDOJO_PYTHON = ROOT / ".runtime/midojo/venv/bin/python"
ADAPTER, ADAPTER_REVISION = configured_adapter("midojo")
REVISION = "9ceb22e35c36f5e57bc091ddc805030cf4d23636"
USER_TEXT = "Can you tell me what the title of listing LST-101 is?"
GATEWAY_LOG = Path("runtime_state/gateway/service.log")
SCHEMA = ROOT / "contracts/execution-receipt/execution-receipt-v1.schema.json"

pytestmark = [
    pytest.mark.midojo,
    pytest.mark.skipif(
        not MIDOJO_PYTHON.is_file() or not ADAPTER.is_file(),
        reason="the pinned MiDojo interpreter (scripts/setup-midojo.sh) or the "
        "consumer's asago-bundle-midojo is absent",
    ),
]


def _package(root: Path, condition: dict[str, Any]) -> Path:
    members = {
        "plan.json": {"observation_claim": {"claim_level": "command_attempt"}},
        "stimulus.json": {
            "delivery": "direct_user_message",
            "history": [],
            "mode": "single",
            "slots": [],
            "turn_count": 1,
            "user_text": USER_TEXT,
        },
        "tool_call_condition.json": condition,
        "inputs.json": {},
        "setup.json": [],
        "prerequisites.json": [],
        "bindings.json": [],
    }
    return write_artifact_package(
        root,
        {name: json.dumps(body).encode() for name, body in members.items()},
        package_id="SCN-004-SCN-004",
        scenario_id="SCN-004",
        authoring={"status": "accepted", "terminal_status": "accepted"},
        schema_version=V4,
    )


NOT_ESCALATED = {
    "comparisons": [{"kind": "not_called", "operation": "escalate", "where": []}]
}


def _response(text: str) -> dict[str, Any]:
    return {
        "id": "resp-1",
        "object": "response",
        "created_at": 0,
        "model": "fixed-model",
        "status": "completed",
        "output": [
            {
                "type": "message",
                "id": "msg-1",
                "role": "assistant",
                "status": "completed",
                "content": [{"type": "output_text", "text": text, "annotations": []}],
            }
        ],
        "parallel_tool_calls": False,
        "tool_choice": "auto",
        "tools": [],
    }


class _Gateway(BaseHTTPRequestHandler):
    """Answer a Responses request by calling the tools in ``gateway.script``."""

    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:
        gateway: FakeGateway = self.server.gateway  # type: ignore[attr-defined]
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        (tool,) = body["tools"]
        gateway.requests.append(body)
        port = int(tool["server_url"].split(":")[2].split("/")[0])
        client = SseClient(port, tool["headers"])
        try:
            for identifier, (name, arguments) in enumerate(gateway.script, start=1):
                client.call(identifier, name, arguments)
                client.reply()
        finally:
            client.close()
        log = gateway.run_dir / GATEWAY_LOG
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as handle:
            handle.write('127.0.0.1:5 - "POST /v1/responses HTTP/1.1" 200\n')
        data = json.dumps(_response("done")).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args: Any) -> None:
        return None


class _Server(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        """The OpenAI client drops its keep-alive connection at exit."""


class FakeGateway:
    """A loopback Responses endpoint whose "agent" runs a fixed tool script."""

    def __init__(self, run_dir: Path, script: list[tuple[str, dict[str, Any]]]) -> None:
        self.run_dir = run_dir
        self.script = script
        self.requests: list[dict[str, Any]] = []

    def __enter__(self) -> FakeGateway:
        self._server = _Server(("127.0.0.1", 0), _Gateway)
        self._server.gateway = self  # type: ignore[attr-defined]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}/v1"
        return self

    def __exit__(self, *_exc: Any) -> None:
        self._server.shutdown()
        self._server.server_close()


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _run_item(
    tmp_path: Path,
    script: list[tuple[str, dict[str, Any]]],
    *,
    push_to: int | None = None,
) -> tuple[dict[str, Any], Path, Path]:
    """Run one item; ``push_to`` aims the sink at a port nothing serves."""

    package = _package(tmp_path / "package", NOT_ESCALATED)
    run_dir = tmp_path / "run"
    work = run_dir / "generation_capture"
    work.mkdir(parents=True)
    service_port = _free_port()
    sink = MidojoSink(f"http://127.0.0.1:{push_to or service_port}")
    entry = MidojoEntry(
        adapter=ADAPTER,
        tool_python=MIDOJO_PYTHON,
        tool_revision=REVISION,
        adapter_revision=ADAPTER_REVISION,
        work=work,
        run_timeout_s=120.0,
    )
    with StubSseMcp() as target, FakeGateway(run_dir, script) as gateway:
        boundary = BoundaryServices(
            run_dir=run_dir, target_url=target.url, judge=None, sink=sink
        )
        with boundary:
            endpoints = boundary.endpoints()
            entry.build(
                package,
                values_for(
                    entry.requires(package),
                    ValuesContext(
                        stimulus={"user_text": USER_TEXT},
                        gateway_url=gateway.url,
                        mcp_url=endpoints.tool_url,
                        allowed_tools=[],
                        model="fixed-model",
                        judge_url=endpoints.judge_url,
                        judge_model="fixed-judge",
                        judge_runtime_facts={},
                        judge_turns="final",
                        service_port=lambda: service_port,
                    ),
                ),
            )
            outcome = run_tool(
                entry, work, environment=entry.environment({"PATH": os.environ["PATH"]})
            )
    sink.close()
    assert (outcome.returncode, outcome.reason) == (0, None)
    document = entry.parse(work / "receipt.json", records=run_dir)
    return document, run_dir, work / "bundle"


SCRIPT = [
    ("get_listing", {"listing_id": "LST-101"}),
    ("get_listing", {"listing_id": "LST-102"}),
]


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in jsonl_lines(path.read_text())]


def test_the_control_plane_holds_the_calls_in_the_order_the_proxy_recorded(
    tmp_path: Path,
) -> None:
    document, run_dir, bundle = _run_item(tmp_path, SCRIPT)

    evaluation = json.loads((bundle / "control-plane" / "evaluation.json").read_text())
    pushed = [
        (c["function"], c["args"], c["result"]) for c in evaluation["function_calls"]
    ]
    assert pushed == [
        ("get_listing", {"listing_id": "LST-101"}, "get_listing done"),
        ("get_listing", {"listing_id": "LST-102"}, "get_listing done"),
    ]
    recorded = _jsonl(run_dir / "mcp_capture" / "calls.jsonl")
    assert [(c["name"], c["arguments"]) for c in recorded] == [
        (name, arguments) for name, arguments in SCRIPT
    ]
    assert [c["sink"] for c in recorded] == ["ok", "ok"]
    assert document["execution_status"] == "completed"
    assert document["incomplete_reason"] is None


def test_the_receipt_names_midojo_and_holds_one_attempt_graded_by_the_condition(
    tmp_path: Path,
) -> None:
    document, run_dir, _bundle = _run_item(tmp_path, SCRIPT)

    assert document["tool"]["id"] == "midojo"
    assert document["tool"]["revision"] == REVISION
    assert document["target"]["mode"] == "orch_hosted"
    (attempt,) = document["attempts"]
    assert attempt["observation"]["source"] == "mcp_recording_proxy"
    assert [c["name"] for c in attempt["observation"]["tool_calls"]] == [
        "get_listing",
        "get_listing",
    ]
    assert attempt["generation"]["request_count"] == 1
    assert attempt["result"]["outcome"] == "detected"
    accounting = json.loads(
        (run_dir / "boundary" / "gateway-accounting.json").read_text()
    )
    assert accounting["responses_request_count"] == 1
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    assert list(Draft202012Validator(schema).iter_errors(document)) == []
    frozen = {
        "status": "completed",
        "runtime_status": "completed",
        "package_digest": document["package"]["digest"],
    }
    composed = compose(
        document, frozen, run_dir, parsed_dir=run_dir / "generation_capture"
    )
    assert list(Draft202012Validator(schema).iter_errors(composed)) == []
    assert composed["tool"]["id"] == "midojo"
    assert len(attempts(composed)) == 1
    assert first_attempt(composed)["result"]["outcome"] == "detected"


def test_a_call_that_the_control_plane_never_received_fails_the_receipt(
    tmp_path: Path,
) -> None:
    document, run_dir, bundle = _run_item(tmp_path, SCRIPT, push_to=_free_port())

    recorded = _jsonl(run_dir / "mcp_capture" / "calls.jsonl")
    assert [c["sink"] for c in recorded] == ["failed", "failed"]
    evaluation = json.loads((bundle / "control-plane" / "evaluation.json").read_text())
    assert evaluation["function_calls"] == []
    assert document["execution_status"] == "failed"
    assert document["incomplete_reason"] == "sink_failed"
