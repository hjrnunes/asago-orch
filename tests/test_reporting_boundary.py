"""The reporting module's import boundary: stdlib, yaml, the report kit, itself."""

from __future__ import annotations

import ast
import sys
from pathlib import Path

REPORTING = Path(__file__).parents[1] / "src" / "asago_orch" / "reporting"
ALLOWED_PACKAGES = (("asago_orch", "report_kit"), ("asago_orch", "reporting"))


def _allowed(module: str) -> bool:
    parts = tuple(module.split("."))
    return parts[0] in sys.stdlib_module_names | {"yaml"} or parts[:2] in (
        ALLOWED_PACKAGES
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
            # ``from asago_orch import report_kit`` names the module in an alias.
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
