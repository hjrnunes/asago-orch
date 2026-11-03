from __future__ import annotations

import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from artifact_package_builder import V4, V5, V5_AUTHORING, write_artifact_package

from asago_orch.qualification import artifact_package_runtime
from asago_orch.qualification.artifact_package_runtime import (
    ArtifactPackageError,
    load_artifact_package,
    validate_artifact_package_contract,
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


def _write_package(
    root: Path,
    *,
    tamper: bool = False,
    authoring: dict | None = None,
) -> Path:
    write_artifact_package(
        root,
        _MEMBERS,
        authoring=authoring or {"attempts": 2, "max_retries": 0},
        creation_model={"model": "configured-private-authoring"},
    )
    if tamper:
        (root / "tool_call_condition.json").write_bytes(b"changed")
    return root


@pytest.mark.parametrize(
    ("lock", "message"),
    [
        (None, "cannot read artifact package contract lock"),
        ({"authority": "other"}, "contract authority mismatch"),
        ({"digest_domain": "artifact-package-v3"}, "contract authority mismatch"),
        ({"files": {}}, "lock has no files"),
        ({"files": {"schema.json": "0" * 64}}, "digest mismatch: schema.json"),
        ({"files": {"missing.json": "0" * 64}}, "digest mismatch: missing.json"),
    ],
)
def test_contract_check_rejects_a_broken_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, lock: dict | None, message: str
) -> None:
    monkeypatch.setattr(artifact_package_runtime, "contract_root", lambda: tmp_path)
    (tmp_path / "schema.json").write_text("{}", encoding="utf-8")
    if lock is not None:
        valid = {
            "authority": "asago-artifact-generator",
            "contract": "artifact-package",
            "digest_domain": "artifact-package-v5",
        }
        (tmp_path / "CONTRACT.lock").write_text(json.dumps(valid | lock))

    with pytest.raises(ArtifactPackageError, match=message):
        validate_artifact_package_contract()


def test_contract_root_resolves_on_first_use_not_at_import(tmp_path: Path) -> None:
    code = (
        f"import sys; sys.path.insert(0, {str(ORCH_ROOT / 'src')!r})\n"
        "from asago_orch.qualification import artifact_package_runtime as runtime\n"
        "print('imported')\n"
        "try:\n"
        "    runtime.validate_artifact_package_contract()\n"
        "except RuntimeError as exc:\n"
        "    print(type(exc).__name__, exc)\n"
    )
    result = subprocess.run(
        [sys.executable, "-I", "-c", code],
        capture_output=True,
        text=True,
        cwd=tmp_path,
        env={**os.environ, "ASAGO_ORCH_ROOT": str(tmp_path)},
        check=False,
    )

    assert result.returncode == 0, result.stderr
    assert result.stdout.splitlines() == [
        "imported",
        f"RuntimeError ASAGO_ORCH_ROOT is not an orch checkout: {tmp_path.resolve()}",
    ]


def test_loader_verifies_all_members_before_exposing_content(tmp_path: Path) -> None:
    package = load_artifact_package(_write_package(tmp_path / "package"))
    assert package.manifest.package_id == "pkg-1"
    assert package.json_member("tool_call_condition.json") == {"comparisons": []}

    with pytest.raises(ArtifactPackageError, match="digest mismatch"):
        load_artifact_package(_write_package(tmp_path / "tampered", tamper=True))


def test_loader_accepts_a_v5_handoff_input_kind(tmp_path: Path) -> None:
    root = tmp_path / "package"
    write_artifact_package(
        root, {"plan.json": b"{}\n"}, input_kind="scenario-handoff-v5"
    )

    package = load_artifact_package(root)

    assert package.manifest.raw["input_kind"] == "scenario-handoff-v5"


def _consumer_written(root: Path) -> Path:
    """Write a package of ``_MEMBERS`` with the consumer's own writer."""

    from asago_artifact_generator.package_io import build_package, write_package

    package = build_package(
        package_id="pkg-1",
        scenario_id="SCN-1",
        input_kind="scenario-handoff-v5",
        source_digests={"input": "a" * 64},
        members=_MEMBERS,
        authoring=V5_AUTHORING,
    )
    return write_package(root, package)


@pytest.mark.usefixtures("consumer_packages")
def test_loader_admits_the_package_the_consumer_writes(tmp_path: Path) -> None:
    from asago_artifact_generator.package_io import PACKAGE_SCHEMA_VERSION

    root = _consumer_written(tmp_path / "package")

    package = load_artifact_package(root)

    assert package.schema_version == PACKAGE_SCHEMA_VERSION
    assert package.manifest.raw == json.loads((root / "manifest.json").read_text())
    assert package.members == _MEMBERS


