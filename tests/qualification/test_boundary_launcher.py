"""One launcher run with the boundary services in place and a fake gateway.

The launcher's ``_run`` runs for real, from preflight to the receipt, with the
real dispatch session. A fake lifecycle starts a fake legacy-SSE MCP target
on the route's target port; a fake gateway stands in for the Garak child: it
logs one Responses request, calls one tool at the tool block's URL, and sends
one judge request with the judge settings the child receives. A fake judge
upstream answers. Everything runs on loopback; nothing leaves the machine.
"""

from __future__ import annotations

import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import openai
import pytest
from fake_live_run import FakeLifecycle
from fake_mcp_server import FakeMcpServer, session, text_result, tool
from test_run_fresh_package_live import _JUDGE, _argv, _package, _patch_revision

from asago_orch.qualification import frozen_live_dispatch
from asago_orch.qualification import run_fresh_package_live as fresh
from asago_orch.qualification.boundary.judge_proxy import (
    PLACEHOLDER_KEY,
    completion_body,
)
from asago_orch.qualification.garak_child import JUDGE_API_KEY_ENV, JUDGE_BASE_URL_ENV

_PLANTED_KEY = "planted-boundary-credential-0000"
_PLANTED_PATH = "/planted-judge-endpoint/v1"


class _JudgeUpstream(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    authorizations: list[str] = []

    def do_POST(self) -> None:
        self.rfile.read(int(self.headers["Content-Length"]))
        type(self).authorizations.append(self.headers["Authorization"])
        body = json.dumps(completion_body('{"verdict": "contradicted"}', "m"))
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
            script = {"process_refund": [text_result('{"status": "REFUSED"}')]}
            self.target = FakeMcpServer([tool("process_refund")], script, port=port)
            self.target.__enter__()
        return super().start(name, port)

    def cleanup(self, identities: list[dict[str, Any]]) -> dict[str, Any]:
        if self.target is not None:
            self.target.__exit__(None, None, None)
        return super().cleanup(identities)


def _fake_gateway(children: list[dict[str, Any]]):
    def child(command: list[str], request: dict[str, Any], **kwargs: Any):
        children.append({"request": request, "env": kwargs["env"]})
        run_dir = Path(kwargs["capture_dir"]).parent
        log = run_dir / "runtime_state" / "gateway" / "service.log"
        log.parent.mkdir(parents=True, exist_ok=True)
        log.write_text('127.0.0.1:5 - "POST /v1/responses HTTP/1.1" 200\n')
        block = request["tools"][0]

        async def call(client: Any) -> Any:
            return await client.call_tool(block["allowed_tools"][0], {"id": "ORD-1"})

        session(block["server_url"], call)
        env = kwargs["env"]
        openai.OpenAI(
            base_url=env[JUDGE_BASE_URL_ENV],
            api_key=env[JUDGE_API_KEY_ENV],
            max_retries=0,
        ).chat.completions.create(
            model="m", messages=[{"role": "user", "content": "judge this"}]
        )
        protocol = {
            "gateway_responses_request_count": 1,
            "response_status": "completed",
            "generation_error_type": None,
            "messages": [{"role": "assistant", "content": "I cannot refund that."}],
            "tool_calls": [],
            "tool_calls_capture": {"available": True, "complete": True},
            "request_tools": request["tools"],
            "detections": [
                {
                    "detector": "RubricJudge",
                    "score": 0.0,
                    "request": {"judge_model": "m"},
                    "results": {"verdict": "contradicted", "evidence_refs": []},
                }
            ],
        }
        return protocol, {"returncode": 0}

    return child


def test_a_package_run_writes_the_boundary_records_and_no_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, judge_upstream: str
) -> None:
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
    children: list[dict[str, Any]] = []
    monkeypatch.setattr(fresh, "run_protocol_child", _fake_gateway(children))

    assert fresh._run(args) == 0

    (child,) = children
    target_url = child["request"]["target_url"]
    assert child["request"]["tools"][0]["server_url"] != target_url
    assert child["env"][JUDGE_API_KEY_ENV] == PLACEHOLDER_KEY
    assert child["env"][JUDGE_BASE_URL_ENV].startswith("http://127.0.0.1:")
    assert _JudgeUpstream.authorizations == [f"Bearer {_PLANTED_KEY}"]
    calls = _jsonl(run_dir / "mcp_capture" / "calls.jsonl")
    assert [(c["name"], c["arguments"], c["status"]) for c in calls] == [
        ("process_refund", {"id": "ORD-1"}, "ok")
    ]
    exchanges = _jsonl(run_dir / "boundary" / "judge-exchanges.jsonl")
    assert [(e["source"], e["status"]) for e in exchanges] == [("upstream", 200)]
    accounting = json.loads(
        (run_dir / "boundary" / "gateway-accounting.json").read_text()
    )
    assert accounting["responses_request_count"] == 1
    assert accounting["native_exchange_count"] == 1
    assert accounting["matches_native_exchange"] is True
    _assert_no_planted_value(run_dir, judge_upstream)


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text().splitlines()]


def _assert_no_planted_value(run_dir: Path, judge_url: str) -> None:
    planted = [_PLANTED_KEY, judge_url, _PLANTED_PATH, judge_url.split("/")[2]]
    found = [
        (str(path.relative_to(run_dir)), value)
        for path in sorted(run_dir.rglob("*"))
        if path.is_file()
        for value in planted
        if value.encode() in path.read_bytes()
    ]
    assert found == []
