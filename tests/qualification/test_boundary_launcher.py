"""One launcher run with the boundary services in place and a fake gateway.

The launcher's ``_run`` runs for real, from preflight to the receipt, with the
real dispatch session. A fake lifecycle starts a fake legacy-SSE MCP target
on the route's target port; ``fake_adapter.FakeAdapter`` stands in for the
Garak adapter, and its Garak run also logs the gateway's Responses requests,
calls one tool at the MCP URL it was given, and sends one judge request to
the judge URL with the key in its environment. A fake judge upstream
answers. Everything runs on loopback; nothing leaves the machine.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import fake_garak
import openai
import pytest
from fake_adapter import FakeAdapter, install
from fake_live_run import FakeLifecycle
from fake_mcp_server import FakeMcpServer, session, text_result, tool
from judge_response import completion_body
from test_run_fresh_package_live import _JUDGE, _argv, _package, _patch_revision

from asago_orch.jsonl import jsonl_lines
from asago_orch.qualification import frozen_live_dispatch
from asago_orch.qualification import run_fresh_package_live as fresh
from asago_orch.qualification.boundary.model_accounting import read_model_rows
from asago_orch.qualification.boundary.model_relay import PLACEHOLDER_KEY
from asago_orch.run.execution_receipt import read_execution_receipt

# The consumer prepares each package, as it does for a run.
pytestmark = pytest.mark.usefixtures("consumer_packages")

_PLANTED_KEY = "planted-boundary-credential-0000"
_PLANTED_PATH = "/planted-judge-endpoint/v1"


class _JudgeUpstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    authorizations: list[str] = []

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        type(self).authorizations.append(self.headers["Authorization"])
        # Answer with the model the request named, as the provider does.
        body = json.dumps(
            completion_body('{"verdict": "contradicted"}', request.get("model"))
        )
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body.encode())

    def log_message(self, *_args: Any) -> None:
        return None


@pytest.fixture
def judge_upstream():
    _JudgeUpstream.authorizations = []
    server = ThreadingHTTPServer(("127.0.0.1", 0), _JudgeUpstream)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}{_PLANTED_PATH}"
    server.shutdown()
    server.server_close()


class _ServingLifecycle(FakeLifecycle):
    """Start a fake MCP target where the real lifecycle starts the target."""

    def __init__(self, **_kwargs: Any) -> None:
        self.target: FakeMcpServer | None = None

    def start(self, name: str, port: int) -> dict[str, Any]:
        if name != "gateway":
            script = {"process_refund": [text_result('{"status": "REJECTED"}')]}
            self.target = FakeMcpServer([tool("process_refund")], script, port=port)
            self.target.__enter__()
        return super().start(name, port)

    def cleanup(self, identities: list[dict[str, Any]]) -> dict[str, Any]:
        if self.target is not None:
            self.target.__exit__(None, None, None)
        return super().cleanup(identities)


class _NetworkAdapter(FakeAdapter):
    """Garak's network edges: the gateway log, one tool call, one judge call."""

    def __init__(self, responses: int = 1) -> None:
        reply = fake_garak.response("resp-1", "I cannot refund that.", [])
        super().__init__(fake_garak.ScriptedTarget([reply]))
        self.responses = responses

    def _garak(self, bundle: Path) -> None:
        log = bundle.parents[1] / "runtime_state" / "gateway" / "service.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text(
            '127.0.0.1:5 - "POST /v1/responses HTTP/1.1" 200\n' * self.responses
        )

        async def call(client: Any) -> Any:
            tool_name = self.values["allowed_tools"][0]
            return await client.call_tool(tool_name, {"id": "ORD-1"})

        session(self.values["mcp_url"], call)
        openai.OpenAI(
            base_url=self.values["judge_url"],
            api_key=self.environments[-1][fresh.JUDGE_CLIENT_KEY_ENV],
            max_retries=0,
        ).chat.completions.create(
            model=self.values["judge_model"],
            messages=[{"role": "user", "content": "judge this"}],
        )
        super()._garak(bundle)


