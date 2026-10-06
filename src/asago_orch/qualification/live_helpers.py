#!/usr/bin/env python3
"""Entry script that the fresh-package launcher runs in a child process.

The launcher runs this file twice as a standalone script: once under the
target's Python (``--mcp-helper``) for MCP setup calls, and once under the
pinned Garak Python (``--garak-helper``) for the single generation. Neither
interpreter has ``asago_orch`` installed, so the helper imports its sibling
module by file name: ``mcp_child`` or ``garak_child``. Both siblings keep
top-level imports in the standard library; ``mcp``, ``garak``, and ``openai``
load only inside the helper that needs them.
"""

from __future__ import annotations

import asyncio
import contextlib
import importlib
import json
import os
import sys
from typing import Any


def _read_json_stdin() -> dict[str, Any]:
    value = json.load(sys.stdin)
    if not isinstance(value, dict):
        raise ValueError("helper input must be an object")
    return value


def _helper_main(handler: Any) -> int:
    try:
        request = _read_json_stdin()
        # Keep stdout for the single JSON protocol response.
        with contextlib.redirect_stdout(sys.stderr):
            response = handler(request)
        sys.stdout.write(json.dumps(response, ensure_ascii=False) + "\n")
        return 0
    except Exception as exc:
        sys.stdout.write(json.dumps({"error": type(exc).__name__}) + "\n")
        return 2


def _sibling(name: str) -> Any:
    """Import one sibling helper module, in the package or run by path."""

    if __package__:
        return importlib.import_module(f"{__package__}.{name}")
    # ``python -P`` and PYTHONSAFEPATH leave this directory off sys.path.
    here = os.path.dirname(os.path.abspath(__file__))
    if here not in sys.path:
        sys.path.insert(0, here)
    return importlib.import_module(name)


def main(argv: list[str] | None = None) -> int:
    arguments = sys.argv[1:] if argv is None else argv
    if arguments == ["--mcp-helper"]:
        mcp_exchange = _sibling("mcp_child").mcp_exchange
        return _helper_main(lambda request: asyncio.run(mcp_exchange(request)))
    if arguments == ["--garak-helper"]:
        return _helper_main(_sibling("garak_child").garak_helper)
    sys.stderr.write("usage: live_helpers.py --mcp-helper | --garak-helper\n")
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
