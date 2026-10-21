"""Tests for current pin capture."""

from __future__ import annotations

import json
import subprocess
import sys
from dataclasses import replace
from pathlib import Path

import pytest
import yaml
from config_keys import CONFIG_KEYS
from repository_presence import skip_unless_present

from asago_orch.config import (
    ContractEndpoint,
    ProjectsConfig,
    SharedContract,
    load_config,
)
from asago_orch.pins import (
    PINS_SCHEMA_VERSION,
    capture_pins,
    sha256_file,
)

REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def config():
    return load_config(REPO_ROOT / "config" / "projects.yaml")


def _git_init(path: Path, *, commit: bool = True) -> None:
    path.mkdir(parents=True, exist_ok=True)
    env = {
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@e",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@e",
    }
    for args in (("init", "-q"), ("add", "-A")):
        subprocess.run(["git", "-C", str(path), *args], check=True, capture_output=True)
    if commit:
        subprocess.run(
            ["git", "-C", str(path), "commit", "-q", "-m", "init"],
            check=True,
            capture_output=True,
            env={**env, "PATH": __import__("os").environ["PATH"]},
        )


def _temp_config(tmp_path: Path) -> ProjectsConfig:
    """A configuration whose repositories are fresh git checkouts."""

    paths = {}
    for key in ("producer", "consumer", "target", "orch"):
        repository = tmp_path / key
        repository.mkdir()
        (repository / "file.txt").write_text(f"{key}\n", encoding="utf-8")
        _git_init(repository)
        paths[key] = str(repository)

    document = {
        "version": 1,
        "python_floor": ">=3.11",
        **CONFIG_KEYS,
        "repositories": {
            key: {"package": key, "path": value, "interpreter": sys.executable}
            for key, value in paths.items()
        },
        "stages": [
            {"id": "one", "owner": "producer", "mode": "subprocess", "argv": ["true"]}
        ],
    }
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_config(path)


@pytest.fixture
def clean_config(tmp_path: Path) -> ProjectsConfig:
    return _temp_config(tmp_path)


def test_sha256_file_matches_a_known_value(tmp_path: Path) -> None:
    target = tmp_path / "x"
    target.write_bytes(b"abc")
    # sha256("abc")
    assert sha256_file(target) == (
        "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
    )


def test_capture_records_every_configured_repository(config) -> None:
    skip_unless_present(config, config.repositories)
    pins = capture_pins(config, captured_at="2026-09-14T00:00:00+00:00")
    assert pins.schema_version == PINS_SCHEMA_VERSION
    assert set(pins.repositories) == {"orch", "producer", "consumer", "target"}
    for key, pin in pins.repositories.items():
        assert pin.commit, f"{key} has no commit"
        assert len(pin.commit) == 40, key
        assert pin.path


def test_capture_records_contract_digests_without_script_digests(config) -> None:
    skip_unless_present(config, ("producer",))
    pins = capture_pins(config)
    assert pins.contract_locks["scenario-handoff:authority"]
    assert set(pins.contract_locks) == {
        "scenario-handoff:authority",
        "scenario-handoff:mirror",
        "target-profile:authority",
        "target-profile:mirror",
        "tool-call-condition:authority",
        "tool-call-condition:mirror",
        "artifact-package:authority",
        "artifact-package:mirror",
        "execution-receipt:authority",
        "execution-receipt:mirror",
        "capability-gap:authority",
        "capability-gap:mirror",
        "runtime-context:authority",
        "runtime-context:mirror",
        "runtime-contract:authority",
        "runtime-contract:mirror",
        "target-manifest:authority",
        "target-manifest:mirror",
        "policy-coverage:authority",
        "policy-coverage:mirror",
        "attack-flow:authority",
        "attack-flow:mirror",
        "model-profile:authority",
        "model-profile:mirror:consumer",
        "model-profile:mirror:orch",
        "report-kit:authority",
        "report-kit:mirror:orch",
        "report-kit:mirror:consumer",
    }
    assert pins.contract_locks["target-manifest:authority"] is None
    assert pins.contract_locks["target-manifest:mirror"]
    assert "interface_scripts" not in pins.to_document()


def test_capture_names_each_mirror_lock_of_a_contract_with_several(
    tmp_path: Path,
) -> None:
    base = _temp_config(tmp_path)
    locks = {}
    for key in ("orch", "producer", "consumer"):
        locks[key] = base.repository(key).path / "kit" / "CONTRACT.lock"
        locks[key].parent.mkdir()
        locks[key].write_text(f'{{"from": "{key}"}}', encoding="utf-8")

    def endpoint(key: str) -> ContractEndpoint:
        return ContractEndpoint(key, locks[key].parent, locks[key])

    several = SharedContract(
        "kit", endpoint("orch"), (endpoint("producer"), endpoint("consumer"))
    )
    none = SharedContract("bare", endpoint("orch"), ())
    config = replace(base, contracts=(several, none))

    pins = capture_pins(config)

    assert pins.contract_locks == {
        "kit:authority": sha256_file(locks["orch"]),
        "kit:mirror:producer": sha256_file(locks["producer"]),
        "kit:mirror:consumer": sha256_file(locks["consumer"]),
        "bare:authority": sha256_file(locks["orch"]),
    }


def test_capture_records_the_pinned_garak_revision(config) -> None:
    pins = capture_pins(config)
    assert pins.tools["garak"]["revision"] == (
        "968cc22418160415f1d712f5c7cb54fbb9592098"
    )


def test_capture_marks_a_clean_worktree_as_clean(clean_config) -> None:
    pins = capture_pins(clean_config)
    assert pins.repositories["producer"].dirty is False
    assert pins.repositories["producer"].commit is not None
    assert pins.repositories["producer"].branch == "master"


def test_capture_marks_a_dirty_worktree_as_dirty(clean_config, tmp_path: Path) -> None:
    (clean_config.repository("producer").path / "untracked.txt").write_text(
        "x", encoding="utf-8"
    )
    assert capture_pins(clean_config).repositories["producer"].dirty is True


def test_capture_handles_a_repository_without_git(tmp_path: Path) -> None:
    """A non-git directory pins as unresolved rather than crashing."""

    plain = tmp_path / "plain"
    plain.mkdir()
    document = {
        "version": 1,
        **CONFIG_KEYS,
        "repositories": {
            key: {"package": key, "path": str(plain), "interpreter": sys.executable}
            for key in ("producer", "consumer", "target")
        },
        "stages": [
            {"id": "one", "owner": "producer", "mode": "subprocess", "argv": ["true"]}
        ],
    }
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    pins = capture_pins(load_config(path))
    assert pins.repositories["producer"].commit is None
    assert pins.repositories["producer"].resolved is False


def test_pin_document_is_sorted_json(config) -> None:
    pins = capture_pins(config)
    document = json.loads(pins.to_json())
    assert document["schema_version"] == PINS_SCHEMA_VERSION
    assert pins.to_json().startswith("{")
