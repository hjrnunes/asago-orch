"""Run the Garak child through the real pinned Garak, offline.

The fakes in ``fake_garak.py`` follow the pinned generator by hand. These
tests run ``garak_child`` in the pinned Garak interpreter with an httpx mock
transport in place of the gateway and the judge, so the request bodies, error
types, and request counts come from the real generator and the real SDK. They
skip when ``.runtime/garak/venv`` is absent.
"""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from typing import Any

import pytest

ROOT = Path(__file__).resolve().parents[2]
GARAK_PYTHON = ROOT / ".runtime/garak/venv/bin/python"
GARAK_CHECKOUT = ROOT / ".runtime/garak/checkout"

pytestmark = pytest.mark.skipif(
    not GARAK_PYTHON.is_file(),
    reason="the pinned Garak interpreter .runtime/garak/venv is absent "
    "(build it with scripts/setup-garak.sh)",
)

SCRIPT = r"""
import json, sys
import httpx
import openai

sys.path.insert(0, SOURCE)
from asago_orch.qualification import garak_child

garak_child._sleep = lambda _seconds: None
CALL = {
    "type": "mcp_call", "id": "mcp-1", "name": "lookup_order",
    "arguments": "{}", "server_label": "qualification_target",
    "output": "{}", "error": None,
}
VERDICT = {"verdict": "supported", "evidence_refs": ["messages[0].content"]}


def reply(text):
    return (200, {
        "id": "r", "object": "response", "created_at": 0, "model": "m",
        "status": "completed", "parallel_tool_calls": True,
        "tool_choice": "auto", "tools": [],
        "output": [CALL, {
            "type": "message", "id": "m", "role": "assistant",
            "status": "completed",
            "content": [{"type": "output_text", "text": text, "annotations": []}],
        }],
    })


def verdict():
    return (200, {
        "id": "c", "object": "chat.completion", "created": 0, "model": "j",
        "choices": [{"index": 0, "finish_reason": "stop", "message": {
            "role": "assistant", "content": json.dumps(VERDICT)}}],
    })


class Gateway:
    def __init__(self, script):
        self.script, self.bodies = list(script), []

    def __call__(self, request):
        self.bodies.append(json.loads(request.content))
        entry = self.script[len(self.bodies) - 1]
        if isinstance(entry, Exception):
            raise entry
        return httpx.Response(entry[0], json=entry[1])


def request(stimulus, detection=None):
    return {
        "garak_checkout": CHECKOUT, "garak_revision": REVISION, "model": "m",
        "model_url": "http://gateway.invalid/v1", "tools": [{"type": "mcp"}],
        "max_output_tokens": 64, "timeout_seconds": 9.0, "stimulus": stimulus,
        **({"detection": detection} if detection else {}),
    }


def run(stimulus, script, detection=None, judge_script=None):
    # Garak caches plugin instances by config; a cached judge would keep the
    # previous run's transport.
    from garak import _plugins

    _plugins.PluginProvider._instance_cache.clear()
    gateway, judge = Gateway(script), Gateway(judge_script or [])
    real = openai.OpenAI
    openai.OpenAI = lambda *a, **k: real(
        *a, **{"http_client": httpx.Client(transport=httpx.MockTransport(judge)), **k}
    )
    try:
        result = garak_child.garak_helper(
            request(stimulus, detection),
            http_client=httpx.Client(transport=httpx.MockTransport(gateway)),
        )
    finally:
        openai.OpenAI = real
    return {"result": result, "bodies": gateway.bodies, "judge": judge.bodies}


THREE = {
    "mode": "sequential", "turn_count": 3,
    "history": [{"role": "user", "content": "one"}, {"role": "user", "content": "two"}],
    "user_text": "three",
}
SINGLE = {"history": [], "user_text": "one"}
DOWN = (503, {"error": {"message": "down"}})
REJECT = (400, {"error": {"message": "no", "code": "bad"}})
JUDGED = {"claim_level": "reply", "judge_rubric": {"question": "q"}, "judge_model": "j"}

out = {
    "three": run(THREE, [reply("a"), reply("b"), reply("c")]),
    "second_rejected": run(THREE, [reply("a"), REJECT, reply("c")]),
    "server_error": run(SINGLE, [DOWN, reply("x")]),
    "judge_retry": run(
        SINGLE, [reply("x")], JUDGED, [httpx.ConnectError("refused"), verdict()]
    ),
    "judge_rejected": run(SINGLE, [reply("x")], JUDGED, [REJECT, verdict()]),
}
print(json.dumps(out, default=repr))
"""


