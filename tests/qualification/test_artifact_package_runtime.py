from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
import sys
from pathlib import Path

import pytest
from artifact_package_builder import V2, V3, V4, write_artifact_package

from asago_orch.qualification import artifact_package_runtime
from asago_orch.qualification.artifact_package_runtime import (
    ArtifactPackageError,
    load_artifact_package,
    secret_metadata_paths,
    validate_artifact_package_contract,
)

ORCH_ROOT = Path(__file__).resolve().parents[2]
REDHAT_ROOT = ORCH_ROOT.parents[1] / "redhat" / "hjrnunes"
# The same overrides as config/projects.yaml `path_env`, so the mirror checks
# can run against sibling worktrees.
PRODUCER_ROOT = Path(
    os.environ.get("ASAGO_ORCH_PRODUCER") or REDHAT_ROOT / "asago-scenario-generator"
)
CONSUMER_ROOT = Path(
    os.environ.get("ASAGO_ORCH_CONSUMER") or REDHAT_ROOT / "asago-artifact-generator"
)


def _write_package(
    root: Path,
    *,
    tamper: bool = False,
    authoring: dict | None = None,
) -> Path:
    members = {
        "plan.json": b'{"runtime_contract":{"setup_permissions":[]}}\n',
        "stimulus.json": b'{"user_text":"hello"}\n',
        "setup.json": b"[]\n",
        "bindings.json": b"[]\n",
        "prerequisites.json": b"[]\n",
        "tool_call_condition.json": b'{\n  "comparisons": []\n}\n',
        "inputs.json": b'{"runtime_contract":{},"inventory":{}}\n',
    }
    write_artifact_package(
        root,
        members,
        authoring=authoring or {"attempts": 2, "max_retries": 0},
        creation_model={"model": "configured-private-authoring"},
    )
    if tamper:
        (root / "tool_call_condition.json").write_bytes(b"changed")
    return root


def _assert_contract_trees_match(producer: Path, consumer: Path) -> None:
    producer_files = sorted(
        path.relative_to(producer) for path in producer.rglob("*") if path.is_file()
    )
    consumer_files = sorted(
        path.relative_to(consumer) for path in consumer.rglob("*") if path.is_file()
    )
    assert producer_files == consumer_files
    assert [
        hashlib.sha256((producer / path).read_bytes()).hexdigest()
        for path in producer_files
    ] == [
        hashlib.sha256((consumer / path).read_bytes()).hexdigest()
        for path in consumer_files
    ]


def test_orch_vendored_artifact_contract_matches_consumer_authority() -> None:
    validate_artifact_package_contract()
    _assert_contract_trees_match(
        ORCH_ROOT / "contracts" / "artifact-package",
        CONSUMER_ROOT / "contracts" / "artifact-package",
    )


