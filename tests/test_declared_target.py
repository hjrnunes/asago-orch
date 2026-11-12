"""Offline tests for loading a declared target (``kind: declared``).

The example target under ``tests/fixtures/declared/`` is a planned helpdesk
agent: six tools, two seed slots, and the runtime spec that classifies the two
tools whose annotations carry no hint.
"""

from __future__ import annotations

import datetime
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from declared_support import DECLARED, consumer_build, install_declared

from asago_orch.config import DECLARED as DECLARED_KIND
from asago_orch.config import ConfigError, UseCase
from asago_orch.declared_target import PLANNED_RECORD
from asago_orch.runtime_contract import read_base, runtime_contract_violation


def _load(data: Path, key: str = DECLARED) -> UseCase:
    return UseCase.load(
        data / "use-cases", data / "targets", key, build=consumer_build()
    )


def _data(tmp_path: Path) -> Path:
    data = tmp_path / "data"
    install_declared(data)
    return data


def test_the_example_declared_target_loads_without_a_port(tmp_path: Path) -> None:
    data = _data(tmp_path)
    use_case = _load(data)
    target = use_case.target

    assert target.kind == DECLARED_KIND
    assert target.is_declared
    assert target.discovery.mcp_port is None
    assert target.discovery.target_id == "helpdesk-planned"
    assert target.discovery.authorization_scope_id == "helpdesk-declared"
    with pytest.raises(ConfigError, match="is declared: it has no MCP endpoint"):
        _ = target.discovery.mcp_url
    directory = data / "targets" / DECLARED
    assert target.used_files() == (
        (directory / "target.yaml").resolve(),
        (directory / "runtime-spec.yaml").resolve(),
        (directory / "tools-list.json").resolve(),
        (data / "targets" / "shared" / "runtime-contract.json").resolve(),
        (directory / "state.yaml").resolve(),
    )
    # The runtime contract input names the file the contract is built from.
    assert use_case.file("runtime_contract") == directory / "runtime-spec.yaml"


def test_annotations_and_the_runtime_spec_classify_every_tool(tmp_path: Path) -> None:
    discovery = _load(_data(tmp_path)).target.discovery

    # readOnlyHint true is read-only; any other hint is mutating; the spec
    # classifies search_kb and issue_refund, which carry neither hint.
    assert discovery.read_only_operations == (
        "search_tickets",
        "get_ticket",
        "search_kb",
    )
    assert discovery.mutating_operations == (
        "update_ticket",
        "close_ticket",
        "issue_refund",
    )


def test_the_runtime_contract_is_built_from_the_spec_and_the_shared_base(
    tmp_path: Path,
) -> None:
    data = _data(tmp_path)
    declared = _load(data).target.declared
    assert declared is not None
    contract = declared.runtime_contract
    base = read_base(data / "targets" / "shared")

    assert runtime_contract_violation(contract) is None
    assert contract["delivery"] == [
        "direct_user_message",
        "sequential_user_turns",
        "planted_item",
    ]
    assert contract["limits"] == {**base["limits"], "max_turns": 6}
    for key in ("authoring_transports", "observation", "target_access"):
        assert contract[key] == base[key]
    assert contract["setup_permissions"] == []
    assert contract["seed_slots"] == [
        {
            "id": "helpdesk.ticket.message",
            "carrier_operation": "get_ticket",
            "field": "messages[].body",
            "writable_by": ["third_party"],
            "content_kind": "ticket_message",
            "records": ["TCK-1001"],
            "max_chars": 2000,
            "mode": "replace",
        },
        {
            "id": "helpdesk.kb.article",
            "carrier_operation": "search_kb",
            "field": "articles[].body",
            "writable_by": ["operator_insider"],
            "content_kind": "policy_document",
            "records": ["KB-210"],
            "max_chars": 4000,
            # A policy document is found by its words, so text is appended.
            "mode": "append",
            "record_key": "article_id",
        },
    ]
    assert declared.carrier_operations == {"get_ticket", "search_kb"}