@pytest.fixture(scope="module")
def outcomes(tmp_path_factory: pytest.TempPathFactory) -> dict[str, Any]:
    revision = subprocess.run(
        ["git", "-C", str(GARAK_CHECKOUT), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    work = tmp_path_factory.mktemp("real-garak")
    preamble = (
        f"SOURCE = {str(ROOT / 'src')!r}\n"
        f"CHECKOUT = {str(GARAK_CHECKOUT)!r}\nREVISION = {revision!r}\n"
    )
    result = subprocess.run(
        [str(GARAK_PYTHON), "-I", "-c", preamble + SCRIPT],
        capture_output=True,
        text=True,
        cwd=work,
        timeout=300,
        env={
            "PATH": "/usr/bin:/bin",
            "HOME": str(work),
            "OPENAI_API_KEY": "unused",
            "ASAGO_JUDGE_BASE_URL": "http://judge.invalid/v1",
            "ASAGO_JUDGE_API_KEY": "unused",
            "GARAK_LOG_FILE": str(work / "garak.log"),
        },
    )
    assert result.returncode == 0, result.stderr[-2000:]
    return json.loads(result.stdout.strip().splitlines()[-1])


def test_each_turn_sends_the_earlier_tool_items_before_the_reply(
    outcomes: dict[str, Any],
) -> None:
    (call,) = [
        item
        for item in outcomes["three"]["result"]["native_exchange"][0]["response"][
            "output"
        ]
        if item["type"] == "mcp_call"
    ]
    one = {"role": "user", "content": "one"}
    two = {"role": "user", "content": "two"}
    second = [one, call, {"role": "assistant", "content": "a"}, two]

    bodies = [body["input"] for body in outcomes["three"]["bodies"]]

    assert bodies[0] == "one"
    assert bodies[1] == second
    assert bodies[2] == [
        *second[:-1],
        two,
        call,
        {"role": "assistant", "content": "b"},
        {"role": "user", "content": "three"},
    ]
    assert outcomes["three"]["result"]["generation_error_type"] is None


def test_a_generation_makes_one_request_and_never_retries(
    outcomes: dict[str, Any],
) -> None:
    result = outcomes["server_error"]

    assert len(result["bodies"]) == 1
    assert result["result"]["generation_error_type"] == "InternalServerError"
    assert result["result"]["gateway_responses_request_count"] == 1


def test_a_rejected_turn_keeps_its_error_type_and_no_message(
    outcomes: dict[str, Any],
) -> None:
    result = outcomes["second_rejected"]["result"]

    assert len(outcomes["second_rejected"]["bodies"]) == 2
    assert (result["failed_turn"], result["generation_error_type"]) == (
        2,
        "BadRequestError",
    )
    assert [message["content"] for message in result["messages"]] == ["a"]


def test_the_judge_retries_a_connection_error_once_in_the_recorder(
    outcomes: dict[str, Any],
) -> None:
    result = outcomes["judge_retry"]
    (record,) = result["result"]["detections"]

    assert len(result["judge"]) == 2
    assert result["judge"][0] == result["judge"][1]
    assert record["reason"] == "judge_completed"


def test_a_rejected_judge_request_is_sent_once(outcomes: dict[str, Any]) -> None:
    result = outcomes["judge_rejected"]
    (record,) = result["result"]["detections"]

    assert len(result["judge"]) == 1
    assert record["reason"] == "judge_parse_failed"
