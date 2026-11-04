"""report_kit: orch reads the producer's ``asago-report-kit`` member.

``asago_orch.report_kit`` and its ``CONTRACT.lock`` are gone. The reporting
package imports ``asago_report_kit``, ``config/projects.yaml`` registers no
report-kit contract, and the project declares the member by name with a version
range, keeping only its path in ``[tool.uv.sources]``.
"""

from __future__ import annotations

import tomllib
from pathlib import Path

import asago_report_kit

from asago_orch.config import load_config

ROOT = Path(__file__).resolve().parents[1]
REPORTING = ROOT / "src" / "asago_orch" / "reporting"
MIRROR = ROOT / "src" / "asago_orch" / "report_kit"
MEMBER = ROOT.parent / "asago-scenario-generator" / "packages" / "asago-report-kit"
KIT_FILES = (
    "__init__.py",
    "CONTRACT.lock",
    "catalog.html",
    "kit.css",
    "kit.js",
    "stage-summary-v1.schema.json",
)


def test_the_orchestrator_depends_on_the_member_by_name_with_a_range() -> None:
    project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))
    source = project["tool"]["uv"]["sources"]["asago-report-kit"]

    assert "asago-report-kit>=0.1,<0.2" in project["project"]["dependencies"]
    assert source["editable"] is True
    assert (ROOT / source["path"]).resolve() == MEMBER.resolve()


def test_the_kit_comes_from_the_member() -> None:
    member = MEMBER / "src" / "asago_report_kit"

    assert Path(asago_report_kit.__file__).resolve().parent == member.resolve()
    assert [name for name in KIT_FILES if (MIRROR / name).exists()] == []


def test_the_reporting_package_imports_the_member() -> None:
    offenders: set[str] = set()
    users: set[str] = set()
    for path in sorted(REPORTING.rglob("*.py")):
        text = path.read_text(encoding="utf-8")
        if "asago_orch.report_kit" in text:
            offenders.add(str(path.relative_to(REPORTING)))
        if "asago_report_kit" in text:
            users.add(str(path.relative_to(REPORTING)))

    assert offenders == set()
    assert users


def test_the_config_registers_no_report_kit_contract() -> None:
    config = load_config(ROOT / "config" / "projects.yaml")

    assert "report-kit" not in {contract.id for contract in config.contracts}