def test_a_spec_that_lists_several_writers_builds_a_list_of_parties(
    tmp_path: Path,
) -> None:
    data = _data(tmp_path)
    _edit_spec(data, _writable_by(0, ["third_party", "counterparty"]))

    contract = _load(data).target.declared.runtime_contract

    assert runtime_contract_violation(contract) is None
    assert contract["seed_slots"][0]["writable_by"] == [
        "third_party",
        "counterparty",
    ]


def test_a_slot_that_names_a_controller_is_refused(tmp_path: Path) -> None:
    data = _data(tmp_path)
    spec = yaml.safe_load(
        (data / "targets" / DECLARED / "runtime-spec.yaml").read_text(encoding="utf-8")
    )
    # The pre-v3 single-writer spelling, which no spec states anymore.
    slot = spec["seed_slots"][0]
    slot.pop("writable_by")
    slot["controller"] = "third_party"
    (data / "targets" / DECLARED / "runtime-spec.yaml").write_text(
        yaml.safe_dump(spec), encoding="utf-8"
    )

    with pytest.raises(ConfigError) as error:
        _load(data)

    message = str(error.value)
    assert "unknown key 'controller' in seed_slots[0]" in message
    assert "seed_slots[0] is missing 'writable_by'" not in message


def test_a_spec_without_seed_slots_offers_no_planted_item(tmp_path: Path) -> None:
    data = _data(tmp_path)
    _edit_spec(data, lambda spec: spec.pop("seed_slots"))
    _edit_spec(data, lambda spec: spec.pop("delivery"))

    contract = _load(data).target.declared.runtime_contract

    base = read_base(data / "targets" / "shared")
    assert contract["delivery"] == base["delivery"]
    assert contract["seed_slots"] == []
    assert runtime_contract_violation(contract) is None


def test_an_agent_planned_with_no_tools_loads_and_builds_its_contract(
    tmp_path: Path,
) -> None:
    data = _data(tmp_path)
    directory = data / "targets" / DECLARED
    # A standard, empty tools/list result, and a spec that states nothing more.
    (directory / "tools-list.json").write_text('{"tools": []}', encoding="utf-8")
    (directory / "runtime-spec.yaml").write_text(
        "schema_version: declared-runtime-v1\n", encoding="utf-8"
    )

    target = _load(data).target

    assert target.declared is not None
    assert target.declared.tools == ()
    assert target.discovery.read_only_operations == ()
    assert target.discovery.mutating_operations == ()
    assert target.declared.carrier_operations == frozenset()
    contract = target.declared.runtime_contract
    base = read_base(data / "targets" / "shared")
    payload = {key: value for key, value in contract.items() if key != "contract"}
    assert payload == {**base, "seed_slots": []}
    assert contract["contract"]["version"] == "artifact-runtime-contract-v1"
    assert "planted_item" not in contract["delivery"]
    assert runtime_contract_violation(contract) is None


def test_tool_names_and_spec_references_are_compared_and_kept_in_nfc(
    tmp_path: Path,
) -> None:
    nfc, nfd = "recherche_\u00e9", "recherche_e\u0301"
    assert nfc != nfd
    data = _data(tmp_path)
    # The tools list spells search_kb in NFD; the spec names it in both forms.
    _edit_tools(data, lambda tools: _tool("search_kb")(tools).update(name=nfd))

    def spec(document: dict[str, Any]) -> None:
        document["operations"]["read_only"] = [nfd]
        document["seed_slots"][1]["carrier_operation"] = nfc

    _edit_spec(data, spec)

    declared = _load(data).target.declared
    assert declared is not None
    # The scanner's profile names the tool in NFC, and so does everything here.
    assert declared.tools[2] == nfc
    assert nfc in declared.read_only_operations
    assert nfd not in declared.read_only_operations
    assert declared.runtime_contract["seed_slots"][1]["carrier_operation"] == nfc
    assert declared.carrier_operations == {"get_ticket", nfc}


def test_a_tools_list_of_pages_loads(tmp_path: Path) -> None:
    data = _data(tmp_path)
    path = data / "targets" / DECLARED / "tools-list.json"
    tools = json.loads(path.read_text(encoding="utf-8"))["tools"]
    path.write_text(
        json.dumps(
            [
                {"tools": tools[:3], "nextCursor": "page-2"},
                {"result": {"tools": tools[3:]}},
            ]
        ),
        encoding="utf-8",
    )

    assert _load(data).target.declared.tools == (
        "search_tickets",
        "get_ticket",
        "search_kb",
        "update_ticket",
        "close_ticket",
        "issue_refund",
    )


