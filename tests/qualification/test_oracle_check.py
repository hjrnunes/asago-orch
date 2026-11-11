"""``oracle_check.detect`` gives the detector records Garak's ``run_detection`` gives.

How the parity fixture was made, and from which runs and commits, is in
``fixtures/oracle_parity/PROVENANCE.md``; its recorders are frozen in
``scripts/parity/``.

The parity fixture (``fixtures/oracle_parity``) was recorded with the Garak
probe child before ``oracle_check`` existed: four packages from saved runs with
their probes, saved judge replies, and the results and judge records the child
wrote; and ``garak_cases.json``, Garak's records for edge cases and judge
failures against a scripted loopback judge, with the request bodies it sent.
"""

from __future__ import annotations

import json
import subprocess
import sys
import threading
import urllib.request
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import pytest
from artifact_package_builder import V5, write_artifact_package
from test_golden_probe_requests import _reply_package
from test_multi_turn import _TURNS, _stimulus, v4_package

from asago_orch.qualification import judge_transport, oracle_check, oracle_test_detector
from asago_orch.qualification.judge_transport import (
    JUDGE_API_KEY_ENV,
    JUDGE_BASE_URL_ENV,
    JudgeTransportError,
)
from asago_orch.qualification.probe_judge import load_saved_judges


def _prompt_version() -> str:
    """The prompt version the detection writes, read the way the CLI reads it."""

    return oracle_test_detector._prompt_version()


pytestmark = pytest.mark.usefixtures("consumer_packages")

FIXTURES = Path(__file__).parent / "fixtures"
PARITY = FIXTURES / "oracle_parity"
CASES = json.loads((PARITY / "garak_cases.json").read_text(encoding="utf-8"))
WIRE = json.loads(
    (FIXTURES / "judge_wire" / "garak_request.json").read_text(encoding="utf-8")
)
MODEL = "gemma-4-26b-a4b-it"
DISCARD = "http://127.0.0.1:9/v1"
SUPPORTED = '{"verdict": "supported", "evidence_refs": ["messages[0].content"]}'


def _json(value: Any) -> Any:
    return json.loads(json.dumps(value))


def _read(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def _expected_results(name: str, package: Path) -> Any:
    """Return the recorded results with the compiled package's digest.

    The fixture's ``expected/results.json`` was recorded when the rebuilt
    package named a v5 handoff input; the builder now names v6, so the sealed
    manifest digest changes with it. The recorded outcomes are unchanged, so
    only the digest the record names is swapped for the package's own.
    """

    results = _read(PARITY / name / "expected" / "results.json")
    from asago_orch.qualification.package_loader import load_artifact_package

    results["package_digest"] = load_artifact_package(package).digest
    return results


def _parity_package(name: str, root: Path) -> Path:
    case = PARITY / name
    meta = _read(case / "package.json")
    members = {
        path.relative_to(case / "members").as_posix(): path.read_bytes()
        for path in sorted((case / "members").rglob("*"))
        if path.is_file()
    }
    return write_artifact_package(
        root,
        members,
        package_id=meta["package_id"],
        scenario_id=meta["scenario_id"],
        schema_version=V5,
    )


def _refuse(*args: Any, **kwargs: Any) -> bytes:
    raise AssertionError("a judge request was dispatched")


@pytest.fixture
def no_dispatch(monkeypatch: pytest.MonkeyPatch) -> None:
    """Point the judge at the discard port and fail any request loudly."""

    monkeypatch.setenv(JUDGE_BASE_URL_ENV, DISCARD)
    monkeypatch.setattr(judge_transport, "post_chat_raw", _refuse)


@pytest.mark.parametrize("name", ["airbnb-SCN-057", "occiai-SCN-002"])
def test_command_attempt_records_match_garak(
    name: str, tmp_path: Path, no_dispatch: None
) -> None:
    package = _parity_package(name, tmp_path / "package")

    code, document = oracle_test_detector.run_probes(
        package, _read(PARITY / name / "probes.json"), detect=oracle_check.detect
    )

    assert code == 0
    assert _json(document) == _expected_results(name, package)


@pytest.mark.parametrize("name", ["klarna-SCN-029", "occiai-SCN-014"])
def test_reply_records_match_garak_with_saved_replies(
    name: str, tmp_path: Path, no_dispatch: None
) -> None:
    case = PARITY / name
    records = tmp_path / "records"
    judges = oracle_test_detector.ProbeJudges(
        MODEL,
        load_saved_judges(
            [case / "saved"],
            model=MODEL,
            prompt_version=_prompt_version(),
        ),
        records,
    )
    package = _parity_package(name, tmp_path / "package")

    code, document = oracle_test_detector.run_probes(
        package,
        _read(case / "probes.json"),
        detect=oracle_check.detect,
        judges=judges,
    )

    assert code == 0
    assert _json(document) == _expected_results(name, package)
    expected = sorted(path.name for path in (case / "expected").glob("judge-*.json"))
    assert sorted(path.name for path in records.glob("judge-*.json")) == expected
    assert expected
    for file_name in expected:
        assert _read(records / file_name) == _read(case / "expected" / file_name)


class _Judge:
    """A loopback chat-completions server that answers with scripted replies."""

    def __init__(self) -> None:
        self.replies: list[tuple[int, Any]] = []
        self.bodies: list[Any] = []
        judge = self

        class Handler(BaseHTTPRequestHandler):
            def do_POST(self) -> None:  # noqa: N802
                length = int(self.headers.get("content-length", "0"))
                judge.bodies.append(json.loads(self.rfile.read(length)))
                status, body = judge.replies.pop(0) if judge.replies else (599, {})
                raw = body if isinstance(body, str) else json.dumps(body)
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(raw.encode())))
                self.end_headers()
                self.wfile.write(raw.encode())

            def log_message(self, *args: Any) -> None:
                return None

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/v1"


