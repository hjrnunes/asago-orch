"""Orch reads artifact packages through the shared loader.

``qualification/package_loader.py`` names the loader in ``asago_package`` as
orch's accessor. These tests pin what orch needs from the shared reader: a
package loads with its typed manifest and verified member bytes, a package the
consumer's own writer produces reads back identically, a tampered member and a
retired schema version are refused, and no runtime module imports the
consumer's authoring application. The consumer-written pair runs the shared
member's writer, which orch depends on directly, so it needs no consumer
checkout beside this one and never skips.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from artifact_package_builder import V4, V5, V5_AUTHORING, write_artifact_package

from asago_orch.qualification.package_loader import (
    ArtifactPackageError,
    load_artifact_package,
    reopen_package,
)

ORCH_ROOT = Path(__file__).resolve().parents[2]
_MEMBERS = {
    "plan.json": b'{"runtime_contract":{"setup_permissions":[]}}\n',
    "stimulus.json": b'{"user_text":"hello"}\n',
    "setup.json": b"[]\n",
    "bindings.json": b"[]\n",
    "prerequisites.json": b"[]\n",
    "tool_call_condition.json": b'{\n  "comparisons": []\n}\n',
    "inputs.json": b'{"runtime_contract":{},"inventory":{}}\n',
}
# Members only a v4 package may hold, one of each retired kind.
_RETIRED = {
    "source-hashes.json": b"{}\n",
    "authoring/ledger.json": b"[]\n",
    "authoring/reviews.json": b"[]\n",
    "authoring/transformations.json": b"[]\n",
    "authoring/01-call1.prompt": b"prompt\n",
    "authoring/09-plan_review.raw": b"raw\n",
    "authoring/100-artifact_review.json": b"{}\n",
}


def _write_package(root: Path, *, tamper: bool = False) -> Path:
    write_artifact_package(root, _MEMBERS, authoring=V5_AUTHORING)
    if tamper:
        (root / "tool_call_condition.json").write_bytes(b"changed")
    return root


def test_loader_verifies_all_members_before_exposing_content(tmp_path: Path) -> None:
    package = load_artifact_package(_write_package(tmp_path / "package"))

    assert package.manifest.package_id == "pkg-1"
    assert package.json_member("tool_call_condition.json") == {"comparisons": []}

    with pytest.raises(ArtifactPackageError, match="digest mismatch"):
        load_artifact_package(_write_package(tmp_path / "tampered", tamper=True))


def _consumer_written(root: Path) -> Path:
    """Write a package of ``_MEMBERS`` with the consumer's own writer.

    The consumer's writer is the shared ``asago-package`` member's
    ``package_io`` (the app re-exports it), and orch depends on that member
    directly, so the pair needs no consumer checkout beside this one: it runs
    the same code the consumer's authoring calls.
    """

    from asago_package.package_io import build_package, write_package

    package = build_package(
        package_id="pkg-1",
        scenario_id="SCN-1",
        input_kind="scenario-handoff-v6",
        source_digests={"input": "a" * 64},
        members=_MEMBERS,
        authoring=V5_AUTHORING,
    )
    return write_package(root, package)


def test_loader_admits_the_package_the_consumer_writes(tmp_path: Path) -> None:
    from asago_package.package_io import PACKAGE_SCHEMA_VERSION

    root = _consumer_written(tmp_path / "package")

    package = load_artifact_package(root)

    assert package.schema_version == PACKAGE_SCHEMA_VERSION
    assert package.root == root.resolve()
    manifest = json.loads((root / "manifest.json").read_text())
    assert package.manifest.to_dict() == manifest
    assert package.members == _MEMBERS


def test_loader_admits_a_v5_package_the_consumer_writes(tmp_path: Path) -> None:
    from asago_package.package_io import PACKAGE_SCHEMA_VERSION

    if PACKAGE_SCHEMA_VERSION != V5:
        pytest.skip(f"the consumer writes {PACKAGE_SCHEMA_VERSION}, not {V5}")
    root = _consumer_written(tmp_path / "package")

    package = load_artifact_package(root)

    assert package.schema_version == V5
    assert package.manifest.authoring == V5_AUTHORING
    assert package.manifest.to_dict()["creation_model"] == {}
    assert package.members == _MEMBERS


def test_loader_refuses_a_consumer_written_package_tampered_after_publication(
    tmp_path: Path,
) -> None:
    root = _consumer_written(tmp_path / "package")
    stimulus = root / "stimulus.json"
    stimulus.write_bytes(stimulus.read_bytes().replace(b"hello", b"goodbye"))

    with pytest.raises(
        ArtifactPackageError,
        match="^digest mismatch for package member: stimulus.json$",
    ):
        load_artifact_package(root)


def test_loader_refuses_a_v4_package_naming_the_version(tmp_path: Path) -> None:
    root = tmp_path / "package"
    write_artifact_package(root, _MEMBERS | _RETIRED, schema_version=V4)

    with pytest.raises(
        ArtifactPackageError,
        match="^unsupported artifact package schema version: artifact-package-v4$",
    ):
        load_artifact_package(root)


def _in_memory_package():
    """Build an unpublished package, as the consumer's writer does before writing."""

    from asago_package import build_package

    return build_package(
        package_id="pkg-1",
        scenario_id="SCN-1",
        input_kind="scenario-handoff-v6",
        source_digests={"input": "a" * 64},
        members=_MEMBERS,
        authoring=V5_AUTHORING,
    )


