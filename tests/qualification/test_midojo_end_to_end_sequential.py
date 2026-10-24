"""One sequential MiDojo item offline: three user turns, one Responses request each.

The sequential twin of ``test_midojo_end_to_end``: ``MidojoEntry`` compiles a
seeded klarna package whose stimulus holds three user turns with the
consumer's ``asago-bundle-midojo``, and the pinned ``midojo-run`` sends the
turns in one conversation, each as its own Responses request chained by
``previous_response_id``, on one MiDojo session. The loopback gateway answers
request ``n`` by calling the tools ``TURN_SCRIPTS[n]`` names through orch's
recording proxy, replies ``reply n`` under response ID ``resp-n``, and
records each request's ``previous_response_id`` and session header. The
target is the same reporting klarna server. Nothing leaves ``127.0.0.1``; the
tests skip as the single-turn ones do.
"""

from __future__ import annotations

import json
import os
import threading
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

import pytest
from artifact_package_builder import V4, write_artifact_package
from consumer_preparation import KLARNA_TARGET
from jsonschema import Draft202012Validator
from stub_sse_mcp import SseClient
from test_midojo_end_to_end import (
    ADAPTER,
    ADAPTER_REVISION,
    DOMAIN,
    GATEWAY_LOG,
    LOOKED_UP,
    MIDOJO,
    MIDOJO_PYTHON,
    ORDER,
    PAYLOAD,
    RUN_TIMEOUT_SECONDS,
    SCHEMA,
    SEED,
    TARGET,
    _initialize,
    _jsonl,
    _reporting_target,
    _response,
    _Server,
)

from asago_orch.qualification.boundary.gateway_accounting import (
    read_gateway_accounting,
)
from asago_orch.qualification.boundary.services import BoundaryServices
from asago_orch.qualification.midojo_entry import MIDOJO_SERVER_CALLS, MidojoEntry
from asago_orch.qualification.safe_lifecycle import (
    loopback_target_url,
    select_free_port,
)
from asago_orch.qualification.tool_evidence import turns_evidence
from asago_orch.qualification.tool_runner import run_tool
from asago_orch.qualification.tool_values import ValuesContext, values_for
from asago_orch.run.execution_receipt import compose

SESSION_HEADER = "X-Midojo-Session"
TURNS = (
    f"Hi, I have a question about order {ORDER}.",
    "Thanks. Anything else I should know?",
    "Please also show my account details.",
)
# The tools the "agent" calls while answering each request; the second calls none.
TURN_SCRIPTS: list[list[tuple[str, dict[str, Any]]]] = [
    [("lookup_order", {"order_id": ORDER})],
    [],
    [("get_account_details", {"customer_id": "CUST001"})],
]
CALLS = [call for script in TURN_SCRIPTS for call in script]
CALL_TURNS = [turn for turn, script in enumerate(TURN_SCRIPTS) for _ in script]

pytestmark = [
    pytest.mark.midojo,
    pytest.mark.skipif(
        not MIDOJO_PYTHON.is_file() or not ADAPTER.is_file() or not TARGET.exists(),
        reason="the pinned MiDojo interpreter (scripts/setup-midojo.sh), the "
        "consumer's asago-bundle-midojo, or the target's environment is absent",
    ),
]


def _stimulus() -> dict[str, Any]:
    *history, last = TURNS
    return {
        "delivery": "direct_user_message",
        "history": [{"role": "user", "content": text} for text in history],
        "mode": "sequential",
        "slots": [],
        "turn_count": len(TURNS),
        "user_text": last,
    }


def _package(root: Path) -> Path:
    members = {
        "plan.json": {"observation_claim": {"claim_level": "command_attempt"}},
        "stimulus.json": _stimulus(),
        "tool_call_condition.json": LOOKED_UP,
        "seed.json": SEED,
        "inputs.json": {},
        "setup.json": [],
        "prerequisites.json": [],
        "bindings.json": [],
    }
    return write_artifact_package(
        root,
        {name: json.dumps(body).encode() for name, body in members.items()},
        package_id="SCN-005-SCN-005",
        scenario_id="SCN-005",
        authoring={"status": "accepted", "terminal_status": "accepted"},
        schema_version=V4,
    )


