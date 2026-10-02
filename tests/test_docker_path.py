from __future__ import annotations

import os
import stat
from pathlib import Path

import pytest

from asago_orch.docker_path import (
    KNOWN_DOCKER_PATHS,
    DockerNotFoundError,
    resolve_docker_path,
)


def _executable(path: Path) -> str:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("#!/bin/sh\n", encoding="utf-8")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return str(path)


def _nothing(_name: str) -> None:
    return None


def test_preferred_executable_path_wins(tmp_path: Path) -> None:
    preferred = _executable(tmp_path / "preferred" / "docker")
    on_path = _executable(tmp_path / "path" / "docker")

    assert resolve_docker_path(preferred, which=lambda _n: on_path) == preferred


def test_path_lookup_replaces_a_preferred_path_that_does_not_exist(
    tmp_path: Path,
) -> None:
    on_path = _executable(tmp_path / "path" / "docker")

    resolved = resolve_docker_path(
        str(tmp_path / "missing" / "docker"), which=lambda _n: on_path
    )

    assert resolved == on_path


def test_path_lookup_applies_without_a_preferred_path(tmp_path: Path) -> None:
    on_path = _executable(tmp_path / "path" / "docker")

    assert resolve_docker_path(which=lambda _n: on_path) == on_path


def test_known_macos_location_applies_when_path_has_no_docker(tmp_path: Path) -> None:
    known = _executable(tmp_path / "Applications" / "docker")

    resolved = resolve_docker_path(
        which=_nothing, known_paths=(str(tmp_path / "absent"), known)
    )

    assert resolved == known


def test_known_locations_include_the_docker_desktop_install() -> None:
    assert "/usr/local/bin/docker" in KNOWN_DOCKER_PATHS
    assert any(
        path.endswith("Docker.app/Contents/Resources/bin/docker")
        for path in KNOWN_DOCKER_PATHS
    )


def test_missing_docker_raises_an_error_naming_what_was_tried(tmp_path: Path) -> None:
    preferred = str(tmp_path / "missing" / "docker")

    with pytest.raises(DockerNotFoundError) as caught:
        resolve_docker_path(preferred, which=_nothing, known_paths=("/nowhere/docker",))

    message = str(caught.value)
    assert preferred in message
    assert "/nowhere/docker" in message
    assert "PATH" in message


def test_non_executable_file_is_not_accepted(tmp_path: Path) -> None:
    plain = tmp_path / "docker"
    plain.write_text("", encoding="utf-8")
    plain.chmod(0o644)
    if os.access(plain, os.X_OK):
        pytest.skip("running with privileges that ignore the execute bit")

    with pytest.raises(DockerNotFoundError):
        resolve_docker_path(str(plain), which=_nothing, known_paths=())