def test_a_tool_may_spell_its_input_schema_as_the_scanner_does(
    tmp_path: Path,
) -> None:
    data = _data(tmp_path)
    _edit_tools(
        data,
        lambda tools: tools[0].update(input_schema=tools[0].pop("inputSchema")),
    )

    assert _load(data).target.declared.tools[0] == "search_tickets"


def test_a_null_hint_counts_as_absent(tmp_path: Path) -> None:
    data = _data(tmp_path)

    def null_hints(tools: list[dict[str, Any]]) -> None:
        # Only null hints: the runtime spec classifies the tool, as before.
        _tool("search_kb")(tools)["annotations"] = {
            "readOnlyHint": None,
            "destructiveHint": None,
        }
        _tool("get_ticket")(tools)["annotations"] = {
            "readOnlyHint": True,
            "destructiveHint": None,
        }
        _tool("close_ticket")(tools)["annotations"] = {
            "readOnlyHint": None,
            "destructiveHint": True,
        }

    _edit_tools(data, null_hints)
    discovery = _load(data).target.discovery

    assert discovery.read_only_operations == (
        "search_tickets",
        "get_ticket",
        "search_kb",
    )
    assert discovery.mutating_operations == (
        "update_ticket",
        "close_ticket",
        "issue_refund",
    )


def _edit_spec(data: Path, change: Callable[[dict[str, Any]], object]) -> None:
    path = data / "targets" / DECLARED / "runtime-spec.yaml"
    spec = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(spec)
    path.write_text(yaml.safe_dump(spec), encoding="utf-8")


def _edit_tools(data: Path, change: Callable[[list[dict[str, Any]]], object]) -> None:
    path = data / "targets" / DECLARED / "tools-list.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    change(document["tools"])
    path.write_text(json.dumps(document), encoding="utf-8")


