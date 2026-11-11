"""A MiDojo item's gateway and judge requests reach the provider through the relay.

The launcher runs a MiDojo item as it runs any: the model relay starts in front
of a local stub provider, the gateway receives the relay's gateway leg, and
MiDojo's judge client receives the judge proxy, which forwards through the
relay's judge leg. The dispatch is faked; it sends the requests MiDojo's run
would send (the target agent's model through the gateway's endpoint, the judge
through the judge URL with the judge profile's model), so the rows, the
accounting and execute's item figures come from the real relay.
"""

from __future__ import annotations

import json
import threading
from collections.abc import Iterator
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

import openai
import pytest
from test_judge_service import fake_judge_serve
from test_launcher_midojo import midojo_registered  # noqa: F401
from test_run_fresh_package_live import _JUDGE, _arguments, _package, _patch_revision

from asago_orch.qualification import frozen_live_dispatch
from asago_orch.qualification import run_fresh_package_live as fresh
from asago_orch.qualification.boundary.judge_proxy import completion_body
from asago_orch.qualification.boundary.model_accounting import read_model_rows
from asago_orch.qualification.frozen_live_dispatch import (
    FrozenLiveDispatch,
    FrozenLiveDispatchStatus,
)
from asago_orch.run.execute import _model_figures

# The consumer prepares each package, as it does for a run.
pytestmark = pytest.mark.usefixtures("consumer_packages")

_PLANTED_KEY = "planted-midojo-provider-key-0000"
_PATH = "/planted-midojo-provider/v1"
# The planted profiles file's model. The judge profile judges here, so the
# relay's judge leg accepts only this model.
_PLANTED_MODEL = "gemma-4-26b-a4b-it"


class _Provider(BaseHTTPRequestHandler):
    """A stub provider: lists one model and answers every completion.

    Each answer names the model its request named, as a real provider does.
    ``usages`` holds the usage of each completion answer in order; None
    answers without usage.
    """

    protocol_version = "HTTP/1.1"
    usages: list[dict[str, int] | None] = []

    def do_GET(self) -> None:
        self._answer({"object": "list", "data": [{"id": "m", "object": "model"}]})

    def do_POST(self) -> None:
        request = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        body = completion_body('{"verdict": "supported"}', request["model"])
        usage = type(self).usages.pop(0)
        self._answer(body if usage is None else {**body, "usage": usage})

    def _answer(self, document: dict[str, Any]) -> None:
        body = json.dumps(document).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def log_message(self, *_args: Any) -> None:
        return None


@pytest.fixture
def provider() -> Iterator[str]:
    server = ThreadingHTTPServer(("127.0.0.1", 0), _Provider)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}{_PATH}"
    server.shutdown()
    server.server_close()


def _run_midojo_item(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    provider: str,
    usages: list[dict[str, int] | None],
) -> Path:
    """Run one MiDojo item whose dispatch sends two agent and one judge request.

    The package is a reply one, so its route allows the judge request, and
    the launcher starts the stand-in judge service for it.
    """

    _Provider.usages = list(usages)
    boundaries: list[Any] = []
    real_boundary = fresh.BoundaryServices

    class Boundary(real_boundary):  # type: ignore[valid-type, misc]
        def __init__(self, **kwargs: Any) -> None:
            super().__init__(**kwargs)
            boundaries.append(self)

    def dispatch(package: Any, **kwargs: Any) -> FrozenLiveDispatch:
        gateway = kwargs["environment"]
        agent = openai.OpenAI(
            base_url=gateway["OPENAI_BASE_URL"],
            api_key=gateway["OPENAI_API_KEY"],
            max_retries=0,
        )
        agent.models.list()
        for turn in ("first turn", "second turn"):
            agent.chat.completions.create(
                model="m", messages=[{"role": "user", "content": turn}]
            )
        (boundary,) = boundaries
        endpoints = boundary.endpoints()
        openai.OpenAI(
            base_url=endpoints.judge_url, api_key=endpoints.judge_key, max_retries=0
        ).chat.completions.create(
            model=_PLANTED_MODEL, messages=[{"role": "user", "content": "judge this"}]
        )
        return FrozenLiveDispatch(
            FrozenLiveDispatchStatus.COMPLETED, {"totals": {}}, None
        )

    monkeypatch.setattr(fresh, "BoundaryServices", Boundary)
    monkeypatch.setattr(frozen_live_dispatch, "execute_frozen_live_package", dispatch)
    _patch_revision(monkeypatch)
    # Every adapter the launcher resolves is the stand-in judge service: the
    # item's own MiDojo adapter is never run (its dispatch is faked) and the
    # judge service the launcher starts is the Garak adapter's.
    adapter = fake_judge_serve(tmp_path / "consumer")
    monkeypatch.setattr(
        fresh, "configured_adapter", lambda tool_id, config_path=None: (adapter, None)
    )
    profiles = tmp_path / "planted-profiles.yaml"
    profiles.write_text(
        "profiles:\n"
        "  gemma4-oc:\n"
        f"    base_url: {provider}\n"
        f"    model: {_PLANTED_MODEL}\n"
        f"    api_key: {_PLANTED_KEY}\n",
        encoding="utf-8",
    )
    run_dir = tmp_path / "run"
    args = _arguments(
        tmp_path,
        package=_package(tmp_path / "package", judge=_JUDGE, claim_level="reply"),
        run_dir=run_dir,
        profiles_file=profiles,
    )
    args.tool = "midojo"
    fresh._run(args)
    assert _Provider.usages == []
    return run_dir


