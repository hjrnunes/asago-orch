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
from asago_orch.qualification.boundary.model_accounting import read_model_rows
from asago_orch.qualification.boundary.model_relay import PLACEHOLDER_KEY
from asago_orch.qualification.boundary.services import BoundaryServices

_TARGET = "http://127.0.0.1:8892/sse"
_BASE = "https://provider.example.test/planted/v1"
_KEY = "planted-model-credential-0000"
_TARGET_BASE = "https://target-provider.example.test/gateway/v1"
_TARGET_KEY = "target-model-credential-1111"
_JUDGE_BASE = "https://judge-provider.example.test/judge/v1"
_JUDGE_KEY = "judge-model-credential-2222"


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
    tmp_path: Path,
    provider: _Provider,
    *,
    limit: int | None = None,
    expected_gateway_model: str | None = None,
) -> BoundaryServices:
    return BoundaryServices(
        run_dir=tmp_path,
        target_url=_TARGET,
        judge=None,
        model=(_BASE, _KEY, limit),
        model_transport=httpx.MockTransport(provider),
        item="SCN-1",
        expected_gateway_model=expected_gateway_model,
    )


def _post(base_url: str, key: str) -> httpx.Response:
    return _post_model(base_url, key, "m")


def _post_model(base_url: str, key: str, model: str) -> httpx.Response:
    return httpx.post(
        base_url + "/chat/completions",
        headers={"Authorization": f"Bearer {key}"},
        json={"model": model, "messages": [{"role": "user", "content": "q"}]},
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


def test_three_model_refusals_leave_the_cap_for_one_request(tmp_path: Path) -> None:
    # OGX shows the caller an HTTP 500 and retries the relay's 409 twice, so one
    # refused call leaves three rejected rows.
    provider = _Provider()
    with _services(
        tmp_path, provider, limit=1, expected_gateway_model="m-expected"
    ) as boundary:
        endpoints = boundary.endpoints()
        assert endpoints.model_url is not None
        refusals = [
            _post_model(endpoints.model_url, endpoints.model_key, "m-other")
            for _ in range(3)
        ]
        accepted = _post_model(endpoints.model_url, endpoints.model_key, "m-expected")

    assert [reply.status_code for reply in refusals] == [409, 409, 409]
    assert accepted.status_code == 200
    assert len(provider.requests) == 1
    accounting = json.loads(
        (tmp_path / "boundary" / "model-accounting.json").read_text()
    )
    assert (
        accounting["forwarded"],
        accounting["refused"],
        accounting["rejected"],
    ) == (1, 0, 3)
    rejected = [row for row in read_model_rows(tmp_path) if row.get("rejected")]
    assert [
        (row["status"], row["request_model"], row["expected_model"]) for row in rejected
    ] == [(409, "m-other", "m-expected")] * 3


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


class _TwoProviders:
    """Two stub providers, one per leg's upstream; each keeps its own requests."""

    def __init__(self) -> None:
        self.target = _Provider()
        self.judge = _Provider()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.url.host == httpx.URL(_TARGET_BASE).host:
            return self.target(request)
        if request.url.host == httpx.URL(_JUDGE_BASE).host:
            return self.judge(request)
        raise AssertionError(f"unexpected upstream {request.url}")


def _per_leg_services(
    tmp_path: Path,
    providers: _TwoProviders,
    *,
    limit: int | None = None,
    target_gateway: Any = None,
    expected_gateway_model: str | None = None,
    expected_judge_model: str | None = None,
) -> BoundaryServices:
    return BoundaryServices(
        run_dir=tmp_path,
        target_url=_TARGET,
        judge=None,
        model=(_TARGET_BASE, _TARGET_KEY, limit),
        judge_model_upstream=(_JUDGE_BASE, _JUDGE_KEY),
        model_transport=httpx.MockTransport(providers),
        item="SCN-1",
        target_gateway=target_gateway,
        expected_gateway_model=expected_gateway_model,
        expected_judge_model=expected_judge_model,
    )


def test_each_leg_reaches_its_own_upstream_with_only_its_own_key(
    tmp_path: Path,
) -> None:
    providers = _TwoProviders()
    with _per_leg_services(tmp_path, providers) as boundary:
        endpoints = boundary.endpoints()
        assert endpoints.model_url is not None
        assert _post(endpoints.model_url, endpoints.model_key).status_code == 200
        _judge(endpoints.judge_url, endpoints.judge_key)
        # The endpoints carry no upstream key of either leg.
        assert _TARGET_KEY not in json.dumps(endpoints.__dict__)
        assert _JUDGE_KEY not in json.dumps(endpoints.__dict__)

    assert [str(request.url) for request in providers.target.requests] == [
        f"{_TARGET_BASE}/chat/completions"
    ]
    assert [
        request.headers["authorization"] for request in providers.target.requests
    ] == [f"Bearer {_TARGET_KEY}"]
    assert [str(request.url) for request in providers.judge.requests] == [
        f"{_JUDGE_BASE}/chat/completions"
    ]
    assert [
        request.headers["authorization"] for request in providers.judge.requests
    ] == [f"Bearer {_JUDGE_KEY}"]
    # Neither upstream ever sees the other leg's key.
    assert _JUDGE_KEY not in json.dumps(
        [dict(request.headers) for request in providers.target.requests]
    )
    assert _TARGET_KEY not in json.dumps(
        [dict(request.headers) for request in providers.judge.requests]
    )
    accounting = json.loads(
        (tmp_path / "boundary" / "model-accounting.json").read_text()
    )
    assert accounting["by_leg"] == {"gateway": 1, "judge": 1}


def test_one_request_budget_covers_both_legs_across_their_own_upstreams(
    tmp_path: Path,
) -> None:
    providers = _TwoProviders()
    with _per_leg_services(tmp_path, providers, limit=2) as boundary:
        endpoints = boundary.endpoints()
        assert endpoints.model_url is not None
        assert _post(endpoints.model_url, endpoints.model_key).status_code == 200
        _judge(endpoints.judge_url, endpoints.judge_key)
        refused_gateway = _post(endpoints.model_url, endpoints.model_key)
        with pytest.raises(openai.APIStatusError) as refused_judge:
            _judge(endpoints.judge_url, endpoints.judge_key)

    assert refused_gateway.status_code == 429
    assert refused_judge.value.status_code == 429
    assert (len(providers.target.requests), len(providers.judge.requests)) == (1, 1)
    accounting = json.loads(
        (tmp_path / "boundary" / "model-accounting.json").read_text()
    )
    assert (accounting["forwarded"], accounting["refused"], accounting["limit"]) == (
        2,
        2,
        2,
    )


def test_each_leg_refuses_a_model_other_than_its_own_expected_one(
    tmp_path: Path,
) -> None:
    providers = _TwoProviders()
    with _per_leg_services(
        tmp_path,
        providers,
        expected_gateway_model="m",
        expected_judge_model="judge-model",
    ) as boundary:
        endpoints = boundary.endpoints()
        assert endpoints.model_url is not None
        gateway = _post(endpoints.model_url, endpoints.model_key)
        with pytest.raises(openai.APIStatusError) as refused:
            _judge(endpoints.judge_url, endpoints.judge_key)

    assert (gateway.status_code, refused.value.status_code) == (200, 409)
    assert (len(providers.target.requests), len(providers.judge.requests)) == (1, 0)
    by_leg = {row["leg"]: row for row in read_model_rows(tmp_path) if "leg" in row}
    assert by_leg["gateway"]["expected_model"] == "m"
    assert by_leg["judge"]["expected_model"] == "judge-model"


def test_the_target_gateway_entry_rewrites_the_gateway_leg_alone(
    tmp_path: Path,
) -> None:
    providers = _TwoProviders()
    entry = {"reasoning_effort": "none", "token_param": "max_completion_tokens"}
    with _per_leg_services(tmp_path, providers, target_gateway=entry) as boundary:
        endpoints = boundary.endpoints()
        assert endpoints.model_url is not None
        httpx.post(
            endpoints.model_url + "/chat/completions",
            headers={"Authorization": f"Bearer {endpoints.model_key}"},
            json={"model": "m", "max_tokens": 32, "reasoning_effort": "low"},
        )
        _judge(endpoints.judge_url, endpoints.judge_key)

    (gateway,) = providers.target.requests
    assert json.loads(gateway.content) == {
        "model": "m",
        "max_completion_tokens": 32,
        "reasoning_effort": "none",
    }
    (judge,) = providers.judge.requests
    assert b"reasoning_effort" not in judge.content
    by_leg = {row["leg"]: row for row in read_model_rows(tmp_path)}
    assert by_leg["gateway"]["rewrites"] == [
        {"op": "overwrite", "field": "reasoning_effort", "was": "low", "value": "none"},
        {"op": "rename", "from": "max_tokens", "to": "max_completion_tokens"},
    ]
    assert by_leg["judge"]["rewrites"] == []
    assert {leg: row["request_model"] for leg, row in by_leg.items()} == {
        "gateway": "m",
        "judge": "m",
    }
