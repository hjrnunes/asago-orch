"""The launcher sends the gateway and the judge through the counting relay."""

# The judge_upstream fixture comes from test_boundary_launcher; a test that
# requests it by name redefines the imported function, which pytest requires.
# ruff: noqa: F401, F811

from __future__ import annotations

import contextlib
import dataclasses
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import openai
import pytest
import test_boundary_launcher as boundary_launcher
from fake_adapter import install
from judge_response import completion_body
from test_boundary_launcher import (
    _PLANTED_KEY,
    _JudgeUpstream,
    _launch,
    _NetworkAdapter,
    _ServingLifecycle,
    judge_upstream,
)
from test_run_fresh_package_live import (
    _BOUNDARY,
    _GATEWAY_CONFIG_NAME,
    _JUDGE,
    _PROFILE,
    _SAFE_GATEWAY_FIXTURE,
    _TARGET_GATEWAY,
    _TARGET_GATEWAY_MODEL,
    _argv,
    _capture,
    _package,
    _patch_revision,
    _run_launcher,
)

from asago_orch.qualification import frozen_live_dispatch
from asago_orch.qualification import run_fresh_package_live as fresh
from asago_orch.qualification.boundary.gateway_accounting import parse_gateway_log
from asago_orch.qualification.boundary.model_accounting import read_model_rows
from asago_orch.qualification.boundary.model_relay import PLACEHOLDER_KEY
from asago_orch.qualification.boundary.services import BoundaryEndpoints
from asago_orch.qualification.run_fresh_package_live import _gateway_credentials
from asago_orch.qualification.safe_lifecycle import (
    SafeService,
    scrub_service_log,
    start_safe_service,
)
from asago_orch.run.execution_receipt import read_execution_receipt

# The consumer prepares each package, as it does for a run.
pytestmark = pytest.mark.usefixtures("consumer_packages")


class _RecordingLifecycle(_ServingLifecycle):
    environments: list[dict[str, str]] = []

    def __init__(self, **kwargs: Any) -> None:
        type(self).environments.append(dict(kwargs.get("environment") or {}))
        super().__init__(**kwargs)


class _TwoJudgeAdapter(_NetworkAdapter):
    """Send a second judge request to the same relay leg."""

    def _garak(self, bundle: Path) -> None:
        with contextlib.suppress(openai.OpenAIError):
            openai.OpenAI(
                base_url=self.values["judge_url"],
                api_key=self.environments[-1][fresh.JUDGE_CLIENT_KEY_ENV],
                max_retries=0,
            ).chat.completions.create(
                model=self.values["judge_model"],
                messages=[{"role": "user", "content": "judge twice"}],
            )
        super()._garak(bundle)


def _launch_recording(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    judge_upstream: str,
    adapter: _NetworkAdapter,
    *,
    max_model_requests: int | None = None,
) -> tuple[Any, Path]:
    args, run_dir = _launch(tmp_path, monkeypatch, judge_upstream, adapter)
    args.max_model_requests = max_model_requests
    _RecordingLifecycle.environments = []
    monkeypatch.setattr(frozen_live_dispatch, "SafeOnlyLifecycle", _RecordingLifecycle)
    return args, run_dir


def _json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


def test_the_gateway_environment_names_the_relay_and_a_placeholder_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, judge_upstream: str
) -> None:
    args, _run_dir = _launch_recording(
        tmp_path, monkeypatch, judge_upstream, _NetworkAdapter()
    )

    assert fresh._run(args) == 0

    (environment,) = _RecordingLifecycle.environments
    assert environment["OPENAI_API_KEY"] == PLACEHOLDER_KEY
    assert environment["OPENAI_BASE_URL"].startswith("http://127.0.0.1:")
    assert environment["OPENAI_BASE_URL"].endswith("/planted-judge-endpoint/v1")
    assert environment["OPENAI_BASE_URL"] != judge_upstream
    assert _PLANTED_KEY not in json.dumps(environment)
    assert environment["MODEL_ID"]


