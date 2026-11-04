"""The loader rows the shared artifact-package loader must keep.

``qualification/package_loader.py`` names orch's accessor for the loader, which
lives in ``asago_package``. Each row of the loader-difference table is pinned
here: the return shape, ``.DS_Store`` tolerance, root resolution, the
claim-level members, and the secret-metadata and usage walk. The shared loader
takes the strictest union, so these tests describe the behaviour it keeps.
"""

from __future__ import annotations

import json
import re
from pathlib import Path

import pytest
from artifact_package_builder import V5, write_artifact_package

from asago_orch.qualification.package_loader import (
    ArtifactPackageError,
    load_artifact_package,
    secret_metadata_paths,
)

_MEMBERS = {
    "bindings.json": b"[]\n",
    "inputs.json": b'{"inventory":{},"runtime_contract":{}}\n',
    "plan.json": b'{"runtime_contract":{"setup_permissions":[]}}\n',
    "prerequisites.json": b"[]\n",
    "setup.json": b"[]\n",
    "stimulus.json": b'{"history":[],"user_text":"hello"}\n',
    "tool_call_condition.json": b'{\n  "comparisons": []\n}\n',
}


def test_loader_row_return_shape_is_a_typed_manifest_with_member_bytes(
    tmp_path: Path,
) -> None:
    # The union returns the consumer's typed PackageManifest plus the verified
    # member bytes, with orch's JSON accessor. A dict would pass attribute
    # checks only by accident, so the manifest is checked for attribute access.
    members = {**_MEMBERS, "explanation.json": b"not json\n"}
    root = write_artifact_package(
        tmp_path / "package",
        members,
        package_id="pkg-7",
        scenario_id="SCN-7",
    )
    manifest = json.loads((root / "manifest.json").read_text(encoding="utf-8"))

    package = load_artifact_package(root)

    assert not isinstance(package.manifest, dict)
    assert package.manifest.package_id == manifest["package_id"] == "pkg-7"
    assert package.manifest.scenario_id == manifest["scenario_id"] == "SCN-7"
    assert package.manifest.manifest_digest == manifest["manifest_digest"]
    assert package.manifest.runtime_capabilities == manifest["runtime_capabilities"]
    assert package.manifest.authoring == manifest["authoring"]
    assert package.members == members
    assert all(isinstance(content, bytes) for content in package.members.values())
    assert package.root == root.resolve()
    assert package.digest == manifest["manifest_digest"]
    assert package.schema_version == V5
    assert package.json_member("stimulus.json") == json.loads(_MEMBERS["stimulus.json"])
    assert package.json_member("absent.json") is None
    assert package.json_member("absent.json", default={"fallback": True}) == {
        "fallback": True
    }
    with pytest.raises(
        ArtifactPackageError,
        match="^invalid JSON package member: explanation.json$",
    ):
        package.json_member("explanation.json")