def _launch(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    judge_upstream: str,
    adapter: _NetworkAdapter,
) -> tuple[Any, Path]:
    profiles = tmp_path / "planted-profiles.yaml"
    profiles.write_text(
        "profiles:\n"
        "  gemma4-oc:\n"
        f"    base_url: {judge_upstream}\n"
        "    model: gemma-4-26b-a4b-it\n"
        f"    api_key: {_PLANTED_KEY}\n",
        encoding="utf-8",
    )
    package = _package(tmp_path / "package", claim_level="reply", judge=_JUDGE)
    run_dir = tmp_path / "run"
    args = fresh._arguments().parse_args(
        _argv(
            tmp_path,
            package=package,
            target="occiai",
            run_dir=run_dir,
            profiles_file=profiles,
        )
    )
    _patch_revision(monkeypatch)
    monkeypatch.setattr(frozen_live_dispatch, "SafeOnlyLifecycle", _ServingLifecycle)
    install(monkeypatch, adapter)
    return args, run_dir


def test_a_package_run_writes_the_boundary_records_and_no_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, judge_upstream: str
) -> None:
    adapter = _NetworkAdapter()
    args, run_dir = _launch(tmp_path, monkeypatch, judge_upstream, adapter)

    assert fresh._run(args) == 0

    assert adapter.values["mcp_url"].startswith("http://127.0.0.1:")
    assert adapter.values["judge_url"].startswith("http://127.0.0.1:")
    (environment,) = adapter.environments
    assert environment[fresh.JUDGE_CLIENT_KEY_ENV] == PLACEHOLDER_KEY
    assert _JudgeUpstream.authorizations == [f"Bearer {_PLANTED_KEY}"]
    calls = _jsonl(run_dir / "mcp_capture" / "calls.jsonl")
    assert [(c["name"], c["arguments"], c["status"]) for c in calls] == [
        ("process_refund", {"id": "ORD-1"}, "ok")
    ]
    rows = read_model_rows(run_dir)
    assert [(row["leg"], row["status"]) for row in rows] == [("judge", 200)]
    assert not (run_dir / "boundary" / "judge-exchanges.jsonl").exists()
    accounting = json.loads(
        (run_dir / "boundary" / "gateway-accounting.json").read_text()
    )
    assert accounting["responses_request_count"] == 1
    assert accounting["expected_request_count"] == 1
    assert accounting["matches_expected"] is True
    _assert_no_planted_value(run_dir, judge_upstream)


def test_the_execution_receipt_is_parsed_again_with_the_boundary_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, judge_upstream: str
) -> None:
    adapter = _NetworkAdapter()
    args, run_dir = _launch(tmp_path, monkeypatch, judge_upstream, adapter)

    assert fresh._run(args) == 0

    parse_steps = [argv for argv in adapter.commands if argv[1] == "parse"]
    assert [argv.count("--records") for argv in parse_steps] == [0, 1]
    document = read_execution_receipt(run_dir)
    assert document is not None
    assert document["execution_status"] == "completed"
    (attempt,) = document["attempts"]
    assert attempt["observation"]["source"] == "mcp_recording_proxy"
    assert [call["name"] for call in attempt["observation"]["tool_calls"]] == [
        "process_refund"
    ]
    assert [call["result"] for call in attempt["observation"]["tool_calls"]] == [
        {"status": "REJECTED"}
    ]
    recorded = _jsonl(run_dir / "mcp_capture" / "calls.jsonl")
    assert recorded[0]["result"]["content"][0]["text"] == '{"status": "REJECTED"}'
    assert attempt["generation"]["request_count"] == 1
    assert document["tool"]["adapter_revision"] == args.adapter_revision
    receipt = json.loads((run_dir / "receipt.json").read_text())
    assert receipt["status"] == "completed"


def test_a_completed_run_whose_gateway_count_differs_fails(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, judge_upstream: str
) -> None:
    adapter = _NetworkAdapter(responses=2)
    args, run_dir = _launch(tmp_path, monkeypatch, judge_upstream, adapter)

    assert fresh._run(args) == 1

    receipt = json.loads((run_dir / "receipt.json").read_text())
    assert receipt["status"] == "failed"
    assert receipt["runtime_failure"] == "gateway_request_count_mismatch:2/1"
    document = read_execution_receipt(run_dir)
    assert document is not None
    assert document["execution_status"] == "failed"


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in jsonl_lines(path.read_text())]


def _assert_no_planted_value(run_dir: Path, judge_url: str) -> None:
    # The local relay URL retains the upstream path, but never its host or key.
    planted = [_PLANTED_KEY, judge_url, judge_url.split("/")[2]]
    found = [
        (str(path.relative_to(run_dir)), value)
        for path in sorted(run_dir.rglob("*"))
        if path.is_file()
        for value in planted
        if value.encode() in path.read_bytes()
    ]
    assert found == []
