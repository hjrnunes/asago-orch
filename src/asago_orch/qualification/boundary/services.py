"""The boundary services of one package run, started and stopped together."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

from .gateway_accounting import write_gateway_accounting
from .judge_proxy import PLACEHOLDER_KEY, JudgeProxy
from .mcp_proxy import CallSink, McpRecordingProxy


@dataclass(frozen=True)
class BoundaryEndpoints:
    """What the tool may see: loopback URLs and a placeholder judge key."""

    tool_url: str
    judge_url: str
    judge_key: str = PLACEHOLDER_KEY


class BoundaryServices:
    """Run the MCP recording proxy and the judge proxy around one package.

    On exit, after the run has stopped the gateway, write
    ``mcp_capture/calls.jsonl``, ``boundary/judge-exchanges.jsonl``, and
    ``boundary/gateway-accounting.json`` under ``run_dir``. Set
    ``expected_request_count`` to report the Responses requests a completed
    run made (one per turn), which the accounting record checks. A ``sink``
    makes the MCP proxy feed each settled tool call to it.
    """

    def __init__(
        self,
        *,
        run_dir: Path,
        target_url: str,
        judge: tuple[str, str] | None,
        judge_transport: httpx.BaseTransport | None = None,
        sink: CallSink | None = None,
    ) -> None:
        self.run_dir = Path(run_dir)
        self.mcp = McpRecordingProxy(target_url, sink=sink)
        self.judge = JudgeProxy(upstream=judge, transport=judge_transport)
        self.expected_request_count: Callable[[], int | None] = lambda: None

    def endpoints(self) -> BoundaryEndpoints:
        return BoundaryEndpoints(tool_url=self.mcp.url, judge_url=self.judge.url)

    def __enter__(self) -> BoundaryServices:
        self.mcp.start()
        try:
            self.judge.start()
        except BaseException:
            self.mcp.stop()
            raise
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.mcp.stop()
        self.judge.stop()
        self.mcp.write_calls(self.run_dir)
        self.judge.write_exchanges(self.run_dir)
        write_gateway_accounting(
            self.run_dir, expected_request_count=self.expected_request_count()
        )