def test_reopen_package_loads_a_path_through_the_shared_loader(tmp_path: Path) -> None:
    root = _write_package(tmp_path / "package")

    reopened = reopen_package(root)

    assert reopened is not None
    assert reopened.root == root.resolve()
    assert reopened.members == _MEMBERS


def test_reopen_package_returns_the_package_its_root_still_holds(
    tmp_path: Path,
) -> None:
    package = load_artifact_package(_write_package(tmp_path / "package"))

    reopened = reopen_package(package)

    assert reopened is not None
    assert reopened.digest == package.digest
    assert reopened.members == package.members


def test_reopen_package_refuses_an_unpublished_package_with_no_root() -> None:
    # The writer's in-memory value never passed the layout and member checks,
    # and it has no root to reload, so execution refuses it.
    with pytest.raises(
        ArtifactPackageError,
        match="^an unpublished package has no root; write it before execution$",
    ):
        reopen_package(_in_memory_package())


def test_reopen_package_returns_none_when_the_package_changed_after_it_was_read(
    tmp_path: Path,
) -> None:
    package = load_artifact_package(_write_package(tmp_path / "package"))
    package.members["stimulus.json"] = b'{"user_text":"changed in memory"}\n'

    assert reopen_package(package) is None


def test_frozen_runtime_sources_do_not_import_consumer_authoring() -> None:
    runtime_files = [
        "package_loader.py",
        "request_ledger.py",
        "evidence_adapter.py",
        "safe_lifecycle.py",
        "frozen_runtime.py",
        "preparation.py",
        "oracle.py",
        "stimulus.py",
        "judge_transport.py",
        "model_limits.py",
        "mcp_child.py",
        "child_protocol.py",
        "probe_judge.py",
    ]
    forbidden = re.compile(r"asago_artifact_generator|(?:from|import)\s+\S*authoring")
    for name in runtime_files:
        source = (ORCH_ROOT / "src" / "asago_orch" / "qualification" / name).read_text()
        assert not forbidden.search(source), name


def test_the_probe_and_the_preparation_script_load_no_consumer_authoring() -> None:
    # Both run in the consumer's interpreter and read its package contract
    # code (binding rules, preparation), never its authoring.
    forbidden = re.compile(r"asago_artifact_generator\.authoring|import\s+\S*authoring")
    for name in ("oracle_test_detector.py", "consumer_prepare.py"):
        source = (ORCH_ROOT / "src" / "asago_orch" / "qualification" / name).read_text()
        assert not forbidden.search(source), name