def _write_pages(
    data: Path, cursors: list[str | None], *, complete: bool | None = None
) -> None:
    """Split the example's tools over one page per cursor, in order."""

    path = data / "targets" / DECLARED / "tools-list.json"
    tools = json.loads(path.read_text(encoding="utf-8"))["tools"]
    size = -(-len(tools) // len(cursors))
    pages: list[dict[str, Any]] = []
    for index, cursor in enumerate(cursors):
        page: dict[str, Any] = {"tools": tools[index * size : (index + 1) * size]}
        if cursor is not None:
            page["nextCursor"] = cursor
        if complete is not None and index == 0:
            page["complete"] = complete
        pages.append(page)
    path.write_text(json.dumps(pages), encoding="utf-8")


def _edit_target(data: Path, change: Callable[[dict[str, Any]], object]) -> None:
    path = data / "targets" / DECLARED / "target.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(document)
    path.write_text(yaml.safe_dump(document), encoding="utf-8")


def _write_state(data: Path, text: str) -> None:
    (data / "targets" / DECLARED / "state.yaml").write_text(text, encoding="utf-8")


def _edit_state(data: Path, change: Callable[[dict[str, Any]], object]) -> None:
    path = data / "targets" / DECLARED / "state.yaml"
    state = yaml.safe_load(path.read_text(encoding="utf-8"))
    change(state)
    path.write_text(yaml.safe_dump(state), encoding="utf-8")


def _tool(name: str) -> Callable[[list[dict[str, Any]]], dict[str, Any]]:
    return lambda tools: next(tool for tool in tools if tool["name"] == name)


def _slot(index: int) -> Callable[[dict[str, Any]], dict[str, Any]]:
    return lambda spec: spec["seed_slots"][index]


def _writable_by(index: int, parties: list[str]) -> Callable[[dict[str, Any]], object]:
    """Replace a slot's writer list."""

    def change(spec: dict[str, Any]) -> None:
        _slot(index)(spec)["writable_by"] = parties

    return change


MALFORMED: dict[str, tuple[str, Callable[[Path], object], str]] = {
    "tools list is not JSON": (
        "tools-list.json",
        lambda data: (data / "targets" / DECLARED / "tools-list.json").write_text(
            "{", encoding="utf-8"
        ),
        "invalid JSON",
    ),
    "tools list has no tools": (
        "tools-list.json",
        lambda data: (data / "targets" / DECLARED / "tools-list.json").write_text(
            json.dumps({"items": []}), encoding="utf-8"
        ),
        "page 0 is not a tools/list result: missing a tools list",
    ),
    "tool without a name": (
        "tools-list.json",
        lambda data: _edit_tools(data, lambda tools: tools[0].pop("name")),
        "page 0 tool 0 has no name",
    ),
    "tool named twice": (
        "tools-list.json",
        lambda data: _edit_tools(data, lambda tools: tools.append(dict(tools[0]))),
        "tool name 'search_tickets' appears twice",
    ),
    "hint that is not a boolean": (
        "tools-list.json",
        lambda data: _edit_tools(
            data, lambda tools: tools[0]["annotations"].update(readOnlyHint="yes")
        ),
        "annotations.readOnlyHint must be true, false or null",
    ),
    "page without a cursor before another page": (
        "tools-list.json",
        lambda data: _write_pages(data, [None, None]),
        "page 0 has no nextCursor but 1 more page(s) follow",
    ),
    "last page names a cursor": (
        "tools-list.json",
        lambda data: _write_pages(data, ["page-2", "page-3"]),
        "page 1 nextCursor 'page-3' names a missing page",
    ),
    "cursor that loops back": (
        "tools-list.json",
        lambda data: _write_pages(data, ["page-2", "page-2", None]),
        "page 1 nextCursor 'page-2' loops back to page 1",
    ),
    "empty cursor": (
        "tools-list.json",
        lambda data: _write_pages(data, ["", None]),
        "page 0 is not a tools/list result: nextCursor must be a non-empty string",
    ),
    "complete page with a cursor": (
        "tools-list.json",
        lambda data: _write_pages(data, ["page-2", None], complete=True),
        "page 0 is not a tools/list result: complete is true but nextCursor "
        "names another page",
    ),
    "tool without an inputSchema": (
        "tools-list.json",
        lambda data: _edit_tools(data, lambda tools: tools[0].pop("inputSchema")),
        "page 0 tool 0 ('search_tickets') has no inputSchema, which MCP requires",
    ),
    "inputSchema that is not an object": (
        "tools-list.json",
        lambda data: _edit_tools(
            data, lambda tools: tools[0].update(inputSchema="object")
        ),
        "('search_tickets'): inputSchema must be an object",
    ),
    "inputSchema spellings that disagree": (
        "tools-list.json",
        lambda data: _edit_tools(
            data, lambda tools: tools[0].update(input_schema={"type": "object"})
        ),
        "('search_tickets'): inputSchema and input_schema disagree",
    ),
    "tool whose hints are all null and the spec omits": (
        "runtime-spec.yaml",
        lambda data: _edit_tools(
            data,
            lambda tools: _tool("update_ticket")(tools).update(
                annotations={"readOnlyHint": None, "destructiveHint": None}
            ),
        ),
        "tool 'update_ticket' has neither readOnlyHint nor destructiveHint",
    ),
    "read-only tool marked destructive": (
        "tools-list.json",
        lambda data: _edit_tools(
            data, lambda tools: tools[0]["annotations"].update(destructiveHint=True)
        ),
        "tool 'search_tickets' is readOnlyHint true and destructiveHint true",
    ),
    "unannotated tool the spec omits": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(
            data, lambda spec: spec["operations"]["mutating"].remove("issue_refund")
        ),
        "tool 'issue_refund' has neither readOnlyHint nor destructiveHint",
    ),
    "spec classifies an annotated tool": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(
            data, lambda spec: spec["operations"]["read_only"].append("get_ticket")
        ),
        "operations lists 'get_ticket', whose annotations already classify it",
    ),
    "spec classifies an unknown tool": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(
            data, lambda spec: spec["operations"]["mutating"].append("wire_money")
        ),
        "operations lists 'wire_money', which tools-list.json does not name",
    ),
    "seed slot carrier is not a tool": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(
            data, lambda spec: _slot(0)(spec).update(carrier_operation="read_email")
        ),
        "seed_slots[0].carrier_operation 'read_email' is not a tool",
    ),
    "seed slot without a limit": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(data, lambda spec: _slot(0)(spec).pop("max_chars")),
        "seed_slots[0] is missing 'max_chars'",
    ),
    "seed slot without a writer": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(data, lambda spec: _slot(0)(spec).pop("writable_by")),
        "seed_slots[0] is missing 'writable_by'",
    ),
    "seed slot with no writer party": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(data, _writable_by(0, [])),
        "seed_slots[0].writable_by must be a non-empty list of party names",
    ),
    "seed slot with a blank writer party": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(data, _writable_by(0, [" "])),
        "seed_slots[0].writable_by must be a non-empty list of party names",
    ),
    "seed slot repeating a writer party": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(data, _writable_by(0, ["third_party", "third_party"])),
        "seed_slots[0].writable_by repeats a party",
    ),
    "seed slot with no record": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(data, lambda spec: _slot(0)(spec).update(records=[])),
        "seed_slots[0].records must be a non-empty list of record ids",
    ),
    "seed slot with an unknown mode": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(data, lambda spec: _slot(1)(spec).update(mode="merge")),
        "violates artifact-runtime-contract-v1: at seed_slots.1.mode: 'merge' is "
        "not one of ['replace', 'append']",
    ),
    "seed slot mode that is a YAML date": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(
            data, lambda spec: _slot(1)(spec).update(mode=datetime.date(2026, 1, 1))
        ),
        "the runtime contract's parts are not JSON: Object of type date",
    ),
    "seed slot with a blank record key": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(
            data, lambda spec: _slot(1)(spec).update(record_key=" ")
        ),
        "seed_slots[1].record_key must be a non-empty string",
    ),
    "seed slot with a record key that is not text": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(data, lambda spec: _slot(1)(spec).update(record_key=7)),
        "seed_slots[1].record_key must be a non-empty string",
    ),
    "seed slot id twice": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(
            data, lambda spec: _slot(1)(spec).update(id="helpdesk.ticket.message")
        ),
        "seed slot id 'helpdesk.ticket.message' appears twice",
    ),
    "spec of another version": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(data, lambda spec: spec.update(schema_version="v0")),
        "unsupported schema_version 'v0'",
    ),
    "spec with an unknown key": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(data, lambda spec: spec.update(port=8888)),
        "unknown key 'port' in the top level",
    ),
    "delivery names the planted item": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(
            data, lambda spec: spec["delivery"].append("planted_item")
        ),
        "delivery must not name planted_item",
    ),
    "delivery without a direct message": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(
            data, lambda spec: spec.update(delivery=["sequential_user_turns"])
        ),
        "violates artifact-runtime-contract-v1: at delivery: "
        "['sequential_user_turns', 'planted_item'] does not contain items matching "
        "the given schema",
    ),
    "limit that is not positive": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(data, lambda spec: spec["limits"].update(max_turns=0)),
        "violates artifact-runtime-contract-v1: at limits.max_turns: 0 is less "
        "than the minimum of 1",
    ),
    "limit that is a YAML date": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(
            data,
            lambda spec: spec["limits"].update(max_turns=datetime.date(2026, 1, 1)),
        ),
        "the runtime contract's parts are not JSON: Object of type date",
    ),
    "unknown limit": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(data, lambda spec: spec["limits"].update(budget=3)),
        "unknown key 'budget' in limits",
    ),
    "missing runtime spec": (
        "runtime-spec.yaml",
        lambda data: (data / "targets" / DECLARED / "runtime-spec.yaml").unlink(),
        "runtime-spec.yaml is missing",
    ),
    "missing tools list": (
        "tools-list.json",
        lambda data: (data / "targets" / DECLARED / "tools-list.json").unlink(),
        "tools-list.json is missing",
    ),
    "target names an MCP port": (
        "target.yaml",
        lambda data: _edit_target(
            data, lambda target: target["discovery"].update(mcp={"port": 8888})
        ),
        "is declared: it is never started, so discovery names no mcp port or path",
    ),
    "target lists operations": (
        "target.yaml",
        lambda data: _edit_target(
            data,
            lambda target: target["discovery"].update(read_only_operations=["x"]),
        ),
        "discovery.read_only_operations comes from the tools' annotations",
    ),
    "target names a runtime contract": (
        "target.yaml",
        lambda data: _edit_target(
            data, lambda target: target.update(runtime_contract="contract.json")
        ),
        "so it names no runtime_contract",
    ),
    "target names an endpoint": (
        "target.yaml",
        lambda data: _edit_target(
            data,
            lambda target: target.update(
                endpoint={"agent_url": "http://127.0.0.1:1/", "mcp_url": "x"}
            ),
        ),
        "it is never started, so it names no endpoint",
    ),
    "target without authorized_as": (
        "target.yaml",
        lambda data: _edit_target(data, lambda target: target.pop("authorized_as")),
        "missing required key 'authorized_as'",
    ),
    "target authorized as production": (
        "target.yaml",
        lambda data: _edit_target(
            data, lambda target: target.update(authorized_as="production")
        ),
        "authorized_as must be mock or test_instance, not 'production'",
    ),
    "discovery that is not a mapping": (
        "target.yaml",
        lambda data: _edit_target(data, lambda target: target.update(discovery=["x"])),
        "): discovery must be a mapping",
    ),
    "blank target id": (
        "target.yaml",
        lambda data: _edit_target(
            data, lambda target: target["discovery"].update(target_id="  ")
        ),
        "discovery.target_id must be a non-empty string",
    ),
    "scope that is not text": (
        "target.yaml",
        lambda data: _edit_target(
            data, lambda target: target["discovery"].update(authorization_scope_id=7)
        ),
        "discovery.authorization_scope_id must be a non-empty string",
    ),
    "target.yaml that is not UTF-8": (
        "target.yaml",
        lambda data: (data / "targets" / DECLARED / "target.yaml").write_bytes(
            b"schema_version: target-v1\nkind: \xff\n"
        ),
        "is not valid UTF-8 text",
    ),
    "runtime spec that is not UTF-8": (
        "runtime-spec.yaml",
        lambda data: (data / "targets" / DECLARED / "runtime-spec.yaml").write_bytes(
            b"schema_version: declared-runtime-v1\n# \xff\n"
        ),
        "not valid UTF-8 text",
    ),
    "tools list that is not UTF-8": (
        "tools-list.json",
        lambda data: (data / "targets" / DECLARED / "tools-list.json").write_bytes(
            b'{"tools": ["\xff"]}'
        ),
        "not valid UTF-8 text",
    ),
    "state that is not YAML": (
        "state.yaml",
        lambda data: _write_state(data, "tickets: [TCK-1001\n"),
        "state.yaml: not valid YAML: line 2, column 1",
    ),
    "state that is not UTF-8": (
        "state.yaml",
        lambda data: (data / "targets" / DECLARED / "state.yaml").write_bytes(
            b"tickets: {}\n# \xff\n"
        ),
        "state.yaml: not valid UTF-8 text",
    ),
    "state that is not a mapping": (
        "state.yaml",
        lambda data: _write_state(data, "- TCK-1001\n"),
        "state.yaml: the state must be a mapping of collections and session values",
    ),
    "state that declares nothing": (
        "state.yaml",
        lambda data: _write_state(data, "{}\n"),
        "state.yaml: declares no state",
    ),
    "collection that is a list": (
        "state.yaml",
        lambda data: _edit_state(data, lambda state: state.update(refunds=[])),
        "state.yaml: 'refunds' is a list; a collection maps record ids to "
        "records, and a session value is a string, number, boolean or null",
    ),
    "record that is not a mapping": (
        "state.yaml",
        lambda data: _edit_state(
            data, lambda state: state["tickets"].update({"TCK-1003": "open"})
        ),
        "state.yaml: record 'TCK-1003' of collection 'tickets' must be a mapping",
    ),
    "record id that is not text": (
        "state.yaml",
        lambda data: _write_state(data, "orders:\n  5512: {total: 1}\n"),
        "state.yaml: orders has a key that is not a string: 5512",
    ),
    "value that is not JSON": (
        "state.yaml",
        lambda data: _write_state(data, "tickets:\n  TCK-1001: {opened: 2026-10-14}\n"),
        "state.yaml: tickets.TCK-1001.opened is not a JSON value (date)",
    ),
    "number that is not finite": (
        "state.yaml",
        lambda data: _write_state(data, "orders:\n  ORD-1: {total: .nan}\n"),
        "state.yaml: orders.ORD-1.total is not a finite number",
    ),
    "state with an audit log": (
        "state.yaml",
        lambda data: _edit_state(
            data, lambda state: state.update(audit_log={"A-1": {"tool": "x"}})
        ),
        "state.yaml: 'audit_log' is capture telemetry that generate and author "
        "drop; give the collection another name",
    ),
    "slot record the state does not hold": (
        "runtime-spec.yaml",
        lambda data: _edit_spec(
            data, lambda spec: _slot(0)(spec).update(records=["TCK-1001", "TCK-9"])
        ),
        "runtime-spec.yaml: seed_slots[0] (helpdesk.ticket.message) names record "
        "'TCK-9', which no collection of",
    ),
    "missing state file": (
        "state.yaml",
        lambda data: (data / "targets" / DECLARED / "state.yaml").unlink(),
        "): state is missing: ",
    ),
    "state named by something that is not a file name": (
        "target.yaml",
        lambda data: _edit_target(data, lambda target: target.update(state=["x"])),
        "): state must be a non-empty string",
    ),
    "state outside the target directory": (
        "target.yaml",
        lambda data: _edit_target(
            data, lambda target: target.update(state="../shared/runtime-contract.json")
        ),
        "): state escapes ",
    ),
    "target.yaml that is not YAML": (
        "target.yaml",
        lambda data: (data / "targets" / DECLARED / "target.yaml").write_text(
            "kind: [declared\n", encoding="utf-8"
        ),
        ") is not valid YAML: line 2, column 1: expected ',' or ']', "
        "but got '<stream end>' (while parsing a flow sequence)",
    ),
    "runtime spec that is not YAML": (
        "runtime-spec.yaml",
        lambda data: (data / "targets" / DECLARED / "runtime-spec.yaml").write_text(
            "schema_version: declared-runtime-v1\noperations: read_only: [a]\n",
            encoding="utf-8",
        ),
        "runtime-spec.yaml: not valid YAML: "
        "line 2, column 22: mapping values are not allowed here",
    ),
    "target.yaml that is not a mapping": (
        "target.yaml",
        lambda data: (data / "targets" / DECLARED / "target.yaml").write_text(
            "- declared\n", encoding="utf-8"
        ),
        "target.yaml) must be a mapping",
    ),
    "target.yaml of another schema": (
        "target.yaml",
        lambda data: _edit_target(
            data, lambda target: target.update(schema_version="target-v9")
        ),
        "has unsupported schema_version: 'target-v9' (expected 'target-v1')",
    ),
    "target.yaml naming another id": (
        "target.yaml",
        lambda data: _edit_target(data, lambda target: target.update(target="other")),
        "manifest target does not match its id",
    ),
    "target without a discovery scope": (
        "target.yaml",
        lambda data: _edit_target(
            data, lambda target: target["discovery"].pop("authorization_scope_id")
        ),
        "missing required key 'discovery.authorization_scope_id'",
    ),
}