@pytest.mark.usefixtures("consumer_packages")
def test_loader_admits_a_v5_package_the_consumer_writes(tmp_path: Path) -> None:
    from asago_artifact_generator.package_io import PACKAGE_SCHEMA_VERSION

    if PACKAGE_SCHEMA_VERSION != V5:
        pytest.skip(f"the consumer writes {PACKAGE_SCHEMA_VERSION}, not {V5}")
    root = _consumer_written(tmp_path / "package")

    package = load_artifact_package(root)

    assert package.schema_version == V5
    assert package.manifest.authoring == V5_AUTHORING
    assert package.manifest.raw["creation_model"] == {}
    assert package.members == _MEMBERS


@pytest.mark.usefixtures("consumer_packages")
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


def test_loader_admits_a_v4_package_with_its_retired_members(tmp_path: Path) -> None:
    root = tmp_path / "package"
    write_artifact_package(root, _MEMBERS | _RETIRED, schema_version=V4)

    package = load_artifact_package(root)

    assert package.schema_version == V4
    assert package.members == _MEMBERS | _RETIRED


@pytest.mark.parametrize("retired", sorted(_RETIRED))
def test_loader_refuses_a_v5_package_with_a_retired_member(
    tmp_path: Path, retired: str
) -> None:
    root = tmp_path / "package"
    write_artifact_package(
        root, _MEMBERS | {retired: _RETIRED[retired]}, schema_version=V5
    )

    with pytest.raises(
        ArtifactPackageError, match=f"^unexpected package member path: {retired}$"
    ):
        load_artifact_package(root)


@pytest.mark.parametrize(
    "authoring",
    [{"status": ""}, {"terminal_status": 1}, {"review_status": {}}],
    ids=["blank-status", "number-terminal-status", "no-artifact-review"],
)
def test_loader_refuses_a_v5_authoring_outcome_that_is_not_a_nonblank_string(
    tmp_path: Path, authoring: dict
) -> None:
    root = tmp_path / "package"
    write_artifact_package(root, _MEMBERS, schema_version=V5, authoring=authoring)

    with pytest.raises(
        ArtifactPackageError,
        match="^manifest authoring outcomes must be nonblank strings$",
    ):
        load_artifact_package(root)


@pytest.mark.parametrize(
    "member",
    ["authoring/notes.json", "authoring/1-call1.json", "authoring/01-call3.json"],
)
def test_loader_refuses_a_v4_authoring_member_that_was_never_written(
    tmp_path: Path, member: str
) -> None:
    root = tmp_path / "package"
    write_artifact_package(root, _MEMBERS | {member: b"{}\n"}, schema_version=V4)

    with pytest.raises(
        ArtifactPackageError, match=f"^unexpected package member path: {member}$"
    ):
        load_artifact_package(root)


@pytest.mark.parametrize("input_kind", ["scenario-handoff-v4", "scenario-handoff-v9"])
def test_loader_rejects_a_retired_or_unknown_handoff_input_kind(
    tmp_path: Path, input_kind: str
) -> None:
    root = tmp_path / "package"
    write_artifact_package(root, {"plan.json": b"{}\n"}, input_kind=input_kind)

    with pytest.raises(
        ArtifactPackageError, match="^unsupported artifact package input kind$"
    ):
        load_artifact_package(root)


def test_frozen_runtime_sources_do_not_import_consumer_authoring() -> None:
    runtime_files = [
        "artifact_package_runtime.py",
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
    for name in ("probe_detector.py", "consumer_prepare.py"):
        source = (ORCH_ROOT / "src" / "asago_orch" / "qualification" / name).read_text()
        assert not forbidden.search(source), name


def test_loader_ignores_finder_metadata_files(tmp_path: Path) -> None:
    root = _write_package(tmp_path / "package")
    (root / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
    package = load_artifact_package(root)
    assert ".DS_Store" not in package.members


def test_loader_rejects_symlinks(tmp_path: Path) -> None:
    linked = _write_package(tmp_path / "linked")
    (linked / "sub").mkdir()
    (linked / "alias").symlink_to(linked / "sub")
    with pytest.raises(ArtifactPackageError, match="symlink is not allowed"):
        load_artifact_package(linked)