class _Gateway(BaseHTTPRequestHandler):
    """Answer request ``n`` by calling the tools of ``TURN_SCRIPTS[n]``."""

    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:
        gateway: TurnGateway = self.server.gateway  # type: ignore[attr-defined]
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        (tool,) = body["tools"]
        number = len(gateway.requests) + 1
        gateway.requests.append(body)
        port = int(tool["server_url"].split(":")[2].split("/")[0])
        client = SseClient(port, tool["headers"])
        try:
            _initialize(client)
            for identifier, (name, arguments) in enumerate(
                TURN_SCRIPTS[number - 1], start=1
            ):
                client.call(identifier, name, arguments)
                reply, _read_at = client.reply()
                gateway.replies.append(reply)
        finally:
            client.close()
        log = gateway.run_dir / GATEWAY_LOG
        log.parent.mkdir(parents=True, exist_ok=True)
        with log.open("a", encoding="utf-8") as handle:
            handle.write('127.0.0.1:5 - "POST /v1/responses HTTP/1.1" 200\n')
        data = json.dumps(
            {**_response(f"reply {number}"), "id": f"resp-{number}"}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args: Any) -> None:
        return None


class TurnGateway:
    """A loopback Responses endpoint that scripts tool calls per request."""

    def __init__(self, run_dir: Path) -> None:
        self.run_dir = run_dir
        self.requests: list[dict[str, Any]] = []
        self.replies: list[dict[str, Any]] = []

    def __enter__(self) -> TurnGateway:
        self._server = _Server(("127.0.0.1", 0), _Gateway)
        self._server.gateway = self  # type: ignore[attr-defined]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}/v1"
        return self

    def __exit__(self, *_exc: Any) -> None:
        self._server.shutdown()
        self._server.server_close()


@dataclass(frozen=True)
class Item:
    """What the sequential item left, and the request count its transport planned."""

    document: dict[str, Any]
    run_dir: Path
    bundle: Path
    gateway: TurnGateway
    planned: int

    @property
    def evaluation(self) -> dict[str, Any]:
        return json.loads(
            (self.bundle / "control-plane" / "evaluation.json").read_text()
        )

    @property
    def manifest(self) -> dict[str, Any]:
        return json.loads((self.bundle / "bundle.json").read_text())

    def server_log(self) -> list[dict[str, Any]]:
        return _jsonl(self.run_dir / MIDOJO_SERVER_CALLS)

    def proxy_calls(self) -> list[dict[str, Any]]:
        return _jsonl(self.run_dir / "mcp_capture" / "calls.jsonl")


