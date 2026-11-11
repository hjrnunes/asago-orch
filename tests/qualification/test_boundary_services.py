"""The per-package boundary services: endpoints while running, records after."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import openai
import pytest
from judge_response import completion_body

from asago_orch.qualification.boundary import loopback
from asago_orch.qualification.boundary.model_relay import PLACEHOLDER_KEY
from asago_orch.qualification.boundary.services import (
    BoundaryEndpoints,
    BoundaryServices,
)

_TARGET = "http://127.0.0.1:8892/sse"
_JUDGE = ("https://judge.example.test/v1", "planted-services-credential-0000")


def _upstream(request: httpx.Request) -> httpx.Response:
    return httpx.Response(
        200, content=iter([json.dumps(completion_body("{}", "m")).encode()])
    )


def test_endpoints_are_loopback_and_carry_only_the_placeholder_key(
    tmp_path: Path,
) -> None:
    with BoundaryServices(
        run_dir=tmp_path, target_url=_TARGET, model=(*_JUDGE, None)
    ) as b:
        endpoints = b.endpoints()

    assert isinstance(endpoints, BoundaryEndpoints)
    assert endpoints.tool_url.startswith("http://127.0.0.1:")
    assert endpoints.tool_url.endswith("/sse")
    assert endpoints.tool_url != _TARGET
    assert endpoints.judge_url.startswith("http://127.0.0.1:")
    assert endpoints.judge_url.endswith("/v1")
    assert endpoints.judge_key == PLACEHOLDER_KEY
    assert endpoints.judge_url == b.judge_relay.url


def test_exit_writes_the_mcp_gateway_and_model_records(tmp_path: Path) -> None:
    log = tmp_path / "runtime_state" / "gateway" / "service.log"
    log.parent.mkdir(parents=True)
    log.write_text('127.0.0.1:1 - "POST /v1/responses HTTP/1.1" 200\n')
    services = BoundaryServices(
        run_dir=tmp_path,
        target_url=_TARGET,
        model=(*_JUDGE, None),
        model_transport=httpx.MockTransport(_upstream),
    )

    with services as boundary:
        endpoints = boundary.endpoints()
        client = openai.OpenAI(
            base_url=endpoints.judge_url, api_key=endpoints.judge_key, max_retries=0
        )
        client.chat.completions.create(
            model="m", messages=[{"role": "user", "content": "q"}]
        )
        boundary.expected_request_count = lambda: 1

    calls = tmp_path / "mcp_capture" / "calls.jsonl"
    rows = tmp_path / "boundary" / "model-requests.jsonl"
    model = tmp_path / "boundary" / "model-accounting.json"
    gateway = tmp_path / "boundary" / "gateway-accounting.json"
    assert calls.read_text() == ""
    assert model.is_file()
    assert json.loads(model.read_text())["by_leg"]["judge"] == 1
    assert not (tmp_path / "boundary" / "judge-exchanges.jsonl").exists()
    assert json.loads(gateway.read_text())["matches_expected"] is True
    for path in (calls, rows, model, gateway):
        assert _JUDGE[1] not in path.read_text()
        assert "judge.example.test" not in path.read_text()


def test_records_are_written_when_the_run_raises(tmp_path: Path) -> None:
    try:
        with BoundaryServices(run_dir=tmp_path, target_url=_TARGET):
            raise RuntimeError("execute failed")
    except RuntimeError:
        pass

    assert (tmp_path / "mcp_capture" / "calls.jsonl").is_file()
    assert not (tmp_path / "boundary" / "judge-exchanges.jsonl").exists()
    record = json.loads((tmp_path / "boundary" / "gateway-accounting.json").read_text())
    assert record["log_present"] is False
    assert record["expected_request_count"] is None


def test_a_sink_reaches_the_mcp_proxy_and_a_run_without_one_has_none(
    tmp_path: Path,
) -> None:
    class Sink:
        token_header = "X-Test-Session"

        def push(self, token: str, record: dict) -> bool:
            return True

    with BoundaryServices(
        run_dir=tmp_path, target_url=_TARGET, sink=Sink()
    ) as with_sink:
        assert with_sink.mcp.recorder.token_header == "X-Test-Session"
    with BoundaryServices(run_dir=tmp_path, target_url=_TARGET) as without:
        assert without.mcp.recorder.token_header is None


def test_every_listener_draws_from_the_range_less_the_launchers_ports(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # A run on 18300-18399 that must also keep its gateway and target ports
    # clear: each of the three listeners takes the next candidate in range and
    # is told which ports are already taken.
    monkeypatch.setenv("ASAGO_ORCH_FREE_PORT_RANGE", "18300-18399")
    asked: list[set[int]] = []

    def choose(*, excluded: Any = (), **_options: Any) -> int:
        asked.append(set(excluded))
        return 18300 + len(asked) - 1

    monkeypatch.setattr(loopback, "select_free_port", choose)
    services = BoundaryServices(
        run_dir=tmp_path,
        target_url=_TARGET,
        model=("https://gateway.example.test/v1", "gateway-credential-0000", None),
        excluded=(8321, 8892),
    )

    with services as boundary:
        endpoints = boundary.endpoints()
        listeners = [boundary.mcp, boundary.gateway_relay, boundary.judge_relay]

    ports = [service.port for service in listeners if service is not None]
    assert [18300, 18301, 18302] == ports
    assert all(18300 <= port <= 18399 for port in ports)
    # Every listener's port is reported, so the launcher can keep a port it
    # reserves later clear of all three and not only the gateway leg.
    assert endpoints.ports == (18300, 18301, 18302)
    assert endpoints.model_url == "http://127.0.0.1:18301/v1"
    assert endpoints.judge_url == f"http://127.0.0.1:{services.judge_relay.port}/v1"
    assert asked == [{8321, 8892}] * 3
