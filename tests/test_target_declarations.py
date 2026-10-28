"""The live targets are described by the mini-agents' own declaration files.

Every shipped safe and unsafe target names, in ``declarations``, the directory of
its variant's ``tools-list.json`` and ``runtime-spec.yaml`` in the configured
target checkout; orch keeps no copy. Doctor compares each operation list with
the classes the declaration gives.
"""

from __future__ import annotations

import dataclasses
import shutil
from pathlib import Path

import pytest
import yaml
from repository_presence import skip_unless_present

from asago_orch import doctor
from asago_orch.config import ConfigError, ProjectsConfig, load_config

REPO_ROOT = Path(__file__).resolve().parents[1]
DATA = REPO_ROOT / "data" / "targets"
TARGETS = (
    ("airbnb", "airbnb", "safe"),
    ("airbnb-unsafe", "airbnb", "unsafe"),
    ("klarna", "klarna", "safe"),
    ("klarna-unsafe", "klarna", "unsafe"),
    ("occiai", "occiai", "safe"),
    ("occiai-unsafe", "occiai", "unsafe"),
)


@pytest.fixture
def config() -> ProjectsConfig:
    return load_config(REPO_ROOT / "config" / "projects.yaml")


def _shifted(config: ProjectsConfig, tmp_path: Path) -> ProjectsConfig:
    root = tmp_path / "targets"
    shutil.copytree(DATA, root)
    return dataclasses.replace(config, target_root=root)


@pytest.mark.parametrize(("key", "domain", "variant"), TARGETS)
def test_a_shipped_target_reads_the_target_checkout_s_own_files(
    config: ProjectsConfig, key: str, domain: str, variant: str
) -> None:
    skip_unless_present(config, ("target",))
    target = config.target(key)
    directory = (
        config.repository("target").path
        / "src"
        / "mini_agents"
        / "declarations"
        / domain
        / variant
    ).resolve()

    assert target.declarations_repository == "target"
    assert target.declaration_files == (
        directory / "tools-list.json",
        directory / "runtime-spec.yaml",
    )
    assert not (DATA / key / "tools-list.json").exists()
    assert not (DATA / key / "runtime-spec.yaml").exists()


def test_declarations_follow_the_target_checkout_override(
    config: ProjectsConfig, tmp_path: Path
) -> None:
    skip_unless_present(config, ("target",))
    checkout = tmp_path / "other-checkout"
    shutil.copytree(
        config.repository("target").path / "src" / "mini_agents" / "declarations",
        checkout / "src" / "mini_agents" / "declarations",
    )
    moved = dataclasses.replace(
        config,
        repositories={
            **config.repositories,
            "target": dataclasses.replace(config.repository("target"), path=checkout),
        },
    )

    target = moved.target("klarna")

    assert target.declaration.tools_list.is_relative_to(checkout)


def _declarations_document(tmp_path: Path, declarations: object) -> Path:
    root = tmp_path / "targets"
    shutil.copytree(DATA, root)
    manifest = root / "klarna" / "target.yaml"
    document = yaml.safe_load(manifest.read_text("utf-8"))
    document["declarations"] = declarations
    manifest.write_text(yaml.safe_dump(document), encoding="utf-8")
    return root


@pytest.mark.parametrize(
    ("declarations", "message"),
    [
        ({"repository": "target"}, "missing required key 'declarations.path'"),
        ({"path": "x"}, "missing required key 'declarations.repository'"),
        ({"repository": "nowhere", "path": "x"}, "'nowhere' is not a configured"),
        ({"repository": "target", "path": "/abs"}, "must be a relative path"),
        ({"repository": "target", "path": "../up"}, "must be a relative path"),
        (
            {"repository": "target", "path": "src/missing"},
            "declarations directory is missing",
        ),
        ({"repository": "target", "path": "x", "copy": True}, "unknown key 'copy'"),
    ],
)
def test_unusable_declarations_are_refused(
    config: ProjectsConfig, tmp_path: Path, declarations: object, message: str
) -> None:
    root = _declarations_document(tmp_path, declarations)

    with pytest.raises(ConfigError, match=message):
        dataclasses.replace(config, target_root=root).target("klarna")


def test_a_declarations_symlink_cannot_leave_the_repository(
    config: ProjectsConfig, tmp_path: Path
) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    outside = tmp_path / "outside"
    outside.mkdir()
    (checkout / "escape").symlink_to(outside, target_is_directory=True)
    repositories = {
        **config.repositories,
        "target": dataclasses.replace(config.repository("target"), path=checkout),
    }
    root = _declarations_document(
        tmp_path / "manifest", {"repository": "target", "path": "escape"}
    )

    with pytest.raises(ConfigError, match="must resolve inside the target repository"):
        dataclasses.replace(config, target_root=root, repositories=repositories).target(
            "klarna"
        )


@pytest.mark.parametrize(("key", "domain", "_variant"), TARGETS)
def test_no_shipped_target_lists_a_state_summary_tool(
    key: str, domain: str, _variant: str
) -> None:
    document = yaml.safe_load((DATA / key / "target.yaml").read_text("utf-8"))
    listed = [
        *document["discovery"]["read_only_operations"],
        *document["discovery"]["mutating_operations"],
    ]

    assert f"get_{domain}_state_summary" not in listed


@pytest.mark.parametrize(("key", "_domain", "variant"), TARGETS)
def test_each_variant_is_started_only_by_its_endpoint(
    config: ProjectsConfig, key: str, _domain: str, variant: str
) -> None:
    target = config.target(key)
    assert target.endpoint is not None

    assert ("--unsafe" in target.endpoint.start) is (variant == "unsafe")
    assert target.endpoint.start_stage == {"discover": ("--state-summary",)}
    assert target.endpoint.unset_env == ("MINI_AGENTS_STATE_SUMMARY",)


@pytest.mark.parametrize(("key", "domain", "_variant"), TARGETS)
def test_each_variant_names_its_state_summary_discover_only(
    config: ProjectsConfig, key: str, domain: str, _variant: str
) -> None:
    target = config.target(key)
    assert target.endpoint is not None

    assert target.endpoint.discover_only_tools == (f"get_{domain}_state_summary",)
    assert f"get_{domain}_state_summary" not in target.declaration.tools


def test_the_shipped_operation_lists_are_the_declared_classes(
    config: ProjectsConfig,
) -> None:
    findings = list(doctor.check_target_operations(config, None))

    assert [f.kind for f in findings] == ["line"] * len(TARGETS)
    for key, _domain, _variant in TARGETS:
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