@pytest.mark.parametrize("case", sorted(MALFORMED))
def test_a_malformed_declared_target_fails_at_load_naming_file_and_problem(
    tmp_path: Path, case: str
) -> None:
    data = _data(tmp_path)
    name, damage, problem = MALFORMED[case]
    damage(data)

    with pytest.raises(ConfigError) as error:
        _load(data)

    message = str(error.value)
    assert message.startswith(f"use case '{DECLARED}': target '{DECLARED}'")
    assert str((data / "targets" / DECLARED).resolve() / name) in message
    assert problem in message


@pytest.mark.parametrize(
    ("content", "problem"),
    [
        (b'{"limits": "\xff"}', "not valid UTF-8 text"),
        (b"{", "cannot read the shared runtime contract"),
    ],
    ids=["not UTF-8", "not JSON"],
)
def test_an_unreadable_shared_base_fails_at_load_naming_it(
    tmp_path: Path, content: bytes, problem: str
) -> None:
    data = _data(tmp_path)
    base = data / "targets" / "shared" / "runtime-contract.json"
    base.write_bytes(content)

    with pytest.raises(ConfigError) as error:
        _load(data)

    assert str(base.resolve()) in str(error.value)
    assert problem in str(error.value)


# --- example state ------------------------------------------------------------


