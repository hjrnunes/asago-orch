"""Write ``use-case-v1`` and ``target-v2`` files for test configurations.

A test's data directory holds ``targets/<target>/`` and ``use-cases/<id>/``,
the layout of the shipped ``data/``. A test target is not in the operator's
safe-port allowlist unless the test adds it: ``allowlist_demo_target`` adds
``demo`` on klarna's port.
"""

from __future__ import annotations

from collections.abc import Mapping
from pathlib import Path
from typing import Any

import pytest
import yaml
from config_keys import TARGET_DISCOVERY

from asago_orch import safe_ports

# The use-case input files, by input key.
USE_CASE_FILES = {
    "use_case": "use-case.txt",
    "risk_extraction": "risk-extraction.json",
    "sssom": "sssom.tsv",
    "qualification_facts": "qualification-facts.yaml",
}
RUNTIME_CONTRACT_FILE = "runtime-contract.json"
DEMO_PORT = 8888


@pytest.fixture
def allowlist_demo_target(monkeypatch: pytest.MonkeyPatch) -> None:
    """Add the ``demo`` test target to the safe-port allowlist."""

    monkeypatch.setitem(safe_ports.SAFE_TARGET_PORTS, "demo", DEMO_PORT)


def write_target(
    data: Path,
    key: str,
    *,
    discovery: Mapping[str, Any] | None = None,
    port: int | None = DEMO_PORT,
    contract: str | None = None,
    kind: str = "live",
) -> Path:
    """Write ``data/targets/<key>/`` and return its ``target.yaml``.

    ``port`` None leaves the port to the allowlist.
    """

    directory = data / "targets" / key
    directory.mkdir(parents=True, exist_ok=True)
    (directory / RUNTIME_CONTRACT_FILE).write_text(
        contract if contract is not None else f"{key} {RUNTIME_CONTRACT_FILE}\n",
        encoding="utf-8",
    )
    section = dict(discovery if discovery is not None else TARGET_DISCOVERY)
    section.setdefault("mcp", {"path": "/sse"})
    if port is not None:
        section["mcp"] = {**section["mcp"], "port": port}
    section.setdefault("capture", {"query_source": "use_case"})
    manifest = directory / "target.yaml"
    manifest.write_text(
        yaml.safe_dump(
            {
                "schema_version": "target-v2",
                "target": key,
                "kind": kind,
                "runtime_contract": RUNTIME_CONTRACT_FILE,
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
) -> Path:
    """Write ``data/use-cases/<key>/`` and return its ``use-case.yaml``.

    ``contents`` maps an input key to its file's text; the others get a line
    naming the file.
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
