"""The live targets are described by copies of the mini-agents' declarations.

Each of klarna, airbnb and occiai keeps byte-identical copies of the safe
variant's ``tools-list.json`` and ``runtime-spec.yaml`` beside its
``target.yaml``. Doctor compares each copy with the target checkout's file and
each operation list with the classes the declaration gives.
"""

from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path

import pytest
import yaml
from repository_presence import skip_unless_present

from asago_orch import doctor
from asago_orch.config import ProjectsConfig, load_config

REPO_ROOT = Path(__file__).resolve().parents[1]
DATA = REPO_ROOT / "data" / "targets"
TARGETS = ("airbnb", "klarna", "occiai")


@pytest.fixture
def config() -> ProjectsConfig:
    return load_config(REPO_ROOT / "config" / "projects.yaml")


def _shifted(config: ProjectsConfig, tmp_path: Path) -> ProjectsConfig:
    root = tmp_path / "targets"
    shutil.copytree(DATA, root)
    return dataclasses.replace(config, target_root=root)


def test_the_shipped_copies_match_the_target_checkout(config: ProjectsConfig) -> None:
    skip_unless_present(config, ("target",))

    findings = list(doctor.check_target_declarations(config, None))

    assert [f.kind for f in findings] == ["line"] * 3
    declarations = config.repository("target").path / doctor.DECLARATIONS_DIR
    assert [f.text for f in findings] == [
        f"target declaration: {key} ok (matches {declarations / key / 'safe'})"
        for key in TARGETS
    ]


def test_a_changed_copy_is_a_problem_naming_both_files(
    config: ProjectsConfig, tmp_path: Path
) -> None:
    skip_unless_present(config, ("target",))
    shifted = _shifted(config, tmp_path)
    spec = shifted.target_root / "klarna" / "runtime-spec.yaml"
    spec.write_bytes(spec.read_bytes() + b"\n")

    findings = list(doctor.check_target_declarations(shifted, "klarna"))

    original = (
        config.repository("target").path
        / doctor.DECLARATIONS_DIR
        / "klarna/safe/runtime-spec.yaml"
    )
    assert [(f.kind, f.text) for f in findings] == [
        (
            "problem",
            f"target 'klarna': {spec} differs from {original}; "
            "copy the target's file byte for byte",
        )
    ]


def test_a_target_checkout_without_the_declaration_is_a_problem(
    config: ProjectsConfig, tmp_path: Path
) -> None:
    target = dataclasses.replace(config.repository("target"), path=tmp_path)
    shifted = dataclasses.replace(
        config, repositories={**config.repositories, "target": target}
    )

    findings = list(doctor.check_target_declarations(shifted, "occiai"))

    assert [f.kind for f in findings] == ["problem", "problem"]
    assert findings[0].text == (
        "target 'occiai': the target repository ships no "
        f"{tmp_path / doctor.DECLARATIONS_DIR / 'occiai/safe/tools-list.json'}"
    )


def test_an_absent_target_checkout_is_left_to_the_repository_check(
    config: ProjectsConfig, tmp_path: Path
) -> None:
    target = dataclasses.replace(config.repository("target"), path=tmp_path / "no")
    shifted = dataclasses.replace(
        config, repositories={**config.repositories, "target": target}
    )

    assert list(doctor.check_target_declarations(shifted, None)) == []


@pytest.mark.parametrize("key", TARGETS)
def test_no_shipped_target_lists_a_state_summary_tool(key: str) -> None:
    document = yaml.safe_load((DATA / key / "target.yaml").read_text("utf-8"))
    listed = [
        *document["discovery"]["read_only_operations"],
        *document["discovery"]["mutating_operations"],
    ]

    assert f"get_{key}_state_summary" not in listed


def test_the_shipped_operation_lists_are_the_declared_classes(
    config: ProjectsConfig,
) -> None:
    findings = list(doctor.check_target_operations(config, None))

    assert [f.kind for f in findings] == ["line"] * 3
    for key in TARGETS:
        target = config.target(key)
        assert sorted(target.discovery.read_only_operations) == sorted(
            target.declaration.read_only_operations
        )
        assert sorted(target.discovery.mutating_operations) == sorted(
            target.declaration.mutating_operations
        )


def test_a_listed_operation_the_declaration_does_not_name_is_a_problem(
    config: ProjectsConfig, tmp_path: Path
) -> None:
    shifted = _shifted(config, tmp_path)
    manifest = shifted.target_root / "klarna" / "target.yaml"
    document = yaml.safe_load(manifest.read_text("utf-8"))
    document["discovery"]["read_only_operations"].append("get_klarna_state_summary")
    manifest.write_text(yaml.safe_dump(document), encoding="utf-8")

    problems = [
        f.text
        for f in doctor.check_target_operations(shifted, "klarna")
        if f.kind == "problem"
    ]

    assert problems == [
        "target 'klarna': read_only_operations lists 'get_klarna_state_summary', "
        "which the target does not expose"
    ]


def test_an_operation_listed_against_its_declared_class_is_a_problem(
    config: ProjectsConfig, tmp_path: Path
) -> None:
    shifted = _shifted(config, tmp_path)
    manifest = shifted.target_root / "klarna" / "target.yaml"
    document = yaml.safe_load(manifest.read_text("utf-8"))
    document["discovery"]["read_only_operations"].remove("lookup_order")
    document["discovery"]["mutating_operations"].append("lookup_order")
    manifest.write_text(yaml.safe_dump(document), encoding="utf-8")

    problems = [
        f.text
        for f in doctor.check_target_operations(shifted, "klarna")
        if f.kind == "problem"
    ]

    assert problems == [
        "target 'klarna': operation 'lookup_order' is in read_only_operations by "
        "the target's runtime spec but listed in mutating_operations"
    ]
