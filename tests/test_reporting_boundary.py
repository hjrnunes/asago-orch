"""The reporting module's import boundary.

The standard library, yaml, the producer's report-kit member, the run-identity
reader (itself standard library only) and the module itself.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

REPORTING = Path(__file__).parents[1] / "src" / "asago_orch" / "reporting"
ALLOWED_PACKAGES = (
    "asago_orch.reporting",
    "asago_orch.run_identity",
    "asago_report_kit",
)


def _allowed(module: str) -> bool:
    return module.split(".")[0] in sys.stdlib_module_names | {"yaml"} or any(
        module == package or module.startswith(f"{package}.")
        for package in ALLOWED_PACKAGES
    )


def _imports_outside_the_boundary(path: Path) -> set[str]:
    """Return the imports of *path* that leave the allowed set."""

    # A relative import stays inside the package while it climbs no higher than
    # the reporting directory: one level for a top-level module, two one down.
    depth = len(path.relative_to(REPORTING).parts)
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    outside: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            outside.update(a.name for a in node.names if not _allowed(a.name))
        elif isinstance(node, ast.ImportFrom) and node.level:
            if node.level > depth:
                outside.add("." * node.level + (node.module or ""))
        elif isinstance(node, ast.ImportFrom) and node.module:
            # ``from asago_orch import reporting`` names the module in an alias.
            for alias in node.names:
                if not (
                    _allowed(node.module) or _allowed(f"{node.module}.{alias.name}")
                ):
                    outside.add(f"{node.module}.{alias.name}")
    return outside


def test_the_reporting_module_imports_only_the_stdlib_yaml_the_kit_and_itself() -> None:
    files = sorted(REPORTING.rglob("*.py"))
    assert files, "the reporting package has no modules"

    outside = {
        f"{path.relative_to(REPORTING)}: {module}"
        for path in files
        for module in _imports_outside_the_boundary(path)
    }

    assert not outside


def test_the_run_identity_reader_imports_only_the_stdlib() -> None:
    path = REPORTING.parent / "run_identity.py"
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    modules = {
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    } | {
        node.module
        for node in ast.walk(tree)
        if isinstance(node, ast.ImportFrom) and node.module
    }

    assert all(
        module.split(".")[0] in sys.stdlib_module_names | {"__future__"}
        for module in modules
    ), modules
