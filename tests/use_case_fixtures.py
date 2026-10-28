"""Write ``use-case-v1`` and ``target-v2`` files for test configurations.

A test's data directory holds ``targets/<target>/`` and ``use-cases/<id>/``,
the layout of the shipped ``data/``. A test target runs on ``DEMO_PORT``.
"""

from __future__ import annotations

import json
import shutil
from collections.abc import Mapping
from pathlib import Path
from typing import Any

import yaml
from config_keys import TARGET_DISCOVERY

# The use-case input files, by input key.
USE_CASE_FILES = {
    "use_case": "use-case.txt",
    "risk_extraction": "risk-extraction.json",
    "sssom": "sssom.tsv",
    "qualification_facts": "qualification-facts.yaml",
}
RUNTIME_CONTRACT_FILE = "runtime-contract.json"
DEMO_PORT = 8888
DEMO_MCP_URL = "http://127.0.0.1:{port}/sse"
DEMO_AGENT_URL = "http://127.0.0.1:8321/v1"
DECLARATION_FILES = ("tools-list.json", "runtime-spec.yaml")


def shipped_declarations(key: str) -> Path:
    """Return the directory of a shipped target's declaration files.

    The shipped targets read the target checkout's own files, so this follows
    the configured target repository (``ASAGO_ORCH_TARGET``).
    """

    from asago_orch.config import load_config

    return load_config().target(key).declaration.tools_list.parent


# The demo target's tools: the read-only and the mutating one TARGET_DISCOVERY
# lists. Its tools list classifies them by their annotations.
DEMO_TOOLS = ("get_item", "set_item")
DEMO_MUTATING = frozenset({"set_item"})


def demo_tools_list(tools: tuple[str, ...] = DEMO_TOOLS) -> dict[str, Any]:
    """Return a tools list of ``tools``; only ``set_item`` is mutating."""

    return {
        "tools": [
            {
                "name": name,
                "description": f"The demo target's {name}.",
                "inputSchema": {"type": "object", "properties": {}},
                "annotations": {"readOnlyHint": name not in DEMO_MUTATING},
            }
            for name in tools
        ]
    }


def write_target(
    data: Path,
    key: str,
    *,
    discovery: Mapping[str, Any] | None = None,
    mcp_url: str = DEMO_MCP_URL,
    contract: str | None = None,
    kind: str = "live",
    declaration: str | None = None,
    tools: tuple[str, ...] = DEMO_TOOLS,
    endpoint: Mapping[str, Any] | None = None,
) -> Path:
    """Write ``data/targets/<key>/`` and return its ``target.yaml``.

    The target is a ``mock`` with an endpoint at ``mcp_url``, plus the keys
    ``endpoint`` adds to that block. Its tools list and runtime spec declare
    ``tools`` and no seed slot, or, with ``declaration``, are copies of that
    shipped target's files.
    """

    directory = data / "targets" / key
    directory.mkdir(parents=True, exist_ok=True)
    (directory / RUNTIME_CONTRACT_FILE).write_text(
        contract if contract is not None else f"{key} {RUNTIME_CONTRACT_FILE}\n",
        encoding="utf-8",
    )
    if declaration is not None:
        for name in DECLARATION_FILES:
            shutil.copy2(shipped_declarations(declaration) / name, directory / name)
    else:
        (directory / "tools-list.json").write_text(
            json.dumps(demo_tools_list(tools), indent=2) + "\n", encoding="utf-8"
        )
        (directory / "runtime-spec.yaml").write_text(
            "schema_version: declared-runtime-v1\n", encoding="utf-8"
        )
    section = dict(discovery if discovery is not None else TARGET_DISCOVERY)
    section.setdefault("capture", {"query_source": "use_case"})
    manifest = directory / "target.yaml"
    manifest.write_text(
        yaml.safe_dump(
            {
                "schema_version": "target-v2",
                "target": key,
                "kind": kind,
                "authorized_as": "mock",
                "runtime_contract": RUNTIME_CONTRACT_FILE,
                "endpoint": {
                    "agent_url": DEMO_AGENT_URL,
                    "mcp_url": mcp_url,
                    "port": DEMO_PORT,
                    **(endpoint or {}),
                },
                "discovery": section,
            }
        ),
        encoding="utf-8",
    )
    return manifest


def write_use_case(
    data: Path,
    key: str,
    *,
    target: str,
    contents: Mapping[str, str] | None = None,
    twin_of: str | None = None,
) -> Path:
    """Write ``data/use-cases/<key>/`` and return its ``use-case.yaml``.

    ``contents`` maps an input key to its file's text; the others get a line
    naming the file. ``twin_of`` names the use case this one is the twin of.
    """

    directory = data / "use-cases" / key
    directory.mkdir(parents=True, exist_ok=True)
    for input_key, name in USE_CASE_FILES.items():
        text = (contents or {}).get(input_key, f"{key} {name}\n")
        (directory / name).write_text(text, encoding="utf-8")
    manifest = directory / "use-case.yaml"
    manifest.write_text(
        yaml.safe_dump(
            {
                "schema_version": "use-case-v1",
                "use_case": key,
                "target": target,
                **({"twin_of": twin_of} if twin_of is not None else {}),
                "inputs": dict(USE_CASE_FILES),
            }
        ),
        encoding="utf-8",
    )
    return manifest


def write_use_case_with_target(
    data: Path, key: str, **target_options: Any
) -> tuple[Path, Path]:
    """Write a target and a use case of the same id, as the shipped ones are."""

    return (
        write_use_case(data, key, target=key),
        write_target(data, key, **target_options),
    )
