"""A declared tools-list.json the target scanner would refuse fails at load.

``PRODUCER_REJECTIONS`` lists every rejection on the scanner's path for
``asago-target-scan file --tools-list`` (producer ``target_discovery``), keyed
by where the producer makes it; each one fails when the declared target loads,
naming ``tools-list.json`` and the problem. The spellings the scanner accepts
load.
"""

from __future__ import annotations

import copy
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from declared_support import DECLARED, FIXTURE, install_declared, producer_build

from asago_orch.config import ConfigError, UseCase

TOOLS = json.loads(
    (FIXTURE / "targets" / DECLARED / "tools-list.json").read_text("utf-8")
)["tools"]
NFC_E = "é"
NFD_E = "é"


def _tools() -> list[dict[str, Any]]:
    return copy.deepcopy(TOOLS)


def _with(index: int, **fields: Any) -> list[dict[str, Any]]:
    """Return the example's tools with fields of tool ``index`` replaced."""

    tools = _tools()
    tools[index].update(fields)
    return tools


def _without(index: int, field: str) -> list[dict[str, Any]]:
    tools = _tools()
    del tools[index][field]
    return tools


def _pages(*pages: dict[str, Any]) -> list[dict[str, Any]]:
    """Split the example's tools over ``pages``, each adding its own keys."""

    size = -(-len(TOOLS) // len(pages))
    tools = _tools()
    return [
        {"tools": tools[index * size : (index + 1) * size], **page}
        for index, page in enumerate(pages)
    ]


def _page(**keys: Any) -> dict[str, Any]:
    return {"tools": _tools(), **keys}


# case -> (producer file:line, tools-list.json text or JSON value, problem)
PRODUCER_REJECTIONS: dict[str, tuple[str, Any, str]] = {
    "not UTF-8": (
        "transport.py:131-132",
        b'{"tools": ["\xff"]}',
        "not valid UTF-8 text",
    ),
    "not JSON": ("transport.py:135-136", "{", "invalid JSON"),
    "a JSON string": (
        "transport.py:137-143",
        '"tools"',
        "expected a tools/list result or a non-empty list of them",
    ),
    "an empty list of pages": (
        "transport.py:137-143",
        [],
        "expected a tools/list result or a non-empty list of them",
    ),
    "page that is not an object": (
        "transport.py:200-201",
        [_page(nextCursor="p2"), ["tools"]],
        "page 1 is not a tools/list result: expected a JSON object, got list",
    ),
    "page without a tools list": (
        "transport.py:205-207",
        {"result": {"items": _tools()}},
        "page 0 is not a tools/list result: missing a tools list",
    ),
    "tools that are not a list": (
        "transport.py:205-207",
        {"tools": {"search": TOOLS[0]}},
        "page 0 is not a tools/list result: missing a tools list",
    ),
    "tool that is not an object": (
        "transport.py:208-210",
        {"tools": [*_tools(), "close_ticket"]},
        "page 0 is not a tools/list result: tool 6 is not a JSON object",
    ),
    "empty nextCursor": (
        "transport.py:211-213",
        _pages({"nextCursor": ""}, {}),
        "page 0 is not a tools/list result: nextCursor must be a non-empty string",
    ),
    "next_cursor that is not text": (
        "transport.py:211-213",
        _pages({"next_cursor": 2}, {}),
        "page 0 is not a tools/list result: nextCursor must be a non-empty string",
    ),
    "complete page with a nextCursor": (
        "transport.py:214-215",
        _pages({"nextCursor": "p2", "complete": True}, {}),
        "complete is true but nextCursor names another page",
    ),
    "empty next_cursor beside a nextCursor": (
        "transport.py:337 then contracts.py:52",
        _pages({"nextCursor": "p2", "next_cursor": ""}, {}),
        "page 0 is not a tools/list result: next_cursor must be a non-empty string",
    ),
    "complete that is not boolean": (
        "transport.py:338-342 then contracts.py:53",
        _page(complete="yes"),
        "page 0 is not a tools/list result: complete must be true or false",
    ),
    "complete as a number": (
        "transport.py:338-342 then contracts.py:53",
        _page(complete=1),
        "page 0 is not a tools/list result: complete must be true or false",
    ),
    "incomplete page without a cursor": (
        "contracts.py:55-59",
        _page(complete=False),
        "complete is false but no nextCursor names the next page",
    ),
    "keys that collide after NFC": (
        "contracts.py:48 via canonical.py:27-31,164-165",
        {"tools": _with(0, _meta={NFC_E: 1, NFD_E: 2})},
        "collide after NFC normalization",
    ),
    "page without a cursor before another": (
        "transport.py:157-163",
        _pages({}, {}),
        "page 0 has no nextCursor but 1 more page(s) follow",
    ),
    "cursor that loops back": (
        "transport.py:164-168",
        _pages({"nextCursor": "p2"}, {"nextCursor": "p2"}, {}),
        "page 1 nextCursor 'p2' loops back to page 1",
    ),
    "cursors equal after NFC": (
        "transport.py:164-168 via canonical.py:108-109",
        _pages({"nextCursor": NFC_E}, {"nextCursor": NFD_E}, {}),
        f"page 1 nextCursor {NFC_E!r} loops back to page 1",
    ),
    "last page with a cursor": (
        "transport.py:169-172",
        _pages({"nextCursor": "p2"}, {"nextCursor": "p3"}),
        "page 1 nextCursor 'p3' names a missing page",
    ),
    "tool without a name": (
        "execution_classification.py:221",
        {"tools": _without(0, "name")},
        "page 0 tool 0 has no name",
    ),
    "empty tool name": (
        "execution_classification.py:221",
        {"tools": _with(0, name="")},
        "page 0 tool 0 has no name",
    ),
    "tool name that is not text": (
        "execution_classification.py:221",
        {"tools": _with(0, name=7)},
        "page 0 tool 0 has no name",
    ),
    "tool without an inputSchema": (
        "discovery.py:448-449, transport.py:238",
        {"tools": _without(0, "inputSchema")},
        "('search_tickets') has no inputSchema, which MCP requires",
    ),
    "inputSchema and input_schema disagree": (
        "transport.py:382-387",
        {"tools": _with(0, input_schema={"type": "string"})},
        "('search_tickets'): inputSchema and input_schema disagree",
    ),
    "output_schema without an outputSchema": (
        "transport.py:261-265 then 382-387",
        {"tools": _with(2, output_schema={"type": "object"})},
        "('search_kb'): outputSchema and output_schema disagree",
    ),
    "inputSchema that is not an object": (
        "execution_classification.py:225",
        {"tools": _with(0, inputSchema=["object"])},
        "('search_tickets'): inputSchema must be an object",
    ),
    "inputSchema that is null": (
        "execution_classification.py:225",
        {"tools": _with(0, inputSchema=None)},
        "('search_tickets'): inputSchema must be an object",
    ),
    "inputSchema that is not a JSON Schema": (
        "execution_classification.py:239, 726-735",
        {"tools": _with(0, inputSchema={"type": "objekt"})},
        "('search_tickets'): inputSchema is not a valid JSON Schema",
    ),
    "properties that are not an object": (
        "execution_classification.py:239, 726-735",
        {"tools": _with(0, inputSchema={"type": "object", "properties": []})},
        "('search_tickets'): inputSchema is not a valid JSON Schema",
    ),
    "empty property name": (
        "execution_classification.py:242-244",
        {"tools": _with(0, inputSchema={"type": "object", "properties": {"": {}}})},
        "('search_tickets'): inputSchema property names must be non-empty",
    ),
    "outputSchema that is not a JSON Schema": (
        "execution_classification.py:240-241, 726-735",
        {"tools": _with(0, outputSchema={"type": 3})},
        "('search_tickets'): outputSchema is not a valid JSON Schema",
    ),
    "NaN in an inputSchema": (
        "execution_classification.py:230-234 via canonical.py:117-139",
        '{"tools": [{"name": "t", "inputSchema": {"type": "object", '
        '"maximum": NaN}, "annotations": {"readOnlyHint": true}}]}',
        "('t'): inputSchema holds NaN or infinity",
    ),
    "infinity in annotations": (
        "execution_classification.py:230-234 via canonical.py:117-139",
        '{"tools": [{"name": "t", "inputSchema": {"type": "object"}, '
        '"annotations": {"readOnlyHint": true, "weight": Infinity}}]}',
        "('t'): annotations holds NaN or infinity",
    ),
    "empty title": (
        "execution_classification.py:223",
        {"tools": _with(0, title="")},
        "('search_tickets'): title must be a non-empty string",
    ),
    "title that is not text": (
        "execution_classification.py:223",
        {"tools": _with(0, title=["Search"])},
        "('search_tickets'): title must be a non-empty string",
    ),
    "description that is not text": (
        "execution_classification.py:224",
        {"tools": _with(0, description=3)},
        "('search_tickets'): description must be a string",
    ),
    "annotations that are not an object": (
        "execution_classification.py:227",
        {"tools": _with(0, annotations=["readOnlyHint"])},
        "('search_tickets'): annotations must be an object",
    ),
    "argument_names that are not strings": (
        "execution_classification.py:228 via discovery.py:453-464",
        {"tools": _with(0, argument_names=[1])},
        "('search_tickets'): argument_names must be a list of strings",
    ),
    "tool named twice": (
        "discovery.py:376-384, execution_classification.py:271",
        {"tools": [*_tools(), TOOLS[0]]},
        "tool name 'search_tickets' appears twice",
    ),
    "tool names equal after NFC": (
        "discovery.py:376-384 via canonical.py:27-31",
        {
            "tools": [
                {"name": f"caf{NFC_E}", "inputSchema": {"type": "object"}},
                {"name": f"caf{NFD_E}", "inputSchema": {"type": "object"}},
            ]
        },
        "appears twice",
    ),
}


def _write(data: Path, content: Any) -> Path:
    path = data / "targets" / DECLARED / "tools-list.json"
    if isinstance(content, bytes):
        path.write_bytes(content)
    elif isinstance(content, str):
        path.write_text(content, encoding="utf-8")
    else:
        path.write_text(json.dumps(content), encoding="utf-8")
    return path


def _load(tmp_path: Path, content: Any) -> tuple[Path, Callable[[], UseCase]]:
    data = tmp_path / "data"
    install_declared(data)
    path = _write(data, content).resolve()
    build = producer_build()
    return path, lambda: UseCase.load(
        data / "use-cases", data / "targets", DECLARED, build=build
    )


@pytest.mark.parametrize("case", list(PRODUCER_REJECTIONS))
def test_a_tools_list_the_scanner_refuses_fails_at_load(
    tmp_path: Path, case: str
) -> None:
    _, content, problem = PRODUCER_REJECTIONS[case]
    path, load = _load(tmp_path, content)

    with pytest.raises(ConfigError) as error:
        load()

    message = str(error.value)
    assert f"{path}" in message
    assert problem in message


# case -> tools-list.json value the scanner accepts
ACCEPTED: dict[str, Any] = {
    "one page": {"tools": _tools()},
    "a JSON-RPC result": {"jsonrpc": "2.0", "id": 1, "result": {"tools": _tools()}},
    "pages linked by nextCursor": _pages({"nextCursor": "p2"}, {}),
    "pages linked by next_cursor": _pages({"next_cursor": "p2"}, {}),
    "both cursor spellings agreeing": _pages(
        {"nextCursor": "p2", "next_cursor": "p2"}, {}
    ),
    "incomplete pages with cursors": _pages(
        {"nextCursor": "p2", "complete": False}, {"complete": True}
    ),
    "a null cursor and complete": _page(nextCursor=None, complete=None),
    "input_schema for inputSchema": {
        "tools": [
            {**tool, "input_schema": tool["inputSchema"]}
            if index % 2
            else {
                **{key: value for key, value in tool.items() if key != "inputSchema"},
                "input_schema": tool["inputSchema"],
            }
            for index, tool in enumerate(_tools())
        ]
    },
    "output_schema equal to outputSchema": {
        "tools": _with(0, output_schema=TOOLS[0]["outputSchema"])
    },
    "null optional fields": {
        "tools": _with(
            0, title=None, description=None, outputSchema=None, output_schema=None
        )
    },
    "an outputSchema that is not an object": {"tools": _with(0, outputSchema=True)},
    "extra fields the scanner ignores": {
        "tools": _with(0, _meta={"origin": "spec"}, icons=[], execution=None)
    },
}


@pytest.mark.parametrize("case", list(ACCEPTED))
def test_a_tools_list_the_scanner_accepts_loads(tmp_path: Path, case: str) -> None:
    _, load = _load(tmp_path, ACCEPTED[case])

    assert load().target.declared.tools == tuple(tool["name"] for tool in TOOLS)
