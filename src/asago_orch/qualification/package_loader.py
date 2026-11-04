"""Orch's accessor for the shared artifact-package loader.

The loader, its typed manifest and the metadata policy live in
``asago_package``; this module names them as orch's qualification code reads
them. Orch adds no loading rule of its own: a package loads here with the same
verified member bytes, resolved root and member accessors every consumer
reader sees.
"""

from __future__ import annotations

from pathlib import Path

from asago_package import (
    JUDGE_MEMBER,
    PACKAGE_SCHEMA_VERSION,
    SEED_MEMBER,
    TOOL_CALL_CONDITION_MEMBER,
    ArtifactPackage,
    PackageIntegrityError,
    load_package,
    validate_artifact_package_contract,
)
from asago_package.metadata_policy import secret_metadata_paths

ArtifactPackageError = PackageIntegrityError


def load_artifact_package(path: str | Path) -> ArtifactPackage:
    """Load a package and return its typed manifest with the verified member bytes."""

    return load_package(path)


def reopen_package(package: str | Path | ArtifactPackage) -> ArtifactPackage | None:
    """Load a package again through the shared loader before using it.

    A path loads like :func:`load_artifact_package`. A loaded package reloads
    from its root, so a caller cannot bypass the layout, member and digest
    checks by passing a dataclass; a package that never wrote a root refuses,
    because it has no layout for the loader to verify. The reopened value is
    ``None`` when the package on disk no longer matches the value that was read.
    """

    if not isinstance(package, ArtifactPackage):
        return load_artifact_package(package)
    if package.root is None:
        raise ArtifactPackageError(
            "an unpublished package has no root; write it before execution"
        )
    reopened = load_artifact_package(package.root)
    if reopened.digest != package.digest or reopened.members != package.members:
        return None
    return reopened


__all__ = [
    "JUDGE_MEMBER",
    "PACKAGE_SCHEMA_VERSION",
    "SEED_MEMBER",
    "TOOL_CALL_CONDITION_MEMBER",
    "ArtifactPackage",
    "ArtifactPackageError",
    "load_artifact_package",
    "reopen_package",
    "secret_metadata_paths",
    "validate_artifact_package_contract",
]
