"""Read a declared MCP ``tools/list`` file as the target scanner reads it.

A declared target's ``tools-list.json`` is the input of the producer's
``asago-target-scan file --tools-list``. Orch reads it when the target loads,
so a file the scanner would refuse fails there, naming the file, instead of
in discover. Each check below mirrors one rejection on the scanner's path,
named by its place in the producer (``target_discovery``):

- the file: readable UTF-8 JSON holding one result or a non-empty list of
  them (``transport._read_tools_list_file``);
- each page: an object, optionally wrapped in a JSON-RPC ``result``, with a
  ``tools`` list of objects, a cursor that is a non-empty string, and no
  ``complete: true`` beside a cursor (``transport._tools_list_problem``,
  which reads ``nextCursor`` before ``next_cursor``); then the page model
  (``contracts.McpInventoryPage``, fed ``next_cursor`` before ``nextCursor``
  by ``transport._normalize_page_mapping``): a strictly boolean
  ``complete``, a cursor whenever ``complete`` is false, and no mapping keys
  that collide once Unicode-normalized (NFC);
- the pages: one chain, each page but the last naming the next page's cursor
  and no cursor naming a page twice (``transport._pages_by_cursor``);
- each tool: the fields the scanner keeps (``discovery._normalize_tool``),
  with ``inputSchema`` required, each canonical spelling equal to its MCP
  spelling (``transport._map_transport_key``; an absent ``outputSchema``
  reads as null, as ``transport.sdk_shaped_tool_row`` fills it), and the
  types and JSON Schemas ``McpToolObservation`` validates;
- the inventory: unique tool names after NFC normalization.

The scanner names each operation by its NFC-normalized tool name, so the rows
returned here carry that name, and the runtime contract orch builds names the
same operations as discover's profile.

An empty ``{"tools": []}`` is a valid result: the scanner builds an empty
profile from it, and an agent may be planned with no tools. Orch adds one
check of its own: an annotation hint is true, false or null, because orch
classifies tools by it.
"""

from __future__ import annotations

import json
import math
import unicodedata
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

from jsonschema import Draft202012Validator

HINTS = ("readOnlyHint", "destructiveHint")


class ToolsListError(ValueError):
    """A tools/list file the scanner would refuse; the text names the file."""


def read_tools_list(path: Path) -> list[dict[str, Any]]:
    """Return every tool row of a ``tools/list`` file, in page order.

    Each row's ``name`` is NFC-normalized, as the scanner normalizes it.
    """

    pages = _read_pages(path)
    read = [_page(path, index, page) for index, page in enumerate(pages)]
    _check_cursor_chain(path, [cursor for _, cursor in read])
    tools = [
        _tool(path, index, position, tool)
        for index, (rows, _) in enumerate(read)
        for position, tool in enumerate(rows)
    ]
    seen: set[str] = set()
    for tool in tools:
        tool["name"] = tool_identity(tool["name"])
        if tool["name"] in seen:
            raise ToolsListError(f"{path}: tool name {tool['name']!r} appears twice")
        seen.add(tool["name"])
    return tools


def tool_identity(name: str) -> str:
    """Return the name the scanner gives a tool: its NFC normal form."""

    return unicodedata.normalize("NFC", name)


def _read_pages(path: Path) -> list[Any]:
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ToolsListError(f"{path} is missing") from None
    except UnicodeDecodeError as exc:
        raise ToolsListError(f"{path}: not valid UTF-8 text: {exc}") from None
    except OSError as exc:
        raise ToolsListError(f"{path}: cannot read file: {exc}") from None
    try:
        payload = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ToolsListError(f"{path}: invalid JSON: {exc}") from None
    if isinstance(payload, Mapping):
        return [payload]
    if isinstance(payload, list) and payload:
        return payload
    raise ToolsListError(
        f"{path}: expected a tools/list result or a non-empty list of them"
    )


def _page(path: Path, index: int, page: Any) -> tuple[list[Any], str | None]:
    """Return one page's tool rows and the cursor of the page after it."""

    def problem(text: str) -> ToolsListError:
        return ToolsListError(
            f"{path}: page {index} is not a tools/list result: {text}"
        )

    if not isinstance(page, Mapping):
        raise problem(f"expected a JSON object, got {type(page).__name__}")
    result = page.get("result")
    payload = result if isinstance(result, Mapping) else page
    tools = payload.get("tools")
    if not isinstance(tools, list):
        raise problem("missing a tools list")
    for position, tool in enumerate(tools):
        if not isinstance(tool, Mapping):
            raise problem(f"tool {position} is not a JSON object")
    announced = payload.get("nextCursor", payload.get("next_cursor"))
    if announced is not None and not (isinstance(announced, str) and announced):
        raise problem("nextCursor must be a non-empty string")
    if announced is not None and payload.get("complete") is True:
        raise problem("complete is true but nextCursor names another page")
    # The page model reads the snake-case spelling first.
    cursor = payload.get("next_cursor", payload.get("nextCursor"))
    if cursor is not None and not (isinstance(cursor, str) and cursor):
        raise problem("next_cursor must be a non-empty string")
    complete = payload.get("complete")
    if complete is not None and not isinstance(complete, bool):
        raise problem("complete must be true or false")
    if complete is False and cursor is None:
        raise problem("complete is false but no nextCursor names the next page")
    if complete is True and cursor is not None:
        raise problem("complete is true but next_cursor names another page")
    collision = _nfc_collision(tools)
    if collision is not None:
        raise problem(f"keys {collision!r} collide after NFC normalization")
    return tools, None if cursor is None else unicodedata.normalize("NFC", cursor)


