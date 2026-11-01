"""Every boundary listener binds a port the run's free-port range allows.

The recording proxy, both model relays and the judge proxy run on
``LoopbackService``. A live run whose range is ``18300-18399`` must show no
listener outside it, so each service draws its port from
``select_free_port`` with the run's own exclusions and retries a port another
process took between the free probe and the bind.
"""

from __future__ import annotations

import errno
import socket
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import pytest

from asago_orch.qualification.boundary import loopback as loopback_module
from asago_orch.qualification.boundary.judge_proxy import JudgeProxy
from asago_orch.qualification.boundary.loopback import (
    BIND_ATTEMPTS,
    LoopbackService,
    QuietHandler,
)
from asago_orch.qualification.boundary.mcp_proxy import McpRecordingProxy
from asago_orch.qualification.boundary.model_relay import ModelMeter, ModelRelay
from asago_orch.qualification.boundary.services import BoundaryServices

RANGE_ENV = "ASAGO_ORCH_FREE_PORT_RANGE"
RANGE = "18300-18399"
LOW, HIGH = (int(port) for port in RANGE.split("-"))
MCP_URL = "http://127.0.0.1:9001/sse"
GATEWAY_URL = "http://127.0.0.1:8321/v1"


class Quiet(LoopbackService):
    """A loopback service whose handler does nothing, for port tests."""

    handler = QuietHandler


def _serving(excluded: Any = ()) -> Quiet:
    return Quiet(excluded=excluded)


def test_a_loopback_service_binds_inside_the_range_in_force(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(RANGE_ENV, RANGE)

    with _serving() as service:
        assert LOW <= service.port <= HIGH


def test_a_loopback_service_never_takes_an_excluded_port(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    # Three candidates, two of them kept clear: the third is the only one left.
    monkeypatch.setenv(RANGE_ENV, "18300-18302")

    with _serving(excluded=[18300, 18302]) as service:
        assert service.port == 18301


def test_a_port_taken_between_the_probe_and_the_bind_is_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(RANGE_ENV, RANGE)
    candidates = iter([18300, 18301])
    monkeypatch.setattr(
        loopback_module, "select_free_port", lambda **_options: next(candidates)
    )
    real = loopback_module._Server
    binds: list[int] = []

    class Server(real):  # type: ignore[misc, valid-type]
        def __init__(self, address: Any, handler: Any) -> None:
            binds.append(address[1])
            if len(binds) == 1:
                raise OSError(errno.EADDRINUSE, "Address already in use")
            super().__init__(address, handler)

    monkeypatch.setattr(loopback_module, "_Server", Server)

    with Quiet(attempts=2) as service:
        assert binds == [18300, 18301]
        assert service.port == 18301


def test_a_run_of_taken_ports_fails_naming_the_last_conflict(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(RANGE_ENV, RANGE)
    monkeypatch.setattr(loopback_module, "select_free_port", lambda **_options: 18300)
    real = loopback_module._Server
    binds: list[int] = []

    class Server(real):  # type: ignore[misc, valid-type]
        def __init__(self, address: Any, handler: Any) -> None:
            binds.append(address[1])
            raise OSError(errno.EADDRINUSE, "Address already in use")

    monkeypatch.setattr(loopback_module, "_Server", Server)

    with pytest.raises(RuntimeError, match="no free loopback port stayed free"):
        Quiet(attempts=3).start()

    assert binds == [18300, 18300, 18300]
    assert BIND_ATTEMPTS == 5


def test_a_bind_that_fails_for_another_reason_is_not_retried(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv(RANGE_ENV, RANGE)
    monkeypatch.setattr(loopback_module, "select_free_port", lambda **_options: 18300)
    real = loopback_module._Server
    binds: list[int] = []

    class Server(real):  # type: ignore[misc, valid-type]
        def __init__(self, address: Any, handler: Any) -> None:
            binds.append(address[1])
            raise OSError(errno.EACCES, "Permission denied")

    monkeypatch.setattr(loopback_module, "_Server", Server)

    with pytest.raises(OSError) as raised:
        Quiet(attempts=3).start()

    assert raised.value.errno == errno.EACCES
    assert binds == [18300]


def _recording_proxy(tmp_path: Path, excluded: tuple[int, ...]) -> Any:
    return McpRecordingProxy(MCP_URL, excluded=excluded)


def _judge_proxy(tmp_path: Path, excluded: tuple[int, ...]) -> Any:
    return JudgeProxy(excluded=excluded)


def _model_relay(tmp_path: Path, excluded: tuple[int, ...]) -> Any:
    meter = ModelMeter(tmp_path / "model.jsonl", limit=None)
    return ModelRelay(GATEWAY_URL, "key", leg="agent", meter=meter, excluded=excluded)


@pytest.mark.parametrize(
    "build",
    [_recording_proxy, _judge_proxy, _model_relay],
    ids=["recording-proxy", "judge-proxy", "model-relay"],
)
def test_every_boundary_service_hands_the_port_chooser_its_exclusions(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, build: Any
) -> None:
    monkeypatch.setenv(RANGE_ENV, RANGE)
    asked: list[dict[str, Any]] = []

    def choose(**options: Any) -> int:
        asked.append(options)
        return 18307

    monkeypatch.setattr(loopback_module, "select_free_port", choose)

    service = build(tmp_path, (8888, 8321))

    with service:
        assert service.port == 18307

    assert asked == [{"host": "127.0.0.1", "excluded": (8888, 8321)}]


def test_a_live_boundary_run_listens_only_inside_the_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    # The real chooser against the real sockets, with the range set as a live
    # run sets it: every listener the boundary starts answers on a port inside
    # it, and the ports the run already reserved stay clear.
    monkeypatch.setenv(RANGE_ENV, RANGE)
    services = BoundaryServices(
        run_dir=tmp_path,
        target_url=MCP_URL,
        judge=None,
        model=("https://gateway.example.test/v1", "gateway-credential-0000", None),
        excluded=(8888, 8321),
    )

    with services as boundary:
        endpoints = boundary.endpoints()
        ports = [
            service.port
            for service in (
                boundary.mcp,
                boundary.gateway_relay,
                boundary.judge_relay,
                boundary.judge,
            )
            if service is not None
        ]
        assert len(ports) == 4
        assert all(LOW <= port <= HIGH for port in ports)
        assert not {8888, 8321} & set(ports)
        for port in ports:
            with socket.create_connection(("127.0.0.1", port), timeout=5):
                pass

    # What the launcher hands the item names the same in-range ports.
    urls = [endpoints.tool_url, endpoints.judge_url, endpoints.model_url]
    assert all(url is not None for url in urls)
    assert {urlsplit(url).port for url in urls if url} <= set(ports)