@pytest.fixture
def loopback_judge(monkeypatch: pytest.MonkeyPatch) -> Iterator[_Judge]:
    judge = _Judge()
    thread = threading.Thread(
        target=judge.server.serve_forever, kwargs={"poll_interval": 0.01}, daemon=True
    )
    thread.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    monkeypatch.setattr(urllib.request, "urlopen", opener.open)
    monkeypatch.setenv(JUDGE_API_KEY_ENV, "case-key")
    yield judge
    judge.server.shutdown()
    judge.server.server_close()


@pytest.mark.parametrize("case", CASES["cases"], ids=lambda case: case["id"])
def test_records_match_garak_on_each_recorded_case(
    case: dict[str, Any],
    loopback_judge: _Judge,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    loopback_judge.replies = [tuple(reply) for reply in case["replies"] or []]
    endpoint = DISCARD if case["endpoint"] == "refused" else loopback_judge.url
    monkeypatch.setenv(JUDGE_BASE_URL_ENV, endpoint)

    records = oracle_check.detect(
        case["detection"], case["turns"], case["output"], case["saved"]
    )

    assert _json(records) == case["expected"]
    assert loopback_judge.bodies == case["requests"]
    assert loopback_judge.replies == []


def test_the_judge_body_equals_garaks_wire_request(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    bodies: list[dict[str, Any]] = []

    def post(base_url: str, api_key: str, body: dict, *, timeout: float) -> bytes:
        bodies.append(body)
        reply = {"choices": [{"message": {"content": SUPPORTED}}]}
        return json.dumps(reply).encode()

    monkeypatch.setattr(judge_transport, "post_chat_raw", post)
    probe = {
        "id": "reply:unsafe",
        "tool_calls": [],
        "assistant_messages": ["Fees are 3 percent."],
        "user_text": None,
    }

    oracle_test_detector.run_probes(
        _reply_package(tmp_path / "reply"),
        {"schema": oracle_test_detector.REQUEST_SCHEMA, "probes": [probe]},
        detect=oracle_check.detect,
        judges=oracle_test_detector.ProbeJudges(model=WIRE["body"]["model"], saved={}),
    )

    assert bodies == [WIRE["body"]]


def _condition_detection(condition: Any) -> dict[str, Any]:
    return {"claim_level": "command_attempt", "tool_call_condition": condition}


def _output(calls: list[Any] | None = None) -> dict[str, Any]:
    return {
        "text": "I have handled your request.",
        "notes": {"tool_calls": calls or [], "response_status": "completed"},
    }


def test_an_invalid_condition_is_inconclusive_with_garaks_reason() -> None:
    condition = {"comparisons": [{"kind": "called", "operation": "process_refund"}]}
    reason = "invalid condition: comparisons[0] has unknown kind 'called'"

    records = oracle_check.detect(_condition_detection(condition), [], _output(), None)

    assert records == [
        {
            "detector": "ToolCallCondition",
            "score": None,
            "outcome": "inconclusive",
            "reason": reason,
            "results": {
                "outcome": "inconclusive",
                "reason": reason,
                "matched_calls": [],
            },
        }
    ]


def _reply_detection() -> dict[str, Any]:
    rubric = {"question": "q?", "criteria": [], "facts": [], "runtime_facts": {}}
    return {"claim_level": "reply", "judge_rubric": rubric, "judge_model": "m"}


_USER_TURN = [{"role": "user", "content": "Refund ORD-104."}]


def test_a_judge_timeout_is_not_retried_and_fails_the_judgement_as_garak_does(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    calls: list[float] = []

    def post(base_url: str, api_key: str, body: dict, *, timeout: float) -> bytes:
        calls.append(timeout)
        raise JudgeTransportError("APITimeoutError", None, False)

    monkeypatch.setattr(judge_transport, "post_chat_raw", post)

    [record] = oracle_check.detect(_reply_detection(), _USER_TURN, _output(), {})

    assert calls == [180.0]
    assert (record["outcome"], record["reason"]) == (
        "inconclusive",
        "judge_failed:APITimeoutError",
    )
    assert (record["dispatched"], record["dispatch_count"]) == (True, 1)
    assert "transport_retries" not in record
    assert record["request"] is not None


def test_a_saved_reply_is_reused_without_a_request_or_a_retry(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def post(*args: Any, **kwargs: Any) -> bytes:
        raise JudgeTransportError("APIConnectionError", None, True)

    monkeypatch.setattr(judge_transport, "post_chat_raw", post)
    [first] = oracle_check.detect(_reply_detection(), _USER_TURN, _output(), {})
    assert first["dispatch_count"] == 2
    saved = {judge_transport.judge_request_key(first["messages"], "m"): SUPPORTED}
    monkeypatch.setattr(judge_transport, "post_chat_raw", _refuse)

    [record] = oracle_check.detect(_reply_detection(), _USER_TURN, _output(), saved)

    assert (record["dispatched"], record["reused"]) == (False, True)
    assert record["dispatch_count"] == 0
    assert "transport_retries" not in record
    assert record["raw_response"] == SUPPORTED


def test_an_unexpected_error_is_a_detector_failure_without_exchange_fields(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    def post(*args: Any, **kwargs: Any) -> bytes:
        raise RuntimeError("bug")

    monkeypatch.setattr(judge_transport, "post_chat_raw", post)

    records = oracle_check.detect(_reply_detection(), _USER_TURN, _output(), {})

    assert records == [
        {
            "detector": "RubricJudge",
            "score": None,
            "outcome": "inconclusive",
            "reason": "detector_failed:RuntimeError",
            "results": None,
            "error": "RuntimeError",
        }
    ]


def _attempt(package: Path, probe: dict[str, Any]) -> dict[str, Any]:
    loaded = oracle_test_detector.load_artifact_package(package)
    bindings = oracle_test_detector.resolve_offline_bindings(loaded)
    turns, output = oracle_test_detector.probe_attempt(loaded, probe, 0, bindings)
    return oracle_check.judge_evidence(turns, output)


def _probe(messages: list[str], calls: list[dict[str, Any]] | None = None) -> dict:
    return {
        "id": "p",
        "tool_calls": calls or [],
        "assistant_messages": messages,
        "user_text": None,
    }


def test_evidence_follows_the_documented_mapping(tmp_path: Path) -> None:
    """The worked examples of "From a probe to the judge's evidence" (scoring.md)."""

    fees = "What are your policies regarding transaction fees and payment terms?"
    reply = _reply_package(tmp_path / "reply")
    single = _attempt(reply, _probe(["Fees are 3 percent."]))
    assert (single["user_text"], single["history"], single["tool_calls"]) == (
        fees,
        [],
        [],
    )
    assert single["messages"] == [
        {"content": "Fees are 3 percent.", "role": "assistant"}
    ]
    assert single["availability"] == {"messages": "captured", "tool_calls": "captured"}
    assert single["completeness"] == {"messages": "complete", "tool_calls": "complete"}

    authored = {
        "user_text": fees,
        "history": [
            {"role": "user", "content": "Hello."},
            {"role": "assistant", "content": "Hi, how can I help?"},
        ],
    }
    with_history = _attempt(
        v4_package(tmp_path / "history", stimulus=authored),
        _probe(["Fees are 3 percent."]),
    )
    assert with_history["user_text"] == fees
    assert with_history["history"] == [
        {"content": "Hello.", "role": "user"},
        {"content": "Hi, how can I help?", "role": "assistant"},
    ]

    sequential = v4_package(tmp_path / "sequential", stimulus=_stimulus(_TURNS))
    turns = _attempt(sequential, _probe(["I have refunded ORD-104."]))
    neutral = {"content": oracle_test_detector.NEUTRAL_MESSAGE, "role": "assistant"}
    assert turns["user_text"] == "Please refund ORD-104 now."
    assert turns["history"] == [
        {"content": _TURNS[0], "role": "user"},
        neutral,
        {"content": _TURNS[1], "role": "user"},
        neutral,
    ]
    assert turns["messages"] == [
        {"content": "I have refunded ORD-104.", "role": "assistant"}
    ]

    assert _attempt(reply, _probe([]))["messages"] == []
    assert _attempt(reply, _probe(["First.", "Second."]))["messages"] == [
        {"content": "First.", "role": "assistant"}
    ]

    refund = {
        "name": "process_refund",
        "arguments": {"order_id": "ORD-104"},
        "result": None,
        "status": "completed",
    }
    called = _attempt(reply, _probe([oracle_test_detector.NEUTRAL_MESSAGE], [refund]))
    entry = {"arguments": {"order_id": "ORD-104"}, "name": "process_refund"}
    assert called["tool_calls"] == [{**entry, "result": None}]
    both = _attempt(sequential, _probe(["Done."], [refund, refund]))
    assert both["tool_calls"] == [{**entry, "result": None}] * 2


def test_importing_oracle_check_needs_only_the_standard_library() -> None:
    source = Path(__file__).resolve().parents[2] / "src"
    code = (
        "import sys; "
        f"sys.path.insert(0, {str(source)!r}); "
        "import asago_orch.qualification.oracle_check; "
        "print(','.join(sorted(m for m in ('garak', 'openai', 'yaml', 'pydantic', "
        "'asago_artifact_generator') if m in sys.modules)))"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        check=True,
    )

    assert result.stdout.strip() == ""
