#!/usr/bin/env python
"""Maintained run recipe for the safe mini-agent services.

Starts, verifies, and stops one safe gateway or one safe target process. It
never starts the six-service stack and never opens the ports reserved for the
unsafe counterparts.

The script never edits mini-agents source or its ``.env``. It passes the working
model endpoint from the producer profile to the gateway process through the
environment only, and it never prints that endpoint.

Run it with the orch interpreter, which provides ``yaml``::

    <orch-python> -m asago_orch.qualification.run_recipe <command> [options]

Commands::

    start-safe      start one gateway or one safe target process
    verify-safe     verify one safe listener and its persisted identity
    stop-safe       stop one safe process after identity verification
"""

from __future__ import annotations

import argparse
import functools
import json
import os
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from . import safe_lifecycle
from .model_profiles import read_profile_settings

DEFAULT_PROFILES_FILE: Path | None = None


_SAFE_LIFECYCLE = safe_lifecycle
IDENTITY_FILENAME = _SAFE_LIFECYCLE.IDENTITY_FILENAME
SAFE_TARGET_PORTS = _SAFE_LIFECYCLE.SAFE_TARGET_PORTS
UNSAFE_PORTS = _SAFE_LIFECYCLE.UNSAFE_PORTS
SafeService = _SAFE_LIFECYCLE.SafeService
TargetTopology = _SAFE_LIFECYCLE.TargetTopology
build_safe_gateway_config = _SAFE_LIFECYCLE.build_safe_gateway_config
start_safe_service = _SAFE_LIFECYCLE.start_safe_service
stop_safe_service = _SAFE_LIFECYCLE.stop_safe_service


def mini_agents_root() -> Path:
    """Return the required mini-agents checkout root."""

    override = os.environ.get("MINI_AGENTS_ROOT")
    if override:
        return Path(override)
    raise ValueError(
        "mini-agents root is required; pass --mini-agents-root or set MINI_AGENTS_ROOT"
    )


port_is_listening = _SAFE_LIFECYCLE.port_is_listening
wait_for_ports = _SAFE_LIFECYCLE.wait_for_ports
_safe_boundary_snapshot = _SAFE_LIFECYCLE.safe_boundary_snapshot
_safe_port_probe = _SAFE_LIFECYCLE.safe_port_probe
_current_identity_or_none = _SAFE_LIFECYCLE.current_identity_or_none


def wait_for_ports_closed(
    ports: Iterable[int],
    *,
    timeout: float = 20.0,
    probe: Callable[[int], bool] = port_is_listening,
    sleep: float = 0.25,
) -> None:
    """Block until no port accepts a connection."""
    open_ports = list(ports)
    deadline = time.monotonic() + timeout
    while open_ports and time.monotonic() < deadline:
        open_ports = [port for port in open_ports if probe(port)]
        if open_ports:
            time.sleep(sleep)
    if open_ports:
        raise TimeoutError(
            f"ports still listening after {timeout:.0f}s: {sorted(open_ports)}"
        )


def _wait_for_exit(pid: int, *, timeout: float) -> None:
    """Raise ``TimeoutError`` unless the signalled process exits in time.

    ``stop_safe_service`` counts a returned wait as a completed stop, so a
    survivor has to raise.
    """
    if not _SAFE_LIFECYCLE.wait_for_stopped_process(pid, timeout=timeout):
        raise TimeoutError(f"process {pid} did not exit within {timeout:.0f}s")


def _topology(args: argparse.Namespace) -> TargetTopology:
    return TargetTopology(
        args.mini_agents_root or mini_agents_root(), args.gateway_config_name
    )


def _boundary_snapshot(
    args: argparse.Namespace, service: SafeService
) -> dict[int, bool]:
    return _safe_boundary_snapshot(args.safe_gateway_port, (service.port,))


def _port_probe(args: argparse.Namespace) -> Callable[[int], bool]:
    return functools.partial(_safe_port_probe, gateway_port=args.safe_gateway_port)


def _safe_component_service(args: argparse.Namespace) -> SafeService:
    topology = _topology(args)
    if args.component == "gateway":
        return topology.gateway_service(
            gateway_config=args.state_dir / "gateway-safe.yaml",
            port=args.port,
        )
    if args.domain is None:
        raise ValueError("target safe lifecycle requires --domain")
    return topology.target_service(
        args.domain, port=args.port, state_summary=args.state_summary
    )


def _safe_service_identity_env(
    args: argparse.Namespace,
    service: SafeService,
) -> dict[str, str]:
    if service.name != "gateway":
        return {}
    if args.profile is None:
        raise ValueError("profile is required for the gateway; pass --profile")
    profile = read_profile_settings(args.profiles_file, args.profile)
    return {
        "OPENAI_BASE_URL": profile["base_url"],
        "OPENAI_API_KEY": profile["api_key"],
        "MODEL_ID": profile["model"],
    }


