"""Ratchet that guards the move of Garak out of orch's shared code.

``ALLOWED`` lists the modules that may still import a Garak module. It shrinks
with each task of the migration and is not the acceptance check for tool
neutrality: that is the fake third tool of plan 3.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

SOURCE_ROOT = Path(__file__).resolve().parents[1] / "src" / "asago_orch"
GARAK_MODULES = {"garak_child", "garak_entry"}
ALLOWED = {
    "qualification/garak_entry.py",
    "qualification/probe_detector.py",
    "score/probes.py",
    "qualification/run_fresh_package_live.py",
    "qualification/midojo_entry.py",
}
NEUTRAL_MODULES = ("stimulus", "judge_transport", "model_limits")


def _package_parts(path: Path) -> list[str]:
    relative = path.relative_to(SOURCE_ROOT.parent).with_suffix("")
    parts = list(relative.parts)
    return parts if path.name == "__init__.py" else parts[:-1]


def _imported_modules(path: Path) -> set[str]:
    """Return every dotted module name a file imports, relative ones resolved."""

    modules: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            base = _package_parts(path)
            if node.level:
                base = base[: len(base) - (node.level - 1)]
                base += node.module.split(".") if node.module else []
            else:
                base = node.module.split(".") if node.module else []
            module = ".".join(base)
            modules.add(module)
            modules.update(f"{module}.{alias.name}" for alias in node.names)
    return modules


def test_only_tool_integration_imports_garak_modules() -> None:
    importers = {
        path.relative_to(SOURCE_ROOT).as_posix()
        for path in SOURCE_ROOT.rglob("*.py")
        if any(
            module.rsplit(".", 1)[-1] in GARAK_MODULES - {path.stem}
            for module in _imported_modules(path)
        )
    }

    assert importers == ALLOWED


def test_neutral_modules_import_only_the_standard_library() -> None:
    allowed = set(sys.stdlib_module_names) | {"asago_orch"}
    for name in NEUTRAL_MODULES:
        path = SOURCE_ROOT / "qualification" / f"{name}.py"
        tree = ast.parse(path.read_text(encoding="utf-8"))
        for node in tree.body:
            if isinstance(node, ast.Import):
                roots = {alias.name.split(".")[0] for alias in node.names}
            elif isinstance(node, ast.ImportFrom):
                roots = {
                    "asago_orch" if node.level else (node.module or "").split(".")[0]
                }
            else:
                continue
            assert roots <= allowed, (name, roots - allowed)


def test_only_the_layout_module_names_the_legacy_tool() -> None:
    namers = set()
    for path in SOURCE_ROOT.rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            names = {
                node.id if isinstance(node, ast.Name) else None,
                node.attr if isinstance(node, ast.Attribute) else None,
                node.name if isinstance(node, ast.alias) else None,
            }
            if "LEGACY_TOOL" in names:
                namers.add(path.relative_to(SOURCE_ROOT).as_posix())

    assert namers == {"run/execute_layout.py"}