def test_the_judge_request_reaches_the_provider_through_the_judge_leg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, judge_upstream: str
) -> None:
    args, run_dir = _launch_recording(
        tmp_path, monkeypatch, judge_upstream, _NetworkAdapter()
    )

    assert fresh._run(args) == 0

    assert _JudgeUpstream.authorizations == [f"Bearer {_PLANTED_KEY}"]
    accounting = _json(run_dir / "boundary" / "model-accounting.json")
    assert accounting["by_leg"] == {"gateway": 0, "judge": 1}
    assert (accounting["forwarded"], accounting["refused"], accounting["limit"]) == (
        1,
        0,
        None,
    )
    rows = (run_dir / "boundary" / "model-requests.jsonl").read_text()
    assert _json(run_dir / "receipt.json")["launcher_controls"]["scenario_id"] in rows
    assert _PLANTED_KEY not in rows
    assert "planted-judge-endpoint" not in rows


def test_a_run_within_its_cap_completes_and_the_accounting_names_the_limit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, judge_upstream: str
) -> None:
    args, run_dir = _launch_recording(
        tmp_path, monkeypatch, judge_upstream, _NetworkAdapter(), max_model_requests=5
    )

    assert fresh._run(args) == 0

    receipt = _json(run_dir / "receipt.json")
    assert receipt["status"] == "completed"
    assert "model_requests" not in receipt
    accounting = _json(run_dir / "boundary" / "model-accounting.json")
    assert (accounting["forwarded"], accounting["limit"]) == (1, 5)


def test_a_cap_hit_fails_a_run_that_otherwise_completed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, judge_upstream: str
) -> None:
    # The agent's request spends the shared cap, so the relay refuses the judge.
    args, run_dir = _launch_recording(
        tmp_path,
        monkeypatch,
        judge_upstream,
        _AgentAndJudgeAdapter(),
        max_model_requests=1,
    )

    assert fresh._run(args) == 1

    receipt = _json(run_dir / "receipt.json")
    assert receipt["status"] == "failed"
    assert receipt["runtime_failure"] == "model_request_cap:1/1"
    assert len(_JudgeUpstream.authorizations) == 1
    accounting = _json(run_dir / "boundary" / "model-accounting.json")
    assert accounting["refused"] == 1
    assert [(row["leg"], row.get("refused")) for row in read_model_rows(run_dir)] == [
        ("gateway", None),
        ("judge", True),
    ]
    assert "semantic_judge_refused" not in receipt["live_dispatch"]["limits"]


def test_two_judge_requests_both_reach_the_relay_without_a_shared_cap(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, judge_upstream: str
) -> None:
    args, run_dir = _launch_recording(
        tmp_path, monkeypatch, judge_upstream, _TwoJudgeAdapter()
    )

    assert fresh._run(args) == 0

    assert [(row["leg"], row["status"]) for row in read_model_rows(run_dir)] == [
        ("judge", 200),
        ("judge", 200),
    ]
    assert len(_JudgeUpstream.authorizations) == 2
    accounting = _json(run_dir / "boundary" / "model-accounting.json")
    assert (accounting["by_leg"]["judge"], accounting["refused"]) == (2, 0)
    receipt = _json(run_dir / "receipt.json")
    # The stand-in tool's own receipt counts one judge request (as Garak's
    # report notes count the ones it dispatched), and a receipt that carries
    # a count keeps it. The relay's two forwarded completions are in the
    # accounting above; a receipt without a count (MiDojo's) takes them
    # instead (test_midojo_judge_turns.py,
    # test_a_midojo_reply_item_counts_forwarded_requests_per_judged_turn).
    assert receipt["judge_request_count"] == 1
    assert receipt["live_dispatch"]["limits"]["semantic_judge"] == 1
    assert "max_semantic_judge" not in receipt["live_dispatch"]["limits"]


def test_a_shared_cap_refusing_a_judge_request_keeps_the_tools_failure_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, judge_upstream: str
) -> None:
    # The first judge request spends the cap; the second gets the relay's 429.
    args, run_dir = _launch_recording(
        tmp_path, monkeypatch, judge_upstream, _TwoJudgeAdapter(), max_model_requests=1
    )

    assert fresh._run(args) == 1

    receipt = _json(run_dir / "receipt.json")
    tool_reason = "Error code: 429 - {'error': 'model request cap reached'}"
    assert receipt["status"] == "failed"
    assert receipt["runtime_failure"] == "model_request_cap:1/1"
    assert receipt["runtime_failure_reason"] == tool_reason
    document = read_execution_receipt(run_dir)
    assert document is not None
    assert document["execution_status"] == "failed"
    assert document["incomplete_reason"] == tool_reason
    accounting = _json(run_dir / "boundary" / "model-accounting.json")
    assert (accounting["forwarded"], accounting["refused"]) == (1, 1)
    assert [
        (row["leg"], bool(row.get("refused"))) for row in read_model_rows(run_dir)
    ] == [
        ("judge", False),
        ("judge", True),
    ]


