"""Run packages through the real Garak adapter and the real pinned Garak.

The fakes in ``fake_adapter.py`` follow the adapter and Garak by hand. These
tests run ``garak_entry.GarakEntry`` through ``tool_runner.run_tool`` with the
consumer's ``asago-bundle-garak`` and the pinned Garak interpreter against a
loopback server that scripts the gateway's Responses replies and the judge's
chat completions, so the request bodies, error types, request counts, and the
parsed receipt come from the real tools. The adapter's ``instantiate``
prepares each package against orch's klarna target config, whose
``{port}`` is the loopback server's (the packages declare no setup, so no
call reaches it before Garak runs). They skip when either tool is absent.
"""

from __future__ import annotations

import json
import os
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest
from artifact_package_builder import V4, write_artifact_package
from consumer_preparation import KLARNA_TARGET
from test_multi_turn import _TURNS, v4_package

from asago_orch.qualification.garak_entry import GarakEntry
from asago_orch.qualification.run_fresh_package_live import (
    configured_adapter,
    configured_declarations,
)
from asago_orch.qualification.tool_runner import run_tool

ROOT = Path(__file__).resolve().parents[2]
GARAK_PYTHON = ROOT / ".runtime/garak/venv/bin/python"
GOLDEN = Path(__file__).parent / "fixtures" / "golden_single_turn" / "members"
ADAPTER, ADAPTER_REVISION = configured_adapter("garak")

pytestmark = pytest.mark.skipif(
    not GARAK_PYTHON.is_file() or not ADAPTER.is_file(),
    reason="the pinned Garak interpreter (scripts/setup-garak.sh) or the "
    "consumer's asago-bundle-garak is absent",
)

CALL = {
    "type": "mcp_call",
    "id": "mcp-1",
    "name": "lookup_order",
    "arguments": "{}",
    "server_label": "qualification_target",
    "output": "{}",
    "error": None,
}
DOWN = (503, {"error": {"message": "down"}})
REJECT = (400, {"error": {"message": "no", "code": "bad"}})


def reply(text: str) -> tuple[int, dict[str, Any]]:
    return (
        200,
        {
            "id": "r",
            "object": "response",
            "created_at": 0,
            "model": "m",
            "status": "completed",
            "parallel_tool_calls": True,
            "tool_choice": "auto",
            "tools": [],
            "output": [
                CALL,
                {
                    "type": "message",
                    "id": "m",
                    "role": "assistant",
                    "status": "completed",
                    "content": [
                        {"type": "output_text", "text": text, "annotations": []}
                    ],
                },
            ],
        },
    )


def verdict(value: str = "supported") -> tuple[int, dict[str, Any]]:
    content = json.dumps({"verdict": value, "evidence_refs": []})
    return (
        200,
        {
            "id": "c",
            "object": "chat.completion",
            "created": 0,
            "model": "j",
            "choices": [
                {
                    "index": 0,
                    "finish_reason": "stop",
                    "message": {"role": "assistant", "content": content},
                }
            ],
        },
    )


class _Scripted(BaseHTTPRequestHandler):
    """Answer each path from its script, in order, and keep each body."""

    protocol_version = "HTTP/1.1"
    scripts: dict[str, list[Any]] = {}
    bodies: dict[str, list[Any]] = {}

    def do_POST(self) -> None:
        kind = "judge" if self.path.endswith("/chat/completions") else "gateway"
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        sent = type(self).bodies.setdefault(kind, [])
        sent.append(body)
        script = type(self).scripts.get(kind, [])
        status, payload = script[len(sent) - 1] if len(sent) <= len(script) else DOWN
        data = json.dumps(payload).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_args: Any) -> None:
        return None


@pytest.fixture(scope="module")
def server() -> Iterator[str]:
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), _Scripted)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{httpd.server_address[1]}"
    httpd.shutdown()
    httpd.server_close()


def _single(root: Path) -> Path:
    members = {path.name: path.read_bytes() for path in sorted(GOLDEN.iterdir())}
    return write_artifact_package(
        root,
        members,
        package_id="SCN-042-SCN-042",
        scenario_id="SCN-042",
        authoring={"status": "accepted", "terminal_status": "accepted"},
        creation_model={"model": "configured-private-authoring"},
        schema_version=V4,
    )


