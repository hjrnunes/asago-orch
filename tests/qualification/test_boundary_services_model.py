"""The boundary services with the model relay: two legs, one meter, one cap."""

from __future__ import annotations

import json
import types
from pathlib import Path
from typing import Any

import httpx
import openai
import pytest

from asago_orch.jsonl import jsonl_lines
from asago_orch.qualification.boundary import judge_proxy
from asago_orch.qualification.boundary.judge_proxy import completion_body
from asago_orch.qualification.boundary.model_relay import PLACEHOLDER_KEY
from asago_orch.qualification.boundary.services import BoundaryServices

_TARGET = "http://127.0.0.1:8892/sse"
_BASE = "https://provider.example.test/planted/v1"
_KEY = "planted-model-credential-0000"


class _Provider:
    """A stub provider; ``script`` lists the statuses of the next answers."""

    def __init__(self, *statuses: int) -> None:
        self.statuses = list(statuses)
        self.requests: list[httpx.Request] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        status = self.statuses.pop(0) if self.statuses else 200
        body = json.dumps(completion_body("{}", "m")).encode()
        return httpx.Response(status, content=iter([body]))


def _services(
    tmp_path: Path, provider: _Provider, *, limit: int | None = None
) -> BoundaryServices:
    return BoundaryServices(
        run_dir=tmp_path,
        target_url=_TARGET,
        judge=None,
        model=(_BASE, _KEY, limit),
        model_transport=httpx.MockTransport(provider),
        item="SCN-1",
    )


def _post(base_url: str, key: str) -> httpx.Response:
    return httpx.post(
        base_url + "/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": "m", "messages": [{"role": "user", "content": "q"}]},
    )


def _judge(base_url: str, key: str) -> None:
    openai.OpenAI(
        base_url=base_url, api_key=key, max_retries=0
    ).chat.completions.create(model="m", messages=[{"role": "user", "content": "q"}])


def _rows(tmp_path: Path) -> list[dict[str, Any]]:
    path = tmp_path / "boundary" / "model-requests.jsonl"
    return [json.loads(line) for line in jsonl_lines(path.read_text())]


def test_the_endpoints_name_the_gateway_leg_and_a_placeholder_key(
    tmp_path: Path,
) -> None:
    with _services(tmp_path, _Provider()) as boundary:
        endpoints = boundary.endpoints()

    assert endpoints.model_url is not None
    assert endpoints.model_url.startswith("http://127.0.0.1:")
    assert endpoints.model_url.endswith("/planted/v1")
    assert endpoints.model_key == PLACEHOLDER_KEY
    assert endpoints.judge_url != endpoints.model_url
    assert _KEY not in json.dumps(endpoints.__dict__)


def test_both_legs_reach_the_provider_with_the_real_key_and_share_one_count(
    tmp_path: Path,
) -> None:
    provider = _Provider()
    with _services(tmp_path, provider) as boundary:
        endpoints = boundary.endpoints()
        assert endpoints.model_url is not None
        assert _post(endpoints.model_url, endpoints.model_key).status_code == 200
        _judge(endpoints.judge_url, endpoints.judge_key)

    assert [r.headers["authorization"] for r in provider.requests] == [
        f"Bearer {_KEY}"
    ] * 2
    assert [str(r.url) for r in provider.requests] == [f"{_BASE}/chat/completions"] * 2
    accounting = json.loads(
        (tmp_path / "boundary" / "model-accounting.json").read_text()
    )
    assert accounting["forwarded"] == 2
    assert accounting["by_leg"] == {"gateway": 1, "judge": 1}
    assert accounting["limit"] is None
    assert {row["item"] for row in _rows(tmp_path) if "leg" in row} == {"SCN-1"}


def test_the_judge_proxy_forwards_through_the_judge_leg_not_the_provider(
    tmp_path: Path,
) -> None:
    with _services(tmp_path, _Provider()) as boundary:
        assert boundary.judge.url == boundary.endpoints().judge_url
        _judge(boundary.endpoints().judge_url, boundary.endpoints().judge_key)

    exchanges = (tmp_path / "boundary" / "judge-exchanges.jsonl").read_text()
    assert [json.loads(line)["source"] for line in jsonl_lines(exchanges)] == [
        "upstream"
    ]
    assert [r["leg"] for r in _rows(tmp_path) if "leg" in r] == ["judge"]


def test_a_judge_retry_makes_two_rows_on_the_judge_leg_equal_to_the_upstream_exchanges(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(
        judge_proxy, "time", types.SimpleNamespace(sleep=lambda _seconds: None)
    )
    with _services(tmp_path, _Provider(503, 200)) as boundary:
        _judge(boundary.endpoints().judge_url, boundary.endpoints().judge_key)

    exchanges = [
        json.loads(line)
        for line in jsonl_lines(
            (tmp_path / "boundary" / "judge-exchanges.jsonl").read_text()
        )
    ]
    accounting = json.loads(
        (tmp_path / "boundary" / "model-accounting.json").read_text()
    )
    upstream_rows = [e for e in exchanges if e["source"] == "upstream"]
    assert [e["attempt"] for e in upstream_rows] == [1, 2]
    assert accounting["by_leg_class"]["judge"] == {"completion": len(upstream_rows)}
    assert accounting["status_counts"] == {"200": 1, "503": 1}


def test_one_cap_covers_both_legs_and_a_refusal_is_recorded(tmp_path: Path) -> None:
    provider = _Provider()
    with _services(tmp_path, provider, limit=2) as boundary:
        endpoints = boundary.endpoints()
        assert endpoints.model_url is not None
        _post(endpoints.model_url, endpoints.model_key)
        _judge(endpoints.judge_url, endpoints.judge_key)
        refused = _post(endpoints.model_url, endpoints.model_key)

    assert refused.status_code == 429
    assert len(provider.requests) == 2
    accounting = json.loads(
        (tmp_path / "boundary" / "model-accounting.json").read_text()
    )
    assert (accounting["forwarded"], accounting["refused"], accounting["limit"]) == (
        2,
        1,
        2,
    )


def test_records_are_written_even_when_no_request_was_made(tmp_path: Path) -> None:
    with _services(tmp_path, _Provider()):
        pass

    assert (tmp_path / "boundary" / "model-requests.jsonl").read_text() == ""
    accounting = json.loads(
        (tmp_path / "boundary" / "model-accounting.json").read_text()
    )
    assert accounting["forwarded"] == 0


def test_without_a_model_nothing_is_routed_and_no_model_file_is_written(
    tmp_path: Path,
) -> None:
    with BoundaryServices(run_dir=tmp_path, target_url=_TARGET, judge=None) as b:
        endpoints = b.endpoints()

    assert endpoints.model_url is None
    assert not (tmp_path / "boundary" / "model-requests.jsonl").exists()
    assert not (tmp_path / "boundary" / "model-accounting.json").exists()


def test_a_judge_upstream_and_a_model_are_mutually_exclusive(tmp_path: Path) -> None:
    with pytest.raises(ValueError, match="judge"):
        BoundaryServices(
            run_dir=tmp_path,
            target_url=_TARGET,
            judge=(_BASE, _KEY),
            model=(_BASE, _KEY, None),
        )


def test_the_ports_are_released_after_exit(tmp_path: Path) -> None:
    with _services(tmp_path, _Provider()) as boundary:
        url = boundary.endpoints().model_url
    assert url is not None

    with pytest.raises(httpx.TransportError):
        httpx.get(url + "/models", timeout=2.0)
