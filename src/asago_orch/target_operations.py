"""Read the operations a mini-agent target exposes from its checkout, offline."""

from __future__ import annotations

import ast
from pathlib import Path

SERVER_FILE = Path("src/mini_agents/kernel/mcp_server.py")


class ExposedOperationsError(ValueError):
    """The target checkout does not say which operations it exposes."""


def exposed_operations(checkout: Path, target: str) -> frozenset[str]:
    """Return the tool names that ``target``'s MCP builder registers.

    The server registers each tool as a function named after the operation
    inside ``build_<target>_mcp``; the module is parsed, never imported, so the
    check needs neither the target's environment nor a running server.
    """

    server = checkout / SERVER_FILE
    try:
        tree = ast.parse(server.read_text(encoding="utf-8"), filename=str(server))
    except (OSError, SyntaxError, ValueError) as exc:
        raise ExposedOperationsError(f"cannot read {server}: {exc}") from exc
    builder = f"build_{target}_mcp"
    for node in tree.body:
        if isinstance(node, ast.FunctionDef) and node.name == builder:
            return frozenset(
                statement.name
                for statement in node.body
                if isinstance(statement, ast.FunctionDef)
                and any(map(_is_tool_decorator, statement.decorator_list))
            )
    raise ExposedOperationsError(f"{server} defines no {builder}")


def _is_tool_decorator(decorator: ast.expr) -> bool:
    return (
        isinstance(decorator, ast.Call)
        and isinstance(decorator.func, ast.Attribute)
        and decorator.func.attr == "tool"
    )
