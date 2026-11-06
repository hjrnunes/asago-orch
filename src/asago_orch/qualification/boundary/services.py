"""The boundary services of one package run, started and stopped together."""

from __future__ import annotations

from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from .gateway_accounting import ServedCount, write_gateway_accounting
from .judge_proxy import PLACEHOLDER_KEY, JudgeProxy
from .loopback import LoopbackService
from .mcp_proxy import CallSink, McpRecordingProxy
from .model_accounting import write_model_accounting
from .model_relay import (
    GATEWAY_LEG,
    JUDGE_LEG,
    ModelMeter,
    ModelRelay,
    rows_path,
)
from .model_relay import PLACEHOLDER_KEY as MODEL_PLACEHOLDER_KEY
from .records import write_private_text


@dataclass(frozen=True)
class BoundaryEndpoints:
    """What the tool may see: loopback URLs and placeholder keys.

    ``model_url`` is the gateway leg of the model relay, with the provider's
    base path kept; None when the run has no relay. ``tool_url`` is None when
    the run has no MCP recording proxy. ``ports`` holds the port of every
    listener the boundary started, the judge leg of the relay included, so the
    launcher can keep a port it reserves later clear of all of them.
    """

    tool_url: str | None
    judge_url: str
    judge_key: str = PLACEHOLDER_KEY
    model_url: str | None = None
    model_key: str = MODEL_PLACEHOLDER_KEY
    ports: tuple[int, ...] = ()