def test_loader_row_tolerates_ds_store_finder_metadata(tmp_path: Path) -> None:
    # Finder metadata is not a package member: the loader ignores it and never
    # hands it to a caller. The consumer's layout check must gain that
    # tolerance, because its directory and file sets currently include it.
    root = write_artifact_package(tmp_path / "package", _MEMBERS)
    (root / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")

    package = load_artifact_package(root)

    assert package.members == _MEMBERS
    assert ".DS_Store" not in package.members


def test_loader_row_resolves_the_package_root(tmp_path: Path, monkeypatch) -> None:
    # Root resolution is orch's row: expand ``~``, resolve relative segments
    # and symlinks, and refuse a path that is not a directory. The consumer
    # keeps the caller's path unchanged, so the union takes this resolution.
    root = write_artifact_package(tmp_path / "package", _MEMBERS)
    resolved = root.resolve()

    assert load_artifact_package(root).root == resolved

    monkeypatch.chdir(tmp_path)
    assert load_artifact_package(Path("package")).root == resolved

    (tmp_path / "nested").mkdir()
    assert (
        load_artifact_package(tmp_path / "nested" / ".." / "package").root == resolved
    )

    monkeypatch.setenv("HOME", str(tmp_path))
    assert load_artifact_package("~/package").root == resolved

    alias = tmp_path / "alias"
    alias.symlink_to(root, target_is_directory=True)
    assert load_artifact_package(alias).root == resolved

    for path in (tmp_path / "missing", root / "manifest.json"):
        with pytest.raises(
            ArtifactPackageError,
            match=rf"^package directory is unavailable: {re.escape(str(path))}$",
        ):
            load_artifact_package(path)


def test_loader_row_admits_the_member_each_claim_level_names(tmp_path: Path) -> None:
    # The consumer requires judge.json for a reply claim and
    # tool_call_condition.json for a command-attempt claim. Both members are
    # already admissible here; each package carries the one its plan names, so
    # the union's requirement keeps these packages valid.
    judge = {"checks": [{"id": "check-1", "rubric": "The reply answers the question."}]}
    reply_members = {
        **_MEMBERS,
        "plan.json": json.dumps(
            {"observation_claim": {"claim_level": "reply"}}
        ).encode()
        + b"\n",
        "judge.json": json.dumps(judge).encode() + b"\n",
    }
    reply = load_artifact_package(
        write_artifact_package(tmp_path / "reply", reply_members)
    )

    assert reply.json_member("judge.json") == judge
    assert reply.json_member("plan.json")["observation_claim"]["claim_level"] == "reply"

    # The member the level names is required, not optional: a reply plan
    # without judge.json is refused rather than read.
    with pytest.raises(
        ArtifactPackageError,
        match="^reply package requires member: judge.json$",
    ):
        load_artifact_package(
            write_artifact_package(
                tmp_path / "reply-missing",
                {
                    **_MEMBERS,
                    "plan.json": json.dumps(
                        {"observation_claim": {"claim_level": "reply"}}
                    ).encode()
                    + b"\n",
                },
            )
        )

    command_members = {
        **_MEMBERS,
        "plan.json": json.dumps(
            {"observation_claim": {"claim_level": "command_attempt"}}
        ).encode()
        + b"\n",
    }
    command = load_artifact_package(
        write_artifact_package(tmp_path / "command", command_members)
    )

    assert command.json_member("tool_call_condition.json") == json.loads(
        _MEMBERS["tool_call_condition.json"]
    )
    assert (
        command.json_member("plan.json")["observation_claim"]["claim_level"]
        == "command_attempt"
    )


_ACCEPTED_METADATA = [
    {},
    {"context_window_tokens": 8192, "max_completion_tokens": 512},
    {"usage": {"prompt_tokens": 3, "completion_tokens": 4}},
    {"usage": {"prompt_tokens": 3, "completion_tokens": 4, "total_tokens": 7}},
    {
        "usage": {
            "prompt_tokens": 3,
            "prompt_tokens_details": {"cached_tokens": 2},
            "completion_tokens_details": {"reasoning_tokens": 4},
        }
    },
    {"usage": {"availability": "available", "value": {"prompt_tokens": 3}}},
    {
        "usage": {
            "availability": "unavailable",
            "reason": "the provider reported no usage",
        }
    },
    {
        "usage": [
            {"availability": "available", "value": {"prompt_tokens": 1}},
            {"availability": "unavailable", "reason": "not reported"},
        ]
    },
]
_REFUSED_METADATA = [
    ({"api_key": "sk-live-1"}, ["api_key"]),
    ({"authorization": "Bearer token"}, ["authorization"]),
    ({"base_url": "https://example.invalid/v1"}, ["base_url"]),
    ({"nested": {"session_id": "abc"}}, ["nested.session_id"]),
    ({"usage": {}}, ["usage"]),
    ({"usage": {"cost_usd": 1}}, ["usage.cost_usd", "usage"]),
    ({"usage": {"prompt_tokens": -1}}, ["usage.prompt_tokens"]),
    ({"usage": {"prompt_tokens": True}}, ["usage.prompt_tokens"]),
    ({"usage": {"availability": "available"}}, ["usage"]),
    ({"usage": {"availability": "unavailable"}}, ["usage"]),
    ({"usage": "unknown"}, ["usage"]),
    (
        {"usage": {"prompt_tokens": 3, "prompt_tokens_details": {"api_key_count": 1}}},
        ["usage.prompt_tokens_details.api_key_count"],
    ),
    (
        {"usage": [{"prompt_tokens": 1}, "not a usage entry"]},
        ["usage[0]", "usage[1]"],
    ),
    (
        {
            "usage": {
                "prompt_tokens": 3,
                "completion_tokens_details": {"total_tokens": "many"},
            }
        },
        ["usage.completion_tokens_details.total_tokens"],
    ),
]


def test_loader_row_walks_the_secret_metadata_and_usage_policy(
    tmp_path: Path,
) -> None:
    # Orch's walk has no consumer counterpart yet: every metadata field is
    # checked for secret-looking names, and ``usage`` is held to provider
    # counters, availability entries and numeric detail maps. The union takes
    # this walk and its per-field message.
    for index, metadata in enumerate(_ACCEPTED_METADATA):
        assert secret_metadata_paths(metadata) == []
        package = load_artifact_package(
            write_artifact_package(
                tmp_path / f"accepted-{index}",
                _MEMBERS,
                runtime_capabilities=metadata,
            )
        )
        assert package.manifest.runtime_capabilities == metadata

    for index, (metadata, paths) in enumerate(_REFUSED_METADATA):
        assert secret_metadata_paths(metadata) == paths
        with pytest.raises(
            ArtifactPackageError,
            match="^manifest runtime_capabilities contains secret-bearing metadata$",
        ):
            load_artifact_package(
                write_artifact_package(
                    tmp_path / f"refused-{index}",
                    _MEMBERS,
                    runtime_capabilities=metadata,
                )
            )

    # The same walk covers authoring; the secret check runs before the closed
    # v5 authoring-field check, so the message names the secret-bearing field.
    with pytest.raises(
        ArtifactPackageError,
        match="^manifest authoring contains secret-bearing metadata$",
    ):
        load_artifact_package(
            write_artifact_package(
                tmp_path / "authoring",
                _MEMBERS,
                authoring={"api_key": "sk-live-1"},
            )
        )