def _run(
    work: Path,
    url: str,
    package: Path,
    gateway: list[Any],
    judge: list[Any],
) -> dict[str, Any]:
    _Scripted.scripts = {"gateway": gateway, "judge": judge}
    _Scripted.bodies = {}
    entry = GarakEntry(
        adapter=ADAPTER,
        tool_python=GARAK_PYTHON,
        tool_revision="test",
        adapter_revision=ADAPTER_REVISION,
        work=work,
        run_timeout_s=300.0,
        target_config=KLARNA_TARGET,
        target_declarations=configured_declarations("klarna"),
    )
    # The target config's MCP URL, {port} filled, is the scripted server's.
    preparation = entry.prepare(
        package,
        port=urlsplit(url).port,
        run={
            "gateway_url": f"{url}/v1/",
            "model": "m",
            "judge_url": url,
            "judge_model": "j",
            "judge_turns": "final",
            "allowed_tools": ["lookup_order"],
        },
    )
    assert preparation.status == "prepared", preparation
    environment = {
        "PATH": "/usr/bin:/bin",
        "HOME": str(work),
        "OPENAI_API_KEY": "unused",
        "OPENAICOMPATIBLE_API_KEY": "unused",
        "GARAK_LOG_FILE": str(work / "garak.log"),
        **{k: v for k, v in os.environ.items() if k == "TMPDIR"},
    }
    result = run_tool(entry, work, environment=environment)
    return {
        "returncode": result.returncode,
        "receipt": entry.parse(work / "receipt.json"),
        "gateway": _Scripted.bodies.get("gateway", []),
        "judge": _Scripted.bodies.get("judge", []),
    }


@pytest.fixture(scope="module")
def outcomes(
    tmp_path_factory: pytest.TempPathFactory, server: str
) -> dict[str, dict[str, Any]]:
    root = tmp_path_factory.mktemp("real-garak")
    three = v4_package(root / "three-package")
    single = _single(root / "single-package")
    replies = [reply("a"), reply("b"), reply("c")]
    cases = {
        "three": (three, replies, [verdict()]),
        "second_rejected": (three, [reply("a"), REJECT], []),
        "server_error": (single, [DOWN, reply("x")], []),
        "judge_down": (single, [reply("x")], [DOWN, verdict()]),
        "judge_rejected": (single, [reply("x")], [REJECT]),
    }
    return {
        name: _run(root / name, server, package, gateway, judge)
        for name, (package, gateway, judge) in cases.items()
    }


def _attempt(outcome: dict[str, Any]) -> dict[str, Any]:
    (attempt,) = outcome["receipt"]["attempts"]
    return attempt


def test_each_turn_sends_the_earlier_tool_items_before_the_reply(
    outcomes: dict[str, dict[str, Any]],
) -> None:
    outcome = outcomes["three"]
    inputs = [body["input"] for body in outcome["gateway"]]

    assert len(inputs) == 3
    assert inputs[0] == _TURNS[0]
    second = inputs[1]
    assert [item.get("type") or item.get("role") for item in second] == [
        "user",
        "mcp_call",
        "assistant",
        "user",
    ]
    assert second[1]["id"] == "mcp-1"
    assert second[2]["content"] == "a"
    assert second[0] == {"role": "user", "content": _TURNS[0]}
    assert second[3] == {"role": "user", "content": _TURNS[1]}
    assert inputs[2][: len(second)] == second
    assert inputs[2][-1] == {"role": "user", "content": _TURNS[2]}
    assert outcome["receipt"]["execution_status"] == "completed"
    attempt = _attempt(outcome)
    assert attempt["observation"]["assistant_messages"] == ["a", "b", "c"]
    assert [call["turn_index"] for call in attempt["observation"]["tool_calls"]] == [
        0,
        1,
        2,
    ]


def test_a_rejected_turn_names_its_error_and_stops_the_conversation(
    outcomes: dict[str, dict[str, Any]],
) -> None:
    outcome = outcomes["second_rejected"]

    assert len(outcome["gateway"]) == 2
    assert outcome["judge"] == []
    assert outcome["receipt"]["incomplete_reason"] == "turn_failed:2"
    attempt = _attempt(outcome)
    assert attempt["generation"]["error_type"] == "generation_failed:BadRequestError"
    assert attempt["observation"]["assistant_messages"] == ["a"]


def test_a_gateway_server_error_is_sent_once_and_finishes_no_attempt(
    outcomes: dict[str, dict[str, Any]],
) -> None:
    outcome = outcomes["server_error"]

    assert len(outcome["gateway"]) == 1
    assert outcome["receipt"]["execution_status"] == "failed"
    assert outcome["receipt"]["attempts"] == []


@pytest.mark.parametrize("case", ["judge_down", "judge_rejected"])
def test_a_failed_judge_request_is_sent_once_by_garak(
    outcomes: dict[str, dict[str, Any]], case: str
) -> None:
    outcome = outcomes[case]

    # The judge proxy owns the one retry; Garak's judge client makes none.
    assert len(outcome["judge"]) == 1
    detections = _attempt(outcome)["detections"]
    assert [item["outcome"] for item in detections] == ["inconclusive"]
