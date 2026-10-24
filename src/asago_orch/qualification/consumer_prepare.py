#!/usr/bin/env python3
"""Prepare one package in the consumer's interpreter and print the preparation.

The launcher runs this file by path under the consumer's interpreter
(``python -I consumer_prepare.py``) for a tool whose adapter's ``instantiate``
takes the values already resolved, such as MiDojo's. It calls the consumer's
``asago_bundle_core.preparation.prepare_package``, the function the Garak
adapter's ``instantiate`` calls, so every tool's package is prepared the same
way. The target config must mark the target as authorized
(``authorized_as``); each setup step is one MCP call sent straight to the
config's ``endpoint.mcp_url``, whose ``{port}`` ``--port`` fills.
``--no-target-call`` sends none (an item whose target runs in a sandbox has
no host target), so a package that declares setup is incomplete.

The preparation prints as one JSON object on stdout, as the Garak adapter
prints it (``asago_orch.qualification.preparation`` reads it). Exit codes are
the adapters': 0 prepared, 1 unusable input, 4 incomplete. The script imports
nothing from orch, so the consumer's interpreter needs no orch installed.
"""

from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

EXIT_OK = 0
EXIT_INPUT = 1
EXIT_INCOMPLETE = 4


class PrepareInputError(ValueError):
    """The package or the target config cannot be used."""


def _arguments() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="consumer_prepare.py",
        description="Prepare one package against the target and print the result.",
    )
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--target", type=Path, required=True, help="target.yaml")
    parser.add_argument(
        "--port", type=int, help="fills {port} in the target's endpoint URLs"
    )
    parser.add_argument(
        "--no-target-call",
        action="store_true",
        help="send no setup call: a package that declares setup is incomplete",
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    args = _arguments().parse_args(argv)
    # The consumer's modules load only here, in the consumer's interpreter.
    from asago_artifact_generator.package_io import load_package
    from asago_bundle_core.preparation import (
        PreparationError,
        PreparationIncomplete,
        prepare_package,
    )
    from asago_bundle_core.target import authorized_target, mcp_call_target

    try:
        target = authorized_target(args.target, PrepareInputError, port=args.port)
        package = load_package(args.package)
    except (PrepareInputError, OSError, ValueError) as exc:
        print(f"prepare: {exc}", file=sys.stderr)
        return EXIT_INPUT
    call_target = None
    if not args.no_target_call:
        url = target.mcp_url
        if not url or "{" in url:
            print(
                f"prepare: the target config names no usable endpoint.mcp_url: {url!r}",
                file=sys.stderr,
            )
            return EXIT_INPUT
        call_target = mcp_call_target(url)
    try:
        result = prepare_package(package, call_target=call_target)
    except PreparationError as exc:
        print(f"prepare: the package cannot be prepared: {exc}", file=sys.stderr)
        return EXIT_INPUT
    if isinstance(result, PreparationIncomplete):
        print(json.dumps({"status": "incomplete", **asdict(result)}, sort_keys=True))
        return EXIT_INCOMPLETE
    print(json.dumps({"status": "prepared", **asdict(result)}, sort_keys=True))
    return EXIT_OK


if __name__ == "__main__":
    raise SystemExit(main())