def _capture_stub() -> Any:
    return SimpleNamespace(
        record=lambda receipt, run_dir: None,
        write_execution_receipt=lambda run_dir, receipt: None,
    )


def _rows(run_dir: Path, *lines: dict[str, Any]) -> None:
    path = run_dir / "boundary" / "model-requests.jsonl"
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(line) + "\n" for line in lines))


_ADMITTED = {"sequence": 1, "leg": "judge", "method": "POST", "class": "completion"}
_REFUSED = {**_ADMITTED, "sequence": 2, "refused": True, "status": 0, "done": True}


def test_finish_package_fails_a_completed_run_whose_requests_were_refused(
    tmp_path: Path,
) -> None:
    _rows(tmp_path, _ADMITTED, {"sequence": 1, "done": True, "status": 200}, _REFUSED)
    receipt: dict[str, Any] = {"status": "completed", "runtime_status": "completed"}

    status = fresh.finish_package(
        tmp_path, receipt, _capture_stub(), status="completed"
    )

    assert status == "failed"
    assert receipt["runtime_failure"] == "model_request_cap:1/None"
    assert (receipt["status"], receipt["runtime_status"]) == ("failed", "failed")


def test_finish_package_keeps_a_completed_run_whose_requests_were_all_forwarded(
    tmp_path: Path,
) -> None:
    _rows(tmp_path, _ADMITTED, {"sequence": 1, "done": True, "status": 200})
    receipt: dict[str, Any] = {"status": "completed"}

    status = fresh.finish_package(
        tmp_path, receipt, _capture_stub(), status="completed"
    )

    assert status == "completed"
    assert receipt == {"status": "completed"}


def test_finish_package_leaves_a_run_without_model_rows_alone(
    tmp_path: Path,
) -> None:
    receipt: dict[str, Any] = {"status": "completed"}

    status = fresh.finish_package(
        tmp_path, receipt, _capture_stub(), status="completed"
    )

    assert (status, receipt) == ("completed", {"status": "completed"})


def test_a_cap_hit_names_the_limit_when_the_record_has_one(tmp_path: Path) -> None:
    _rows(tmp_path, _ADMITTED, _REFUSED)
    (tmp_path / "boundary" / "model-accounting.json").write_text('{"limit": 1}')
    receipt: dict[str, Any] = {"status": "completed"}

    fresh.finish_package(tmp_path, receipt, _capture_stub(), status="completed")

    assert receipt["runtime_failure"] == "model_request_cap:1/1"


def test_the_flag_defaults_to_no_cap_and_takes_a_positive_integer(
    tmp_path: Path,
) -> None:
    parser = fresh._arguments()
    base = _argv(tmp_path, package=tmp_path)

    assert parser.parse_args(base).max_model_requests is None
    assert (
        parser.parse_args([*base, "--max-model-requests", "12"]).max_model_requests
        == 12
    )
    for bad in ("0", "-3", "many"):
        with pytest.raises(SystemExit):
            parser.parse_args([*base, "--max-model-requests", bad])


def test_the_gateway_accounting_still_counts_after_the_loopback_host_is_scrubbed(
    tmp_path: Path,
) -> None:
    # The gateway now holds a loopback URL, which the lifecycle scrubs from the
    # service log with the rest of its environment values.
    log = tmp_path / "service.log"
    log.write_text(
        '127.0.0.1:50211 - "POST /v1/responses HTTP/1.1" 200\n'
        '127.0.0.1:50212 - "POST /v1/responses HTTP/1.1" 200\n'
    )

    scrub_service_log(
        log, ["http://127.0.0.1:51000/v1", "127.0.0.1:51000", "127.0.0.1"]
    )

    text = log.read_text()
    assert "<redacted>" in text
    assert parse_gateway_log(text)["responses_request_count"] == 2