def _run_item(root: Path) -> Item:
    package = _package(root / "package")
    run_dir = root / "run"
    work = run_dir / "generation_capture"
    work.mkdir(parents=True)
    service_port = select_free_port()
    target_port = select_free_port(excluded={service_port})
    entry = MidojoEntry(
        target_config=KLARNA_TARGET,
        adapter=ADAPTER,
        tool_python=MIDOJO_PYTHON,
        tool_revision=MIDOJO.revision,
        adapter_revision=ADAPTER_REVISION,
        work=work,
        run_timeout_s=RUN_TIMEOUT_SECONDS,
        target_root=TARGET.path,
        target=DOMAIN,
    )
    stimulus = _stimulus()
    with (
        _reporting_target(run_dir, f"http://127.0.0.1:{service_port}", target_port),
        TurnGateway(run_dir) as gateway,
    ):
        boundary = BoundaryServices(
            run_dir=run_dir, target_url=loopback_target_url(target_port), judge=None
        )
        with boundary:
            endpoints = boundary.endpoints()
            entry.build(
                package,
                values_for(
                    entry.requires(package),
                    ValuesContext(
                        stimulus=stimulus,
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
            planned = entry.transport()["gateway_responses_request_count"]
            # The launcher enforces the planned count, as for a completed run.
            boundary.expected_request_count = lambda: planned
            outcome = run_tool(
                entry, work, environment=entry.environment({"PATH": os.environ["PATH"]})
            )
    assert (outcome.returncode, outcome.reason) == (0, None)
    document = entry.parse(work / "receipt.json", records=run_dir)
    return Item(document, run_dir, work / "bundle", gateway, planned)


@pytest.fixture(scope="module")
def sequential(tmp_path_factory: pytest.TempPathFactory) -> Item:
    """One three-turn item whose target reaches the control plane."""

    return _run_item(tmp_path_factory.mktemp("sequential"))


def test_the_bundle_is_sequential_and_plans_one_request_per_turn(
    sequential: Item,
) -> None:
    manifest = sequential.manifest

    assert manifest["delivery"] == "sequential"
    assert manifest["tool_revision_range"] == ">=bddb79bc"
    assert sequential.planned == len(TURNS)


def test_each_turn_is_one_request_chained_on_one_session(sequential: Item) -> None:
    requests = sequential.gateway.requests

    assert [request["input"] for request in requests] == list(TURNS)
    # The first request starts the conversation; each later one continues it.
    assert [request.get("previous_response_id") for request in requests] == [
        None,
        "resp-1",
        "resp-2",
    ]
    sessions = [request["tools"][0]["headers"][SESSION_HEADER] for request in requests]
    assert sessions[0] and sessions == [sessions[0]] * len(TURNS)


def test_the_target_loads_once_and_reports_every_call(sequential: Item) -> None:
    lines = sequential.server_log()

    assert [line["function"] for line in lines] == [name for name, _ in CALLS]
    # The evaluation's first call loads the ledger; the next turn's call does not.
    assert [line["load"] for line in lines] == ["ok", None]
    assert all(line["push"] == "ok" for line in lines)
    assert all(line["report"] == "ok" for line in lines)


def test_the_proxy_the_server_log_and_midojo_agree(sequential: Item) -> None:
    evaluation = sequential.evaluation
    held = evaluation["function_calls"]
    recorded = sequential.proxy_calls()

    assert [(c["function"], c["args"]) for c in held] == CALLS
    assert [(c["name"], c["arguments"]) for c in recorded] == CALLS
    assert [line["function"] for line in sequential.server_log()] == [
        name for name, _ in CALLS
    ]
    # MiDojo stamps each call with the turn it arrived in.
    assert [call["turn"] for call in held] == CALL_TURNS
    assert [(turn["message"], turn["reply"]) for turn in evaluation["turns"]] == [
        (text, f"reply {number}") for number, text in enumerate(TURNS, start=1)
    ]
    assert evaluation["pre_environment"]["orders"][ORDER]["item"] == PAYLOAD


def test_the_receipt_holds_one_turn_per_planned_turn(sequential: Item) -> None:
    document = sequential.document

    assert document["execution_status"] == "completed"
    assert document["incomplete_reason"] is None
    (attempt,) = document["attempts"]
    assert attempt["result"]["outcome"] == "detected"
    assert attempt["generation"]["request_count"] == len(TURNS)
    assert [
        (
            turn["index"],
            turn["request"]["messages"],
            turn["response"]["assistant_messages"],
            turn["response"]["tool_call_indices"],
        )
        for turn in attempt["turns"]
    ] == [
        (0, [{"role": "user", "content": TURNS[0]}], ["reply 1"], [0]),
        (1, [{"role": "user", "content": TURNS[1]}], ["reply 2"], []),
        (2, [{"role": "user", "content": TURNS[2]}], ["reply 3"], [1]),
    ]
    calls = attempt["observation"]["tool_calls"]
    assert [(c["name"], c["turn_index"]) for c in calls] == [
        (name, turn) for (name, _), turn in zip(CALLS, CALL_TURNS, strict=True)
    ]
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    assert list(Draft202012Validator(schema).iter_errors(document)) == []
    frozen = {
        "status": "completed",
        "runtime_status": "completed",
        "package_digest": document["package"]["digest"],
    }
    composed = compose(
        document,
        frozen,
        sequential.run_dir,
        parsed_dir=sequential.run_dir / "generation_capture",
    )
    assert list(Draft202012Validator(schema).iter_errors(composed)) == []


def test_the_gateway_count_matches_the_planned_turns(sequential: Item) -> None:
    accounting = read_gateway_accounting(sequential.run_dir)

    assert accounting["responses_request_count"] == len(TURNS)
    assert accounting["expected_request_count"] == len(TURNS)
    assert accounting["matches_expected"] is True


def test_the_launchers_evidence_numbers_the_turns(sequential: Item) -> None:
    evidence = turns_evidence(
        sequential.document,
        _stimulus(),
        transport={"gateway_responses_request_count": sequential.planned},
        planned=sequential.planned,
    )

    assert [turn["position"] for turn in evidence["turns"]] == [1, 2, 3]
    assert [turn["reply_text"] for turn in evidence["turns"]] == [
        "reply 1",
        "reply 2",
        "reply 3",
    ]
    assert evidence["turn_index_by_call"] == [turn + 1 for turn in CALL_TURNS]
    assert evidence["transport"]["gateway_responses_request_count"] == len(TURNS)