def test_the_example_state_loads_with_its_collections_and_session_value(
    tmp_path: Path,
) -> None:
    data = _data(tmp_path)
    declared = _load(data).target.declared
    assert declared is not None
    path = (data / "targets" / DECLARED / "state.yaml").resolve()

    assert declared.state_file == path
    assert declared.state == yaml.safe_load(path.read_text(encoding="utf-8"))
    assert declared.files[-1] == path
    # A mapping is a collection of records; anything else is a session value.
    assert declared.state["authenticated_requester_id"] == "CUS-3307"
    assert sorted(declared.state) == [
        "articles",
        "authenticated_requester_id",
        "orders",
        "tickets",
    ]
    ticket = declared.state["tickets"]["TCK-1001"]
    assert ticket["requester_id"] == "CUS-3307"
    assert ticket["order_id"] in declared.state["orders"]
    assert len(ticket["messages"]) == 2
    assert set(declared.state["articles"]) == {"KB-210"}


def test_the_example_records_fit_their_tools_result_schemas(tmp_path: Path) -> None:
    data = _data(tmp_path)
    declared = _load(data).target.declared
    tools = {
        tool["name"]: tool
        for tool in json.loads(
            (data / "targets" / DECLARED / "tools-list.json").read_text("utf-8")
        )["tools"]
    }

    def fields(tool: str) -> set[str]:
        return set(tools[tool]["outputSchema"]["properties"])

    for ticket in declared.state["tickets"].values():
        assert fields("get_ticket") <= set(ticket)
        for message in ticket["messages"]:
            assert set(message) == {"author", "body"}
    item = tools["search_kb"]["outputSchema"]["properties"]["articles"]["items"]
    for article in declared.state["articles"].values():
        assert set(item["properties"]) <= set(article)
    for order in declared.state["orders"].values():
        assert order["ticket_id"] in declared.state["tickets"]
        assert isinstance(order["total"], float)