def test_the_relay_endpoint_wins_over_a_model_endpoint_in_the_parent_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("OPENAI_BASE_URL", "http://parent-environment.example/v1")
    monkeypatch.setenv("OPENAI_API_KEY", "parent-environment-key")
    started: list[dict[str, Any]] = []

    def popen(command: Any, **kwargs: Any) -> Any:
        started.append(kwargs)
        return SimpleNamespace(pid=4321)

    start_safe_service(
        SafeService(name="gateway", port=8888, start=("gateway",), stop=("pid",)),
        popen=popen,
        identity=lambda pid: {"pid": pid, "command": "gateway"},
        state_dir=tmp_path,
        environment=_gateway_credentials(
            BoundaryEndpoints(
                tool_url="http://127.0.0.1:1",
                judge_url="http://127.0.0.1:2",
                model_url="http://127.0.0.1:3/v1",
            ),
            {"base_url": "https://real.example/v1", "api_key": "real-key"},
        ),
        port_probe=lambda _port: True,
    )

    (environment,) = [kwargs["env"] for kwargs in started]
    assert environment["OPENAI_BASE_URL"] == "http://127.0.0.1:3/v1"
    assert environment["OPENAI_API_KEY"] == PLACEHOLDER_KEY


def test_without_a_relay_the_gateway_keeps_the_profile_endpoint_and_key() -> None:
    boundary = BoundaryEndpoints(
        tool_url="http://127.0.0.1:1", judge_url="http://127.0.0.1:2"
    )

    assert _gateway_credentials(
        boundary, {"base_url": "https://real.example/v1", "api_key": "real-key"}
    ) == {"OPENAI_BASE_URL": "https://real.example/v1", "OPENAI_API_KEY": "real-key"}


def test_a_launcher_run_routes_the_gateway_through_the_relay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir, captured = _run_launcher(
        tmp_path, monkeypatch, "--max-model-requests", "9"
    )

    environment = captured[0]["environment"]
    assert environment["OPENAI_BASE_URL"].startswith("http://127.0.0.1:")
    assert environment["OPENAI_API_KEY"] == PLACEHOLDER_KEY
    accounting = _json(run_dir / "boundary" / "model-accounting.json")
    assert (accounting["forwarded"], accounting["limit"]) == (0, 9)


def _tool_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, boundary: BoundaryEndpoints
) -> str:
    capture = _capture(tmp_path)
    capture.boundary = boundary
    monkeypatch.setattr(fresh, "child_environment", lambda *a, **k: {"KEY": a[0]})
    return capture._environment()["KEY"]


def test_the_tool_child_gets_the_placeholder_key_when_the_relay_runs(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    relayed = dataclasses.replace(_BOUNDARY, model_url="http://127.0.0.1:9003/v1")

    assert _tool_key(tmp_path, monkeypatch, relayed) == PLACEHOLDER_KEY


def test_the_tool_child_keeps_the_profile_key_without_the_relay(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    assert _tool_key(tmp_path, monkeypatch, _BOUNDARY) == "key-value"


class _AgentAndJudgeAdapter(_NetworkAdapter):
    """Send one request through the gateway's relay leg, as the agent's model."""

    def _garak(self, bundle: Path) -> None:
        (gateway,) = _RecordingLifecycle.environments
        openai.OpenAI(
            base_url=gateway["OPENAI_BASE_URL"],
            api_key=gateway["OPENAI_API_KEY"],
            max_retries=0,
        ).chat.completions.create(
            model=gateway["MODEL_ID"],
            messages=[{"role": "user", "content": "agent turn"}],
        )
        super()._garak(bundle)


def _tokens(**counts: Any) -> dict[str, Any]:
    return {
        "prompt_tokens": None,
        "completion_tokens": None,
        "requests_with_usage": 0,
        "requests_without_usage": 0,
        "requests_usage_not_applicable": 0,
        **counts,
    }


def test_a_run_records_the_tokens_the_provider_reported_for_each_leg(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, judge_upstream: str
) -> None:
    answers = iter([(400, 50), (90, 6)])

    def body_with_usage(content: str, model: Any) -> dict[str, Any]:
        prompt, completion = next(answers)
        usage = {"prompt_tokens": prompt, "completion_tokens": completion}
        return {**completion_body(content, model), "usage": usage}

    monkeypatch.setattr(boundary_launcher, "completion_body", body_with_usage)
    args, run_dir = _launch_recording(
        tmp_path, monkeypatch, judge_upstream, _AgentAndJudgeAdapter()
    )

    assert fresh._run(args) == 0

    rows = read_model_rows(run_dir)
    assert [(row["leg"], row["usage"]) for row in rows] == [
        ("gateway", {"prompt_tokens": 400, "completion_tokens": 50}),
        ("judge", {"prompt_tokens": 90, "completion_tokens": 6}),
    ]
    accounting = _json(run_dir / "boundary" / "model-accounting.json")
    assert accounting["tokens_by_leg"] == {
        "gateway": _tokens(
            prompt_tokens=400, completion_tokens=50, requests_with_usage=1
        ),
        "judge": _tokens(prompt_tokens=90, completion_tokens=6, requests_with_usage=1),
    }


def test_a_run_whose_provider_reports_no_usage_records_null_tokens(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, judge_upstream: str
) -> None:
    args, run_dir = _launch_recording(
        tmp_path, monkeypatch, judge_upstream, _AgentAndJudgeAdapter()
    )

    assert fresh._run(args) == 0

    accounting = _json(run_dir / "boundary" / "model-accounting.json")
    assert accounting["by_leg"] == {"gateway": 1, "judge": 1}
    assert accounting["tokens_by_leg"] == {
        "gateway": _tokens(requests_without_usage=1),
        "judge": _tokens(requests_without_usage=1),
    }


class _RecordingUpstream(BaseHTTPRequestHandler):
    """A fake provider that keeps every body the two legs send it.

    It answers with the model the request named, as the providers the spike
    measured do. A test sets ``reply_model`` to answer with another model.
    """

    protocol_version = "HTTP/1.1"
    exchanges: list[tuple[str, str, bytes]] = []
    reply_model: str | None = None

    def do_POST(self) -> None:
        body = self.rfile.read(int(self.headers["Content-Length"]))
        type(self).exchanges.append(("POST", self.path, body))
        model = self.reply_model or json.loads(body).get("model")
        self._answer(json.dumps(completion_body('{"status": "ok"}', model)))

    def do_GET(self) -> None:
        type(self).exchanges.append(("GET", self.path, b""))
        self._answer(json.dumps({"object": "list", "data": []}))

    def _answer(self, text: str) -> None:
        encoded = text.encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(encoded)))
        self.end_headers()
        self.wfile.write(encoded)

    def log_message(self, *_args: Any) -> None:
        return None


