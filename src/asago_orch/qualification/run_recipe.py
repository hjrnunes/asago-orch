#!/usr/bin/env python
"""Start, verify, and stop one live target as its config's endpoint block says.

Discover runs these commands with the orch interpreter, which provides
``yaml``::

    <orch-python> -m asago_orch.qualification.run_recipe <command> [options]

Commands::

    start     start the target and wait until it serves
    verify    verify the target's listener and its persisted identity
    stop      stop the target after identity verification

Every command reads the target's ``target.yaml`` (``--target-config``). The
command that starts the target is the endpoint block's ``start``, with the
arguments ``start_stage`` names for ``--stage``; ``{port}`` is ``--port`` and
``{python}`` is ``--target-python``, and it runs from ``--target-root``. The
target serves once its ``health`` command passes, or once its port accepts a
connection when it names none. The three commands build the same service, so
the persisted identity matches.
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable, Iterable, Sequence
from pathlib import Path

from . import safe_lifecycle
from .target_launch import TargetLaunch

_SAFE_LIFECYCLE = safe_lifecycle
IDENTITY_FILENAME = _SAFE_LIFECYCLE.IDENTITY_FILENAME
SafeService = _SAFE_LIFECYCLE.SafeService
start_safe_service = _SAFE_LIFECYCLE.start_safe_service
stop_safe_service = _SAFE_LIFECYCLE.stop_safe_service
port_is_listening = _SAFE_LIFECYCLE.port_is_listening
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


def _launch(args: argparse.Namespace) -> TargetLaunch:
    return TargetLaunch.from_config(
        args.target_config, root=args.target_root, python=args.target_python
    )


def _target_service(args: argparse.Namespace) -> SafeService:
    """Return the target's service in ``--stage`` on ``--port``."""

    return _launch(args).service(port=args.port, stage=args.stage)


def _observed(service: SafeService) -> dict[int, bool]:
    return {service.port: port_is_listening(service.port)}


def _stop(args: argparse.Namespace, service: SafeService) -> dict[str, object]:
    return stop_safe_service(
        service,
        state_dir=args.state_dir,
        current_identity=_current_identity_or_none,
        wait=lambda pid: _wait_for_exit(pid, timeout=args.timeout),
    )


def _command_start(args: argparse.Namespace) -> int:
    launch = _launch(args)
    service = launch.service(port=args.port, stage=args.stage)
    args.state_dir.mkdir(parents=True, exist_ok=True)
    if port_is_listening(service.port):
        raise RuntimeError(f"target port is already listening: {service.port}")
    try:
        result = start_safe_service(service, state_dir=args.state_dir)
        launch.wait_until_serving(service.port, timeout=args.timeout)
    except Exception:
        try:
            _stop(args, service)
        except (OSError, RuntimeError, TimeoutError, ValueError):
            pass
        raise
    print(
        f"started {service.name} on port {service.port}; "
        f"identity: {result.get('identity_path', IDENTITY_FILENAME)}"
    )
    return 0


def _command_verify(args: argparse.Namespace) -> int:
    service = _target_service(args)
    observed = _observed(service)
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
                "target": service.name,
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


def _command_stop(args: argparse.Namespace) -> int:
    service = _target_service(args)
    result = _stop(args, service)
    if result["complete"]:
        wait_for_ports_closed((service.port,), timeout=args.timeout)
    print(
        json.dumps(
            {
                "target": service.name,
                "port": service.port,
                "status": "stopped" if result["complete"] else "refused",
                "identity_path": result.get("identity_path"),
                "observed_ports": _observed(service),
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
    subparsers = parser.add_subparsers(dest="command", required=True)

    def add_target_args(sub: argparse.ArgumentParser) -> None:
        sub.add_argument(
            "--target-config",
            type=Path,
            required=True,
            help="The target's target.yaml; its endpoint block says how it runs.",
        )
        sub.add_argument(
            "--stage",
            required=True,
            help="The stage the target runs for (keys endpoint.start_stage).",
        )
        sub.add_argument("--port", type=int, required=True, help="Fills {port}.")
        sub.add_argument("--state-dir", type=Path, required=True)
        sub.add_argument(
            "--target-root",
            type=Path,
            required=True,
            help="The target checkout the target's commands run from.",
        )
        sub.add_argument(
            "--target-python",
            type=Path,
            required=True,
            help="The target repository's interpreter; fills {python}.",
        )
        sub.add_argument("--timeout", type=float, default=90.0)

    for name, handler, summary in (
        ("start", _command_start, "Start the target and wait until it serves."),
        ("verify", _command_verify, "Verify the target's identity and listener."),
        ("stop", _command_stop, "Stop the target after identity verification."),
    ):
        sub = subparsers.add_parser(name, help=summary)
        add_target_args(sub)
        sub.set_defaults(handler=handler)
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