class BoundaryServices:
    """Run the MCP recording proxy and the judge proxy around one package.

    On exit, after the run has stopped the gateway, write
    ``mcp_capture/calls.jsonl``, ``boundary/judge-exchanges.jsonl``, and
    ``boundary/gateway-accounting.json`` under ``run_dir``. Set
    ``expected_request_count`` to report the Responses requests a completed
    run made (one per turn), which the accounting record checks. A ``sink``
    makes the MCP proxy feed each settled tool call to it.

    ``model`` is the provider's ``(base_url, api_key, limit)``. It adds the
    model relay: two loopback listeners (the gateway leg and the judge leg)
    that share one meter and one cap (``limit``, None for no cap), and the
    judge proxy forwards through the judge leg, so each provider key lives
    only in its leg's relay. Exit then also writes
    ``boundary/model-requests.jsonl`` and ``boundary/model-accounting.json``.
    ``judge_model_upstream`` is the judge leg's ``(base_url, api_key)`` when
    the judge runs on another provider; None sends both legs through
    ``model``'s upstream. The legs still share the one meter, so the cap
    counts both. ``judge`` and ``model`` exclude each other. ``item`` and
    ``attempt`` label the relay's rows. ``judge_limit`` is the item's judge
    cap (``max_semantic_judge``), which the judge proxy enforces; None for no
    cap.

    ``target_gateway`` is the target's relay settings, read from its
    ``target_gateways`` entry: a mapping with ``reasoning_effort`` and
    ``token_param``, either absent, and None when it sets neither. Both
    settings reach the gateway leg's relay and no other, so only the
    gateway's requests are rewritten.

    ``expected_gateway_model`` and ``expected_judge_model`` are the models
    each relay leg accepts: a completion request that names another one is
    answered HTTP 409 before it reaches the provider and recorded as a
    rejection. None, the default, accepts any model. The launcher passes the
    target's approved model (none for the default Gemma target) and the
    judge profile's model.

    ``target_url`` None starts no MCP recording proxy (an openshell MiDojo
    item, whose target runs in the sandbox) and writes no
    ``mcp_capture/calls.jsonl``. Set ``served_request_count`` when the
    gateway runs elsewhere: the accounting record then counts what it
    returns instead of the host gateway's log.

    Every listener takes its port from the run's free-port range
    (``select_free_port``), never one ``excluded`` names: the launcher passes
    the safe gateway's port, the target's and the gateway's, so a boundary
    service cannot take a port the run already reserved.
    """

    def __init__(
        self,
        *,
        run_dir: Path,
        target_url: str | None,
        judge: tuple[str, str] | None,
        judge_transport: httpx.BaseTransport | None = None,
        sink: CallSink | None = None,
        model: tuple[str, str, int | None] | None = None,
        judge_model_upstream: tuple[str, str] | None = None,
        model_transport: httpx.BaseTransport | None = None,
        item: str | None = None,
        attempt: int = 1,
        judge_limit: int | None = None,
        excluded: Iterable[int] = (),
        target_gateway: Mapping[str, Any] | None = None,
        expected_gateway_model: str | None = None,
        expected_judge_model: str | None = None,
    ) -> None:
        if model is not None and judge is not None:
            raise ValueError("a judge upstream and a model relay exclude each other")
        self.run_dir = Path(run_dir)
        self.excluded = tuple(excluded)
        self.mcp = (
            McpRecordingProxy(target_url, sink=sink, excluded=self.excluded)
            if target_url is not None
            else None
        )
        self.judge = JudgeProxy(
            upstream=judge,
            transport=judge_transport,
            limit=judge_limit,
            excluded=self.excluded,
        )
        self.expected_request_count: Callable[[], int | None] = lambda: None
        self.served_request_count: Callable[[], ServedCount] | None = None
        self._judge_transport = judge_transport
        self.meter: ModelMeter | None = None
        self.gateway_relay: ModelRelay | None = None
        self.judge_relay: ModelRelay | None = None
        if model is not None:
            base_url, api_key, limit = model
            judge_base_url, judge_api_key = judge_model_upstream or (base_url, api_key)
            entry = target_gateway or {}
            self.meter = ModelMeter(
                rows_path(self.run_dir), limit=limit, item=item, attempt=attempt
            )
            self.gateway_relay = ModelRelay(
                base_url,
                api_key,
                leg=GATEWAY_LEG,
                meter=self.meter,
                transport=model_transport,
                excluded=self.excluded,
                reasoning_effort=entry.get("reasoning_effort"),
                token_param=entry.get("token_param"),
                expected_model=expected_gateway_model,
            )
            self.judge_relay = ModelRelay(
                judge_base_url,
                judge_api_key,
                leg=JUDGE_LEG,
                meter=self.meter,
                transport=model_transport,
                excluded=self.excluded,
                expected_model=expected_judge_model,
            )

    def discard_tool_calls(self) -> None:
        """Drop the MCP recording proxy's records so far (none without a proxy).

        The launcher calls it once the package's setup calls, which pass the
        proxy, are made and before the tool starts, so ``calls.jsonl`` holds
        the tool's calls only.
        """

        if self.mcp is not None:
            self.mcp.recorder.discard()

    def endpoints(self) -> BoundaryEndpoints:
        return BoundaryEndpoints(
            tool_url=self.mcp.url if self.mcp is not None else None,
            judge_url=self.judge.url,
            model_url=self.gateway_relay.url if self.gateway_relay else None,
            ports=self.ports(),
        )

    def ports(self) -> tuple[int, ...]:
        """Return the port of every listener that started, in start order.

        A listener that has not started has port 0 and is left out.
        """

        listeners = (self.mcp, self.gateway_relay, self.judge_relay, self.judge)
        return tuple(
            service.port
            for service in listeners
            if service is not None and service.port
        )

    def __enter__(self) -> BoundaryServices:
        started: list[LoopbackService] = []
        try:
            if self.mcp is not None:
                self._start(self.mcp, started)
            if self.meter is not None:
                write_private_text(self.meter.path, "")
                self._start_relays(started)
            self._start(self.judge, started)
        except BaseException:
            for service in reversed(started):
                service.stop()
            raise
        return self

    def _start(self, service: LoopbackService, started: list[LoopbackService]) -> None:
        service.start()
        started.append(service)

    def _start_relays(self, started: list[LoopbackService]) -> None:
        """Start both relay legs, then point the judge proxy at the judge leg."""

        assert self.gateway_relay is not None and self.judge_relay is not None
        self._start(self.gateway_relay, started)
        self._start(self.judge_relay, started)
        self.judge = JudgeProxy(
            upstream=(self.judge_relay.url, MODEL_PLACEHOLDER_KEY),
            transport=self._judge_transport,
            limit=self.judge.limit,
            excluded=self.excluded,
        )

    def __exit__(self, *_exc: Any) -> None:
        if self.mcp is not None:
            self.mcp.stop()
        self.judge.stop()
        if self.gateway_relay and self.judge_relay:
            self.gateway_relay.stop()
            self.judge_relay.stop()
        if self.mcp is not None:
            self.mcp.write_calls(self.run_dir)
        self.judge.write_exchanges(self.run_dir)
        served = self.served_request_count
        write_gateway_accounting(
            self.run_dir,
            expected_request_count=self.expected_request_count(),
            served=served() if served is not None else None,
        )
        if self.meter is not None:
            write_model_accounting(self.run_dir, limit=self.meter.limit)
