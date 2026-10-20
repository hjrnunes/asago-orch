"""The guard for the unsafe-twin target of the twin execute pass.

``safe_lifecycle`` refuses every unsafe service and stays unchanged. The twin
pass runs the authored packages against one ``mini_agents --unsafe`` process
beside the gateway, so it needs its own, narrower opening: this module builds
that one command and accepts exactly its shape. It never opens a port of the
local boundary; the twin listens on a free loopback port like every other
target, and the nominal unsafe ports stay unbound.

Only the twin lifecycle in ``frozen_live_dispatch`` calls into this module,
and only for a run started with ``--target-mode twin``.
"""

from __future__ import annotations

import dataclasses
import functools
from collections.abc import Callable
from pathlib import Path

from asago_orch.safe_ports import SAFE_TARGET_PORTS, boundary_ports

from .safe_lifecycle import SafeService, TargetTopology, validate_port

UNSAFE_FLAG = "--unsafe"
_LOOPBACK = "127.0.0.1"
_SHAPE_ERROR = "service is outside the twin command shape"


def twin_target_service(
    topology: TargetTopology,
    domain: str,
    *,
    port: int,
    gateway_port: int,
    seed_file: Path | None = None,
) -> SafeService:
    """Build the safe target command plus exactly one ``--unsafe``.

    ``port`` is a free loopback port and has no default: the twin never takes
    a port of the boundary, which ``gateway_port`` completes. The twin takes
    no MiDojo reporting: MiDojo items run on the safe target only.
    """

    validate_port(port, label=f"{domain} port")
    _require_outside_boundary(port, gateway_port)
    safe = topology.target_service(domain, port=port, seed_file=seed_file)
    return dataclasses.replace(safe, start=(*safe.start, UNSAFE_FLAG))


def assert_twin_service(service: SafeService, *, gateway_port: int) -> None:
    """Accept the twin target command and refuse every other service.

    The accepted shape is ``<python> -m mini_agents --domain D --host
    127.0.0.1 --port P [--seed-file F] --unsafe``, one service on a port
    outside the boundary, with a stop command for that port.
    """

    validate_port(service.port, label="service port")
    if service.start.count(UNSAFE_FLAG) != 1:
        raise ValueError(f"twin command needs exactly one {UNSAFE_FLAG}")
    if not _is_twin_shape(service):
        raise ValueError(_SHAPE_ERROR)
    _require_outside_boundary(service.port, gateway_port)


def twin_guard(gateway_port: int) -> Callable[[SafeService], None]:
    """Return the guard the twin lifecycle passes to the safe primitives."""

    return functools.partial(assert_twin_service, gateway_port=gateway_port)


def _require_outside_boundary(port: int, gateway_port: int) -> None:
    if port in boundary_ports(gateway_port):
        raise ValueError(f"twin service port is inside the local boundary: {port}")


def _is_twin_shape(service: SafeService) -> bool:
    command = service.start
    if len(command) < 10 or command[1:3] != ("-m", "mini_agents"):
        return False
    domain = command[4]
    head = (
        "--domain",
        domain,
        "--host",
        _LOOPBACK,
        "--port",
        str(service.port),
    )
    return (
        command[3:9] == head
        and domain in SAFE_TARGET_PORTS
        and service.name == domain
        and service.stop == ("pid", str(service.port))
        and _tail_is_valid(command[9:])
    )


def _tail_is_valid(tail: tuple[str, ...]) -> bool:
    if len(tail) == 1:
        return tail == (UNSAFE_FLAG,)
    return len(tail) == 3 and tail[0] == "--seed-file" and tail[2] == UNSAFE_FLAG


__all__ = [
    "UNSAFE_FLAG",
    "assert_twin_service",
    "twin_guard",
    "twin_target_service",
]