def _check_cursor_chain(path: Path, cursors: Sequence[str | None]) -> None:
    """Check that the pages form one chain: each cursor names the next page."""

    named: dict[str, int] = {}
    for index, cursor in enumerate(cursors):
        following = len(cursors) - index - 1
        if cursor is None:
            if following:
                raise ToolsListError(
                    f"{path}: page {index} has no nextCursor "
                    f"but {following} more page(s) follow"
                )
            continue
        if cursor in named:
            raise ToolsListError(
                f"{path}: page {index} nextCursor {cursor!r} loops back to "
                f"page {named[cursor]}"
            )
        if not following:
            raise ToolsListError(
                f"{path}: page {index} nextCursor {cursor!r} names a missing page"
            )
        named[cursor] = index + 1


def _tool(path: Path, page: int, position: int, tool: Mapping[str, Any]) -> dict:
    where = f"{path}: page {page} tool {position}"
    name = tool.get("name")
    if not isinstance(name, str) or not name:
        raise ToolsListError(f"{where} has no name")
    where = f"{where} ('{name}')"
    input_schema = _spelled(tool, "input_schema", "inputSchema", where)
    # The scanner fills an absent outputSchema with null before it compares.
    output_schema = _spelled(
        {"outputSchema": None, **tool}, "output_schema", "outputSchema", where
    )
    if input_schema is _ABSENT:
        raise ToolsListError(f"{where} has no inputSchema, which MCP requires")
    title = tool.get("title")
    if title is not None and not (isinstance(title, str) and title):
        raise ToolsListError(f"{where}: title must be a non-empty string")
    description = tool.get("description")
    if description is not None and not isinstance(description, str):
        raise ToolsListError(f"{where}: description must be a string")
    annotations = tool.get("annotations")
    for field, value in (
        ("inputSchema", input_schema),
        ("outputSchema", output_schema),
        ("annotations", annotations),
    ):
        if not _finite(value):
            raise ToolsListError(f"{where}: {field} holds NaN or infinity")
    if not isinstance(input_schema, Mapping):
        raise ToolsListError(f"{where}: inputSchema must be an object")
    _check_schema(input_schema, "inputSchema", where)
    if isinstance(output_schema, Mapping):
        _check_schema(output_schema, "outputSchema", where)
    if any(not str(key) for key in input_schema.get("properties", {})):
        raise ToolsListError(f"{where}: inputSchema property names must be non-empty")
    if "argument_names" in tool and not (
        isinstance(tool["argument_names"], list)
        and all(isinstance(item, str) for item in tool["argument_names"])
    ):
        raise ToolsListError(f"{where}: argument_names must be a list of strings")
    _check_annotations(annotations, where)
    return dict(tool)


_ABSENT = object()


def _spelled(tool: Mapping[str, Any], canonical: str, mcp: str, where: str) -> Any:
    """Return a field given in either spelling; the two may not disagree."""

    if canonical in tool and mcp in tool and tool[canonical] != tool[mcp]:
        raise ToolsListError(f"{where}: {mcp} and {canonical} disagree")
    if canonical in tool:
        return tool[canonical]
    return tool.get(mcp, _ABSENT)


def _check_schema(schema: Mapping[str, Any], field: str, where: str) -> None:
    try:
        Draft202012Validator.check_schema(dict(schema))
    except Exception as exc:  # noqa: BLE001 - the scanner refuses any failure
        message = str(exc).splitlines()[0] if str(exc) else type(exc).__name__
        raise ToolsListError(
            f"{where}: {field} is not a valid JSON Schema: {message}"
        ) from None


def _check_annotations(annotations: Any, where: str) -> None:
    if annotations is None:
        return
    if not isinstance(annotations, Mapping):
        raise ToolsListError(f"{where}: annotations must be an object")
    for hint in HINTS:
        value = annotations.get(hint)
        if value is not None and not isinstance(value, bool):
            raise ToolsListError(
                f"{where}: annotations.{hint} must be true, false or null"
            )


def _finite(value: Any) -> bool:
    """Return whether a JSON value holds no NaN or infinite number."""

    if isinstance(value, float):
        return math.isfinite(value)
    if isinstance(value, Mapping):
        return all(_finite(item) for item in value.values())
    if isinstance(value, list):
        return all(_finite(item) for item in value)
    return True


def _nfc_collision(value: Any) -> str | None:
    """Return a mapping key that collides with another once NFC-normalized."""

    if isinstance(value, Mapping):
        seen: set[str] = set()
        for key, item in value.items():
            normalized = unicodedata.normalize("NFC", key)
            if normalized in seen:
                return key
            seen.add(normalized)
            found = _nfc_collision(item)
            if found is not None:
                return found
    elif isinstance(value, list):
        for item in value:
            found = _nfc_collision(item)
            if found is not None:
                return found
    return None


__all__ = ["HINTS", "ToolsListError", "read_tools_list", "tool_identity"]