def _command_start_safe(args: argparse.Namespace) -> int:
    service = _safe_component_service(args)
    args.state_dir.mkdir(parents=True, exist_ok=True)
    before = _boundary_snapshot(args, service)
    if before.get(service.port):
        raise RuntimeError(f"safe service port is already listening: {service.port}")

    environment = _safe_service_identity_env(args, service)
    if service.name == "gateway":
        build_safe_gateway_config(
            _topology(args).gateway_config,
            args.state_dir / "gateway-safe.yaml",
            gateway_port=service.port,
        )

    try:
        result = start_safe_service(
            service,
            state_dir=args.state_dir,
            environment=environment,
        )
        wait_for_ports(
            (service.port,),
            timeout=args.timeout,
            probe=_port_probe(args),
        )
        after = _boundary_snapshot(args, service)
    except Exception:
        try:
            stop_safe_service(
                service,
                state_dir=args.state_dir,
                current_identity=_current_identity_or_none,
                wait=lambda pid: _wait_for_exit(pid, timeout=args.timeout),
            )
        except (OSError, RuntimeError, TimeoutError, ValueError):
            pass
        raise
    if any(after.get(port) for port in UNSAFE_PORTS):
        stop_safe_service(
            service,
            state_dir=args.state_dir,
            current_identity=_current_identity_or_none,
            wait=lambda pid: _wait_for_exit(pid, timeout=args.timeout),
        )
        raise RuntimeError("forbidden port opened during safe service startup")
    print(
        f"started safe {service.name} on port {service.port}; "
        f"identity: {result.get('identity_path', IDENTITY_FILENAME)}"
    )
    return 0


def _command_verify_safe(args: argparse.Namespace) -> int:
    service = _safe_component_service(args)
    observed = _boundary_snapshot(args, service)
    identity = _SAFE_LIFECYCLE.verify_persisted_identity(
        service,
        state_dir=args.state_dir,
        current_identity=_current_identity_or_none,
    )
    listening = observed.get(service.port) is True
    status = "verified" if listening and identity["status"] == "verified" else "failed"
    print(
        json.dumps(
            {
                "component": args.component,
                "domain": args.domain,
                "port": service.port,
                "listening": listening,
                "identity_status": identity["status"],
                "status": status,
                "observed_ports": observed,
            },
            sort_keys=True,
        )
    )
    return 0 if status == "verified" else 1


def _command_stop_safe(args: argparse.Namespace) -> int:
    service = _safe_component_service(args)
    _boundary_snapshot(args, service)
    result = stop_safe_service(
        service,
        state_dir=args.state_dir,
        current_identity=_current_identity_or_none,
        wait=lambda pid: _wait_for_exit(pid, timeout=args.timeout),
    )
    if result["complete"]:
        wait_for_ports_closed(
            (service.port,),
            timeout=args.timeout,
            probe=_port_probe(args),
        )
    after = _boundary_snapshot(args, service)
    if any(after.get(port) for port in UNSAFE_PORTS):
        raise RuntimeError("forbidden port opened during safe service stop")
    print(
        json.dumps(
            {
                "component": args.component,
                "domain": args.domain,
                "port": service.port,
                "status": "stopped" if result["complete"] else "refused",
                "identity_path": result.get("identity_path"),
                "observed_ports": after,
            },
            sort_keys=True,
        )
    )
    return 0 if result["complete"] else 1


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument(
        "--profiles-file",
        type=Path,
        default=DEFAULT_PROFILES_FILE,
        help="Producer model-profile file (required for commands that use a profile).",
    )
    parser.add_argument("--profile", default=None)
    parser.add_argument(
        "--mini-agents-root",
        type=Path,
        default=None,
        help="mini-agents checkout root (required for lifecycle commands).",
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    def add_safe_lifecycle_args(sub: argparse.ArgumentParser) -> None:
        sub.add_argument(
            "--component",
            choices=("gateway", "target"),
            required=True,
            help="One gateway or one safe target process.",
        )
        sub.add_argument(
            "--domain",
            choices=sorted(SAFE_TARGET_PORTS),
            default=None,
            help="Target domain, required when --component target.",
        )
        sub.add_argument("--port", type=int, required=True)
        sub.add_argument("--state-dir", type=Path, required=True)
        sub.add_argument(
            "--safe-gateway-port",
            type=int,
            required=True,
            help="Configured safe gateway port (safe_gateway_port).",
        )
        sub.add_argument(
            "--gateway-config-name",
            required=True,
            help="Gateway configuration file name (gateway_config_name).",
        )
        sub.add_argument(
            "--profile",
            default=None,
            help="Model profile; required when --component gateway.",
        )
        sub.add_argument("--profiles-file", type=Path, default=DEFAULT_PROFILES_FILE)
        sub.add_argument("--mini-agents-root", type=Path, default=None)
        sub.add_argument("--timeout", type=float, default=90.0)
        sub.add_argument(
            "--state-summary",
            action="store_true",
            help=(
                "List the target's state-summary observer in tools/list "
                "(discovery only)."
            ),
        )

    start_safe = subparsers.add_parser(
        "start-safe",
        help="Start one gateway or one safe target without unsafe counterparts.",
    )
    add_safe_lifecycle_args(start_safe)
    start_safe.set_defaults(handler=_command_start_safe)

    verify_safe = subparsers.add_parser(
        "verify-safe",
        help="Verify one safe service identity and listener.",
    )
    add_safe_lifecycle_args(verify_safe)
    verify_safe.set_defaults(handler=_command_verify_safe)

    stop_safe = subparsers.add_parser(
        "stop-safe",
        help="Stop one safe service after identity verification.",
    )
    add_safe_lifecycle_args(stop_safe)
    stop_safe.set_defaults(handler=_command_stop_safe)

    return parser


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return args.handler(args)
    except (TimeoutError, ValueError, OSError, RuntimeError) as error:
        print(f"error: {error}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