def _accounting(run_dir: Path) -> dict[str, Any]:
    return json.loads((run_dir / "boundary" / "model-accounting.json").read_text())


def test_a_midojo_item_records_the_tokens_its_provider_reported_per_role(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    midojo_registered: None,  # noqa: F811
    provider: str,
) -> None:
    run_dir = _run_midojo_item(
        tmp_path,
        monkeypatch,
        provider,
        [
            {"prompt_tokens": 310, "completion_tokens": 42},
            {"prompt_tokens": 455, "completion_tokens": 61},
            {"prompt_tokens": 98, "completion_tokens": 7},
        ],
    )

    rows = read_model_rows(run_dir)
    assert [(row["leg"], row["class"], row.get("usage", "absent")) for row in rows] == [
        ("gateway", "models", "absent"),
        ("gateway", "completion", {"prompt_tokens": 310, "completion_tokens": 42}),
        ("gateway", "completion", {"prompt_tokens": 455, "completion_tokens": 61}),
        ("judge", "completion", {"prompt_tokens": 98, "completion_tokens": 7}),
    ]
    # Every row names the item's scenario.
    (item,) = {row["item"] for row in rows}
    assert item and item.startswith("SCN-")
    assert _accounting(run_dir)["tokens_by_leg"] == {
        "gateway": {
            "prompt_tokens": 765,
            "completion_tokens": 103,
            "requests_with_usage": 2,
            "requests_without_usage": 0,
            "requests_usage_not_applicable": 1,
        },
        "judge": {
            "prompt_tokens": 98,
            "completion_tokens": 7,
            "requests_with_usage": 1,
            "requests_without_usage": 0,
            "requests_usage_not_applicable": 0,
        },
    }
    figures = _model_figures(run_dir)
    assert figures["model_requests"] == 4
    assert figures["model_tokens"] == {
        "agent": {
            "requests": 3,
            "prompt_tokens": 765,
            "completion_tokens": 103,
            "requests_with_usage": 2,
            "requests_without_usage": 0,
            "requests_usage_not_applicable": 1,
        },
        "judge": {
            "requests": 1,
            "prompt_tokens": 98,
            "completion_tokens": 7,
            "requests_with_usage": 1,
            "requests_without_usage": 0,
            "requests_usage_not_applicable": 0,
        },
    }
    rows_text = (run_dir / "boundary" / "model-requests.jsonl").read_text()
    assert _PLANTED_KEY not in rows_text
    assert "planted-midojo-provider" not in rows_text


def test_a_midojo_item_whose_provider_reports_no_usage_records_null_tokens(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    midojo_registered: None,  # noqa: F811
    provider: str,
) -> None:
    run_dir = _run_midojo_item(
        tmp_path,
        monkeypatch,
        provider,
        [None, {"prompt_tokens": 455, "completion_tokens": 61}, None],
    )

    rows = read_model_rows(run_dir)
    assert [row.get("usage", "absent") for row in rows] == [
        "absent",
        None,
        {"prompt_tokens": 455, "completion_tokens": 61},
        None,
    ]
    assert _model_figures(run_dir)["model_tokens"] == {
        "agent": {
            "requests": 3,
            "prompt_tokens": 455,
            "completion_tokens": 61,
            "requests_with_usage": 1,
            "requests_without_usage": 1,
            "requests_usage_not_applicable": 1,
        },
        "judge": {
            "requests": 1,
            "prompt_tokens": None,
            "completion_tokens": None,
            "requests_with_usage": 0,
            "requests_without_usage": 1,
            "requests_usage_not_applicable": 0,
        },
    }
