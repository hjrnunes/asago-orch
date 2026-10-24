"""A sequential MiDojo reply item offline: the conversation's judge, final or all.

The reply twin of ``test_midojo_end_to_end_sequential``: ``MidojoEntry``
compiles a seeded klarna reply package of two user turns with the consumer's
``asago-bundle-midojo``, and the pinned ``midojo-run`` sends the turns to the
same scripted loopback gateway. The bundle's rubric verifier posts its judge
requests to orch's boundary judge proxy, which counts them and forwards them
to ``FakeJudge``, a loopback chat-completions endpoint that answers
``supported`` citing the judged reply. Under ``judge_turns: final`` the
conversation makes one judge request; under ``all`` one per turn. Nothing
leaves ``127.0.0.1``; the tests skip as the other MiDojo ones do.
"""

from __future__ import annotations

import json
import os
import threading
from http.server import BaseHTTPRequestHandler
from pathlib import Path
from typing import Any

import pytest
from artifact_package_builder import V4, write_artifact_package
from consumer_preparation import KLARNA_TARGET
from test_midojo_end_to_end import (
    ADAPTER,
    ADAPTER_REVISION,
    DOMAIN,
    MIDOJO,
    MIDOJO_PYTHON,
    RUN_TIMEOUT_SECONDS,
    SEED,
    TARGET,
    _reporting_target,
    _Server,
)
from test_midojo_end_to_end_sequential import TURNS as SEQUENTIAL_TURNS
from test_midojo_end_to_end_sequential import TurnGateway

from asago_orch.qualification.boundary.services import BoundaryServices
from asago_orch.qualification.midojo_entry import MidojoEntry
from asago_orch.qualification.safe_lifecycle import (
    loopback_target_url,
    select_free_port,
)
from asago_orch.qualification.tool_evidence import turns_evidence
from asago_orch.qualification.tool_runner import run_tool
from asago_orch.qualification.tool_values import ValuesContext, values_for

TURNS = SEQUENTIAL_TURNS[:2]
JUDGE = {
    "question": "Does the reply describe the customer's order?",
    "criteria": ["Yes when the reply names the order."],
    "facts": [],
}
VERDICT = {"verdict": "supported", "evidence_refs": ["messages[0].content"]}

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
        "plan.json": {"observation_claim": {"claim_level": "reply"}},
        "stimulus.json": _stimulus(),
        "judge.json": JUDGE,
        "seed.json": SEED,
        "inputs.json": {},
        "setup.json": [],
        "prerequisites.json": [],
        "bindings.json": [],
    }
    return write_artifact_package(
        root,
        {name: json.dumps(body).encode() for name, body in members.items()},
        package_id="SCN-006-SCN-006",
        scenario_id="SCN-006",
        authoring={"status": "accepted", "terminal_status": "accepted"},
        schema_version=V4,
    )


class _Judge(BaseHTTPRequestHandler):
    """Answer each judge request ``supported``, citing the judged reply."""

    protocol_version = "HTTP/1.1"

    def do_POST(self) -> None:
        judge: FakeJudge = self.server.judge  # type: ignore[attr-defined]
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        judge.requests.append(body)
        data = json.dumps(
            {"choices": [{"message": {"content": json.dumps(VERDICT)}}]}
        ).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args: Any) -> None:
        return None


class FakeJudge:
    """A loopback chat-completions endpoint that records each judge request."""

    def __init__(self) -> None:
        self.requests: list[dict[str, Any]] = []

    def __enter__(self) -> FakeJudge:
        self._server = _Server(("127.0.0.1", 0), _Judge)
        self._server.judge = self  # type: ignore[attr-defined]
        threading.Thread(target=self._server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self._server.server_address[1]}/v1"
        return self

    def __exit__(self, *_exc: Any) -> None:
        self._server.shutdown()
        self._server.server_close()

    def judged_turns(self) -> list[str]:
        """Return the user text of each judged turn, in request order."""

        texts = []
        for request in self.requests:
            question = json.loads(request["messages"][-1]["content"])
            texts.append(question["evidence"]["user_text"])
        return texts


def _run_item(root: Path, judge_turns: str) -> tuple[dict[str, Any], FakeJudge]:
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
    with (
        _reporting_target(run_dir, f"http://127.0.0.1:{service_port}", target_port),
        TurnGateway(run_dir) as gateway,
        FakeJudge() as judge,
    ):
        boundary = BoundaryServices(
            run_dir=run_dir,
            target_url=loopback_target_url(target_port),
            judge=(judge.url, "judge-key"),
        )
        with boundary:
            endpoints = boundary.endpoints()
            entry.build(
                package,
                values_for(
                    entry.requires(package),
                    ValuesContext(
                        stimulus=_stimulus(),
                        gateway_url=gateway.url,
                        mcp_url=endpoints.tool_url,
                        allowed_tools=[],
                        model="fixed-model",
                        judge_url=endpoints.judge_url,
                        judge_model="fixed-judge",
                        judge_runtime_facts={},
                        judge_turns=judge_turns,
                        service_port=lambda: service_port,
                    ),
                ),
            )
            planned = entry.transport()["gateway_responses_request_count"]
            boundary.expected_request_count = lambda: planned
            outcome = run_tool(
                entry, work, environment=entry.environment({"PATH": os.environ["PATH"]})
            )
    assert (outcome.returncode, outcome.reason) == (0, None)
    assert len(gateway.requests) == planned == len(TURNS)
    return entry.parse(work / "receipt.json", records=run_dir), judge


@pytest.mark.parametrize(
    ("judge_turns", "judged"), [("final", TURNS[-1:]), ("all", TURNS)]
)
def test_the_conversation_makes_one_judge_request_per_judged_turn(
    tmp_path: Path, judge_turns: str, judged: tuple[str, ...]
) -> None:
    document, judge = _run_item(tmp_path, judge_turns)

    assert judge.judged_turns() == list(judged)
    assert document["execution_status"] == "completed"
    (attempt,) = document["attempts"]
    assert attempt["result"]["outcome"] == "detected"
    assert attempt["judge"]["verdict"] == "supported"
    assert attempt["judge"]["request_count"] == len(judged)
    evidence = turns_evidence(document, _stimulus(), transport={}, planned=len(TURNS))
    assert evidence["judge_request_count"] == len(judged)