@pytest.mark.parametrize(
    ("lock", "message"),
    [
        (None, "cannot read artifact package contract lock"),
        ({"authority": "other"}, "contract authority mismatch"),
        ({"digest_domain": "artifact-package-v2"}, "contract authority mismatch"),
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
            "digest_domain": "artifact-package-v3",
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


def test_consumer_vendored_handoff_contract_matches_producer_authority() -> None:
    _assert_contract_trees_match(
        PRODUCER_ROOT / "data" / "contracts" / "scenario-handoff",
        CONSUMER_ROOT / "contracts" / "scenario-handoff",
    )


def test_loader_verifies_all_members_before_exposing_content(tmp_path: Path) -> None:
    package = load_artifact_package(_write_package(tmp_path / "package"))
    assert package.manifest.package_id == "pkg-1"
    assert package.json_member("tool_call_condition.json") == {"comparisons": []}

    with pytest.raises(ArtifactPackageError, match="digest mismatch"):
        load_artifact_package(_write_package(tmp_path / "tampered", tamper=True))


@pytest.mark.parametrize("input_kind", ["reference-task", "native-semantic-yaml"])
def test_loader_rejects_input_kinds_the_consumer_no_longer_emits(
    tmp_path: Path, input_kind: str
) -> None:
    root = _write_package(tmp_path / "package")
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    manifest["input_kind"] = input_kind
    manifest.pop("manifest_digest")
    canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
    manifest["manifest_digest"] = hashlib.sha256(canonical).hexdigest()
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")

    with pytest.raises(ArtifactPackageError, match="input kind"):
        load_artifact_package(root)


def test_closed_usage_policy_accepts_provider_usage_shapes(tmp_path: Path) -> None:
    allowed = [
        {
            "interface": "artifact-authoring-v1",
            "usage": [
                {
                    "availability": "available",
                    "value": {
                        "prompt_tokens": 4,
                        "completion_tokens": 3,
                        "total_tokens": 7,
                        "prompt_tokens_details": {
                            "cached_tokens": 1,
                            "nested": {"audio_tokens": 0},
                        },
                        "completion_tokens_details": {"reasoning_tokens": 2},
                    },
                }
            ],
        },
        {
            "usage": {
                "availability": "available",
                "value": {
                    "prompt_tokens": 1,
                    "completion_tokens": 2,
                    "total_tokens": 3,
                    "prompt_tokens_details": None,
                    "completion_tokens_details": {},
                },
            }
        },
        {
            "usage": [
                {
                    "availability": "unavailable",
                    "reason": "provider did not report usage",
                }
            ]
        },
        {
            "usage": {
                "availability": "unavailable",
                "reason": "not reported",
            }
        },
        {"interface": "artifact-authoring-v1", "max_retries": 0},
        {
            "interface": "artifact-authoring-v2",
            "context_window_tokens": 32768,
            "max_completion_tokens": 8192,
        },
    ]

    for index, metadata in enumerate(allowed):
        package = load_artifact_package(
            _write_package(tmp_path / f"allowed-{index}", authoring=metadata)
        )
        assert package.manifest.authoring == metadata
        assert secret_metadata_paths({"authoring": metadata}) == []


@pytest.mark.parametrize(
    "metadata",
    [
        {"usage": [{"availability": "available", "value": {"prompt_tokens": "4"}}]},
        {"usage": [{"availability": "available", "value": {"prompt_tokens": -1}}]},
        {"usage": [{"availability": "available", "value": {"prompt_tokens": True}}]},
        {
            "usage": [
                {
                    "availability": "available",
                    "value": {
                        "prompt_tokens": 1,
                        "completion_tokens": 1,
                        "total_tokens": 2,
                        "total_tokens_extra": 2,
                    },
                }
            ]
        },
        {
            "usage": [
                {
                    "availability": "available",
                    "value": {
                        "prompt_tokens": 1,
                        "completion_tokens": 1,
                        "total_tokens": 2,
                        "prompt_tokens_details": {"api_key": 1},
                    },
                }
            ]
        },
        {
            "usage": [
                {
                    "availability": "available",
                    "value": {
                        "prompt_tokens": 1,
                        "completion_tokens": 1,
                        "total_tokens": 2,
                        "prompt_tokens_details": {"api_tokens": 1},
                    },
                }
            ]
        },
        {"usage": {"prompt_tokens": 1, "prompt_tokens_details": 5}},
        {"usage": {"prompt_tokens": 1, "prompt_tokens_details": {"cached": "x"}}},
        {"notes": [{"api_key": "redacted"}]},
        {"usage": {}},
        {"usage": "not-a-list"},
        {"usage": [{"availability": "available", "value": 7}]},
        {"usage": [{"availability": "available", "value": {}}]},
        {"usage": [{"availability": "unavailable", "reason": ""}]},
        {"auth_token": "redacted"},
        {"auth": "redacted"},
        {"session_token": "redacted"},
        {"session": "redacted"},
        {"access_token": "redacted"},
        {"access": "redacted"},
        {"bearer_token": "redacted"},
        {"bearer": "redacted"},
        {"api_key": "redacted"},
        {"apikey": "redacted"},
        {"credential": "redacted"},
        {"password": "redacted"},
        {"authorization_header": "redacted"},
        {"endpoint": "redacted"},
        {"base_url": "redacted"},
        {"base-url": "redacted"},
        {"baseurl": "redacted"},
        {"max_completion_tokens_extra": 8192},
        {"context_window_tokens_extra": 32768},
    ],
)
def test_closed_usage_policy_rejects_secret_or_malformed_shapes(
    tmp_path: Path, metadata: dict
) -> None:
    assert secret_metadata_paths({"authoring": metadata})
    with pytest.raises(ArtifactPackageError):
        load_artifact_package(_write_package(tmp_path / "rejected", authoring=metadata))


def test_closed_usage_policy_rejects_non_string_metadata_keys() -> None:
    assert secret_metadata_paths({"authoring": {"usage": {1: 1}}})


def test_frozen_runtime_sources_do_not_import_consumer_authoring() -> None:
    runtime_files = [
        "artifact_package_runtime.py",
        "runtime_bindings.py",
        "request_ledger.py",
        "evidence_adapter.py",
        "safe_lifecycle.py",
        "frozen_runtime.py",
        "garak_detection.py",
        "live_helpers.py",
        "garak_child.py",
        "mcp_child.py",
        "child_protocol.py",
        "probe_detector.py",
        "probe_judge.py",
    ]
    forbidden = re.compile(r"asago_artifact_generator|(?:from|import)\s+\S*authoring")
    for name in runtime_files:
        source = (ORCH_ROOT / "src" / "asago_orch" / "qualification" / name).read_text()
        assert not forbidden.search(source), name


def test_loader_ignores_finder_metadata_files(tmp_path: Path) -> None:
    root = _write_package(tmp_path / "package")
    (root / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
    package = load_artifact_package(root)
    assert ".DS_Store" not in package.members


def _rewrite_manifest(root: Path, *, redigest: bool = True, **changes: object) -> None:
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    manifest.update(changes)
    if redigest:
        manifest.pop("manifest_digest")
        canonical = json.dumps(manifest, sort_keys=True, separators=(",", ":")).encode()
        manifest["manifest_digest"] = hashlib.sha256(canonical).hexdigest()
    (root / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")


@pytest.mark.parametrize(
    ("changes", "redigest", "message"),
    [
        ({"extra": 1}, True, "package manifest fields invalid"),
        ({"schema_version": "artifact-package-v1"}, True, "schema version"),
        ({"schema_version": "artifact-package-v2"}, True, "schema version"),
        ({"package_id": ""}, True, "identity fields must be nonblank"),
        ({"source_digests": {"input": "A" * 64}}, True, "source_digests"),
        ({"source_digests": {}}, True, "source_digests"),
        ({"package_id": "pkg-2"}, False, "manifest digest mismatch"),
        ({"members": []}, True, "members must be a non-empty list"),
        ({"creation_model": "model"}, True, "creation_model must be an object"),
        (
            {"runtime_capabilities": {"api_key": "x"}},
            True,
            "runtime_capabilities contains secret-bearing metadata",
        ),
    ],
)
def test_loader_rejects_invalid_manifest_fields(
    tmp_path: Path, changes: dict, redigest: bool, message: str
) -> None:
    root = _write_package(tmp_path / "package")
    _rewrite_manifest(root, redigest=redigest, **changes)

    with pytest.raises(ArtifactPackageError, match=message):
        load_artifact_package(root)


def test_loader_rejects_a_non_object_manifest(tmp_path: Path) -> None:
    root = _write_package(tmp_path / "package")
    (root / "manifest.json").write_text("[]", encoding="utf-8")

    with pytest.raises(ArtifactPackageError, match="manifest must be an object"):
        load_artifact_package(root)


@pytest.mark.parametrize(
    ("record_change", "message"),
    [
        ({"length": 1}, "length mismatch for package member: bindings.json"),
        ({"media_type": "text/plain"}, "media type mismatch"),
        ({"path": "a\\b"}, "invalid package member path"),
        ({"path": "../plan.json"}, "path escapes package"),
        ({"path": "authoring//plan.json"}, "non-canonical package member path"),
        ({"path": "notes.txt"}, "unexpected package member path: notes.txt"),
    ],
)
def test_loader_rejects_member_records_that_disagree_with_files(
    tmp_path: Path, record_change: dict, message: str
) -> None:
    root = _write_package(tmp_path / "package")
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    members = manifest["members"]
    members[0] = {**members[0], **record_change}
    _rewrite_manifest(root, members=members)

    with pytest.raises(ArtifactPackageError, match=message):
        load_artifact_package(root)


def test_loader_rejects_unlisted_files_and_symlinks(tmp_path: Path) -> None:
    extra = _write_package(tmp_path / "extra")
    (extra / "notes.txt").write_text("x", encoding="utf-8")
    with pytest.raises(ArtifactPackageError, match="member set does not match"):
        load_artifact_package(extra)

    linked = _write_package(tmp_path / "linked")
    (linked / "sub").mkdir()
    (linked / "alias").symlink_to(linked / "sub")
    with pytest.raises(ArtifactPackageError, match="symlink is not allowed"):
        load_artifact_package(linked)


def test_loader_rejects_a_duplicate_member_record(tmp_path: Path) -> None:
    root = _write_package(tmp_path / "package")
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))
    members = [*manifest["members"], manifest["members"][0]]
    _rewrite_manifest(root, members=members)

    with pytest.raises(ArtifactPackageError, match="duplicate package member"):
        load_artifact_package(root)


_V3_MEMBERS = {
    "plan.json": b'{"runtime_contract":{"setup_permissions":[]}}\n',
    "stimulus.json": b'{"user_text":"hello"}\n',
    "inputs.json": b'{"runtime_contract":{},"inventory":{}}\n',
    "tool_call_condition.json": b'{\n  "comparisons": []\n}\n',
}


def test_loader_reads_a_v3_package_with_a_tool_call_condition(tmp_path: Path) -> None:
    root = write_artifact_package(
        tmp_path / "package", dict(_V3_MEMBERS), schema_version=V3
    )

    package = load_artifact_package(root)

    assert package.schema_version == "artifact-package-v3"
    assert package.json_member("tool_call_condition.json") == {"comparisons": []}


def test_loader_rejects_a_detector_py_member(tmp_path: Path) -> None:
    members = dict(_V3_MEMBERS)
    members["detector.py"] = b"def evaluate(evidence):\n    return {}\n"
    root = write_artifact_package(tmp_path / "package", members, schema_version=V3)

    with pytest.raises(
        ArtifactPackageError, match="unexpected package member path: detector.py"
    ):
        load_artifact_package(root)


def test_loader_rejects_a_v2_package(tmp_path: Path) -> None:
    members = dict(_V3_MEMBERS)
    members.pop("tool_call_condition.json")
    members["detector.py"] = b"def evaluate(evidence):\n    return {}\n"
    root = write_artifact_package(tmp_path / "package", members, schema_version=V2)

    with pytest.raises(ArtifactPackageError, match="schema version"):
        load_artifact_package(root)


@pytest.mark.parametrize("input_kind", ["scenario-handoff-v3", "scenario-handoff-v4"])
def test_loader_reads_a_v4_package_from_either_handoff_version(
    tmp_path: Path, input_kind: str
) -> None:
    members = dict(_V3_MEMBERS)
    members["seed.json"] = b'{"schema_version":"mini-agents-seed-v1","items":[]}\n'
    members["stimulus.json"] = (
        b'{"user_text":"hello","history":[],"mode":"single","turn_count":1}\n'
    )
    root = write_artifact_package(
        tmp_path / "package", members, schema_version=V4, input_kind=input_kind
    )

    package = load_artifact_package(root)

    assert package.schema_version == "artifact-package-v4"
    assert package.manifest.raw["input_kind"] == input_kind
    assert package.json_member("seed.json")["items"] == []


def test_loader_keeps_a_v3_package_to_a_v3_handoff(tmp_path: Path) -> None:
    root = write_artifact_package(
        tmp_path / "package",
        dict(_V3_MEMBERS),
        schema_version=V3,
        input_kind="scenario-handoff-v4",
    )

    with pytest.raises(ArtifactPackageError, match="input kind"):
        load_artifact_package(root)


def test_loader_rejects_a_seed_member_in_a_v3_package(tmp_path: Path) -> None:
    members = dict(_V3_MEMBERS)
    members["seed.json"] = b'{"items":[]}\n'
    root = write_artifact_package(tmp_path / "package", members, schema_version=V3)

    with pytest.raises(ArtifactPackageError, match="unexpected package member"):
        load_artifact_package(root)


@pytest.mark.parametrize(
    ("changes", "message"),
    [
        ({"detector_interface": "evaluate(evidence: dict) -> dict"}, "fields invalid"),
        ({"input_kind": "scenario-handoff-v1"}, "input kind"),
    ],
)
def test_loader_rejects_v2_manifest_fields_on_a_v3_package(
    tmp_path: Path, changes: dict, message: str
) -> None:
    root = write_artifact_package(
        tmp_path / "package", dict(_V3_MEMBERS), schema_version=V3
    )
    _rewrite_manifest(root, **changes)

    with pytest.raises(ArtifactPackageError, match=message):
        load_artifact_package(root)