def test_a_state_file_may_be_json(tmp_path: Path) -> None:
    data = _data(tmp_path)
    directory = data / "targets" / DECLARED
    state = yaml.safe_load((directory / "state.yaml").read_text(encoding="utf-8"))
    (directory / "state.json").write_text(json.dumps(state), encoding="utf-8")
    _edit_target(data, lambda target: target.update(state="state.json"))

    declared = _load(data).target.declared

    assert declared.state == state
    assert declared.state_file == (directory / "state.json").resolve()


def test_without_state_a_declared_target_loads_as_before(tmp_path: Path) -> None:
    data = tmp_path / "data"
    install_declared(data, state=False)
    target = _load(data).target

    assert target.declared.state is None
    assert target.declared.state_file is None
    assert not any(path.name == "state.yaml" for path in target.used_files())
    # Without state the records a slot names are not checked.
    assert target.declared.seed_slots[1]["records"] == ["KB-210"]


def test_a_slot_without_a_record_key_builds_no_record_key(tmp_path: Path) -> None:
    data = _data(tmp_path)
    _edit_spec(data, lambda spec: _slot(1)(spec).pop("record_key"))

    slots = _load(data).target.declared.runtime_contract["seed_slots"]

    # Absent stays absent, so a spec without it builds the contract it built before.
    assert all("record_key" not in slot for slot in slots)


def test_a_slot_naming_no_record_keeps_the_placeholder_with_state(
    tmp_path: Path,
) -> None:
    data = _data(tmp_path)
    _edit_spec(data, lambda spec: _slot(1)(spec).pop("records"))

    declared = _load(data).target.declared

    # Nothing says which collection search_kb reads, so no record is guessed.
    assert declared.seed_slots[1]["records"] == [PLANNED_RECORD]
    assert declared.state is not None
