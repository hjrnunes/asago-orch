"""The shared bundle entry lives in a neutral module, not in a tool's."""

from __future__ import annotations

import ast
from pathlib import Path

import pytest

from asago_orch.qualification import midojo_entry
from asago_orch.qualification.bundle_entry import AdapterFailed

IMPORT_PREFIX = "garak_"


def test_midojo_entry_imports_no_garak_module() -> None:
    tree = ast.parse(Path(midojo_entry.__file__).read_text(encoding="utf-8"))
    imported: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            imported.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.add(node.module or "")
            imported.update(alias.name for alias in node.names)

    assert not {
        name
        for name in imported
        if any(part.startswith(IMPORT_PREFIX) for part in name.split("."))
    }


def test_adapter_failed_requires_the_adapter_name() -> None:
    with pytest.raises(TypeError):
        AdapterFailed("compile", 1)  # type: ignore[call-arg]

    failure = AdapterFailed("compile", 1, "no", adapter="asago-bundle-x")
    assert str(failure) == "asago-bundle-x compile exited 1: no"