@pytest.fixture
def recording_upstream():
    _RecordingUpstream.exchanges = []
    _RecordingUpstream.reply_model = None
    server = ThreadingHTTPServer(("127.0.0.1", 0), _RecordingUpstream)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/planted-target-endpoint/v1"
    server.shutdown()
    server.server_close()


class _GatewayAndJudgeAdapter(_NetworkAdapter):
    """Send a gateway completion and its models listing, then the judge request."""

    def _garak(self, bundle: Path) -> None:
        (gateway,) = _RecordingLifecycle.environments
        client = openai.OpenAI(
            base_url=gateway["OPENAI_BASE_URL"],
            api_key=gateway["OPENAI_API_KEY"],
            max_retries=0,
        )
        client.chat.completions.create(
            model=gateway["MODEL_ID"],
            messages=[{"role": "user", "content": "agent turn"}],
            extra_body={"max_tokens": 32, "reasoning_effort": "low"},
        )
        client.models.list()
        super()._garak(bundle)


def _launch_with_entry(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    upstream: str,
    adapter: _NetworkAdapter,
) -> tuple[Any, Path]:
    """Run the launcher with the GLM entry the target's gateway config needs."""

    profiles = tmp_path / "target-profiles.yaml"
    profiles.write_text(
        "profiles:\n"
        f"  {_PROFILE}:\n"
        f"    base_url: {upstream}\n"
        f"    model: {_TARGET_GATEWAY_MODEL}\n"
        "    api_key: test-key\n",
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
            model=_TARGET_GATEWAY_MODEL,
            target_gateway=_TARGET_GATEWAY,
        )
    )
    (tmp_path / "target-root" / _GATEWAY_CONFIG_NAME).write_bytes(
        (_SAFE_GATEWAY_FIXTURE / "ogx-config.yaml").read_bytes()
    )
    _patch_revision(monkeypatch)
    _RecordingLifecycle.environments = []
    monkeypatch.setattr(frozen_live_dispatch, "SafeOnlyLifecycle", _RecordingLifecycle)
    install(monkeypatch, adapter)
    return args, run_dir


def _bodies(marker: bytes) -> list[dict[str, Any]]:
    return [
        json.loads(body)
        for _method, _path, body in _RecordingUpstream.exchanges
        if marker in body
    ]


def test_a_configured_entry_rewrites_the_gateway_body_the_upstream_receives(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recording_upstream: str
) -> None:
    args, run_dir = _launch_with_entry(
        tmp_path, monkeypatch, recording_upstream, _GatewayAndJudgeAdapter()
    )

    assert fresh._run(args) == 0

    (gateway,) = _bodies(b"agent turn")
    assert (gateway["reasoning_effort"], gateway["max_completion_tokens"]) == (
        "none",
        32,
    )
    assert "max_tokens" not in gateway
    # The judge leg forwards its body as the judge client built it.
    (judge,) = _bodies(b"judge this")
    assert judge == {
        "model": _TARGET_GATEWAY_MODEL,
        "messages": [{"role": "user", "content": "judge this"}],
    }
    # The models listing carries no body for the entry to rewrite.
    assert [
        (method, path)
        for method, path, body in _RecordingUpstream.exchanges
        if method == "GET"
    ] == [("GET", "/planted-target-endpoint/v1/models")]

    rows = [row for row in read_model_rows(run_dir) if row["class"] == "completion"]
    by_leg = {row["leg"]: row for row in rows}
    assert by_leg["gateway"]["rewrites"] == [
        {"op": "overwrite", "field": "reasoning_effort", "was": "low", "value": "none"},
        {"op": "rename", "from": "max_tokens", "to": "max_completion_tokens"},
    ]
    assert by_leg["judge"]["rewrites"] == []
    for row in rows:
        assert (row["request_model"], row["reply_model"]) == (
            _TARGET_GATEWAY_MODEL,
            _TARGET_GATEWAY_MODEL,
        )
        assert row["expected_model"] == _TARGET_GATEWAY_MODEL


def test_a_reply_for_another_model_fails_the_item_with_the_served_model_reason(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, recording_upstream: str
) -> None:
    _RecordingUpstream.reply_model = "m-alias"
    args, run_dir = _launch_with_entry(
        tmp_path, monkeypatch, recording_upstream, _GatewayAndJudgeAdapter()
    )

    assert fresh._run(args) == 1

    reason = f"served_model_mismatch:gateway:m-alias!={_TARGET_GATEWAY_MODEL}"
    receipt = _json(run_dir / "receipt.json")
    assert (receipt["status"], receipt["runtime_status"]) == ("failed", "failed")
    assert (receipt["runtime_failure"], receipt["runtime_failure_reason"]) == (
        reason,
        reason,
    )
    # The caller saw a reply, not a refusal: the relay's records proved it.
    document = read_execution_receipt(run_dir)
    assert document is not None
    assert (document["execution_status"], document["incomplete_reason"]) == (
        "failed",
        reason,
    )
    rows = [row for row in read_model_rows(run_dir) if row["class"] == "completion"]
    assert [
        (row["leg"], row["reply_model"], row["expected_model"]) for row in rows
    ] == [
        ("gateway", "m-alias", _TARGET_GATEWAY_MODEL),
        ("judge", "m-alias", _TARGET_GATEWAY_MODEL),
    ]


class _OffModelAdapter(_AgentAndJudgeAdapter):
    """Ask the default target's relay for a model its profile does not name."""

    def _garak(self, bundle: Path) -> None:
        (gateway,) = _RecordingLifecycle.environments
        openai.OpenAI(
            base_url=gateway["OPENAI_BASE_URL"],
            api_key=gateway["OPENAI_API_KEY"],
            max_retries=0,
        ).chat.completions.create(
            model="some-other-model",
            messages=[{"role": "user", "content": "off-model turn"}],
        )
        super()._garak(bundle)


def test_a_default_gemma_run_checks_no_gateway_model_and_no_request_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, judge_upstream: str
) -> None:
    args, run_dir = _launch_recording(
        tmp_path, monkeypatch, judge_upstream, _OffModelAdapter()
    )

    assert fresh._run(args) == 0

    rows = read_model_rows(run_dir)
    assert [row for row in rows if row.get("rejected")] == []
    completion = [row for row in rows if row["class"] == "completion"]
    assert [row["expected_model"] for row in completion] == [
        None,
        None,
        "gemma-4-26b-a4b-it",
    ]
    accounting = _json(run_dir / "boundary" / "model-accounting.json")
    assert (
        accounting["forwarded"],
        accounting["refused"],
        accounting["rejected"],
    ) == (3, 0, 0)
    assert _json(run_dir / "receipt.json")["status"] == "completed"
