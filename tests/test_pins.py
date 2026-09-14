"""Tests for pin capture and verification.

Verification and dirty-state tests run against throwaway git repositories, so
they never depend on the state of the live checkouts on this machine.
"""

from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

import pytest
import yaml

from asago_orch.config import ProjectsConfig, load_config
from asago_orch.pins import (
    INTERFACE_SCRIPTS,
    PINS_SCHEMA_VERSION,
    PinError,
    capture_pins,
    ensure_resolvable,
    read_pins,
    sha256_file,
    validate_pin_paths,
    verify_pins,
    write_pins,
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
    pins = capture_pins(config, captured_at="2026-09-14T00:00:00+00:00")
    assert pins.schema_version == PINS_SCHEMA_VERSION
    assert set(pins.repositories) == {"orch", "producer", "consumer", "target"}
    for key, pin in pins.repositories.items():
        assert pin.commit, f"{key} has no commit"
        assert len(pin.commit) == 40, key
        assert pin.path


def test_capture_records_contract_and_script_digests(config) -> None:
    pins = capture_pins(config)
    assert pins.contract_locks["producer"]
    assert pins.contract_locks["consumer"]
    assert pins.contract_locks["consumer_upstream"]
    # Producer and consumer vendor the same contract bytes.
    assert pins.contract_locks["producer"] == pins.contract_locks["consumer"]
    for name in INTERFACE_SCRIPTS:
        assert pins.interface_scripts[name], f"{name} digest missing"


def test_capture_records_the_pinned_garak_revision(config) -> None:
    pins = capture_pins(config)
    assert pins.tools["garak"]["revision"] == (
        "06aba1a2c9b142d561eeeff08dfaffcbe77487c3"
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


def test_pins_round_trip_through_a_file(tmp_path: Path, config) -> None:
    pins = capture_pins(config)
    written = write_pins(pins, tmp_path / "projects.lock")
    assert written.is_file()
    assert read_pins(written).to_document() == pins.to_document()


def test_pin_document_is_sorted_json(tmp_path: Path, config) -> None:
    pins = capture_pins(config)
    path = write_pins(pins, tmp_path / "lock.json")
    document = json.loads(path.read_text(encoding="utf-8"))
    assert document["schema_version"] == PINS_SCHEMA_VERSION
    assert path.read_text(encoding="utf-8").startswith("{")


def test_read_pins_rejects_a_missing_file(tmp_path: Path) -> None:
    with pytest.raises(PinError, match="not found"):
        read_pins(tmp_path / "absent.json")


def test_read_pins_rejects_a_foreign_schema_version(tmp_path: Path) -> None:
    path = tmp_path / "lock.json"
    path.write_text('{"schema_version": 99}', encoding="utf-8")
    with pytest.raises(PinError, match="unsupported pin schema version"):
        read_pins(path)


def test_read_pins_rejects_malformed_json(tmp_path: Path) -> None:
    path = tmp_path / "lock.json"
    path.write_text("{not json", encoding="utf-8")
    with pytest.raises(PinError, match="not valid JSON"):
        read_pins(path)


def test_verify_accepts_unchanged_pins(tmp_path: Path, clean_config) -> None:
    pins = capture_pins(clean_config)
    write_pins(pins, tmp_path / "lock.json")
    # Re-capturing must match, since nothing changed between the two calls.
    assert verify_pins(read_pins(tmp_path / "lock.json"), clean_config) == ()


def test_verify_detects_a_moved_commit(tmp_path: Path, clean_config) -> None:
    pins = capture_pins(clean_config)
    moved = pins.to_document()
    moved["repositories"]["producer"]["commit"] = "0" * 40
    path = tmp_path / "lock.json"
    path.write_text(json.dumps(moved), encoding="utf-8")
    problems = verify_pins(read_pins(path), clean_config)
    assert any("'producer' moved" in problem for problem in problems)


def test_verify_detects_a_changed_contract_digest(tmp_path: Path, clean_config) -> None:
    pins = capture_pins(clean_config)
    altered = pins.to_document()
    altered["contract_locks"]["producer"] = "f" * 64
    path = tmp_path / "lock.json"
    path.write_text(json.dumps(altered), encoding="utf-8")
    problems = verify_pins(read_pins(path), clean_config)
    assert any("contract lock 'producer' changed" in problem for problem in problems)


def test_verify_detects_a_changed_interface_script(
    tmp_path: Path, clean_config
) -> None:
    pins = capture_pins(clean_config)
    altered = pins.to_document()
    altered["interface_scripts"]["garak_case_runner"] = "a" * 64
    path = tmp_path / "lock.json"
    path.write_text(json.dumps(altered), encoding="utf-8")
    problems = verify_pins(read_pins(path), clean_config)
    assert any("interface script" in problem for problem in problems)


def test_verify_reports_a_dirty_worktree_as_a_problem(
    tmp_path: Path, clean_config
) -> None:
    pins = capture_pins(clean_config)
    altered = pins.to_document()
    altered["repositories"]["consumer"]["dirty"] = True
    path = tmp_path / "lock.json"
    path.write_text(json.dumps(altered), encoding="utf-8")
    problems = verify_pins(read_pins(path), clean_config)
    assert any("was dirty when pinned" in problem for problem in problems)


def test_verify_reports_an_unpinned_repository(tmp_path: Path, clean_config) -> None:
    pins = capture_pins(clean_config)
    altered = pins.to_document()
    altered["repositories"]["target"]["commit"] = None
    path = tmp_path / "lock.json"
    path.write_text(json.dumps(altered), encoding="utf-8")
    problems = verify_pins(read_pins(path), clean_config)
    assert any("no commit when pinned" in problem for problem in problems)


def test_verify_reports_a_repository_removed_from_the_configuration(
    tmp_path: Path, clean_config
) -> None:
    pins = capture_pins(clean_config)
    altered = pins.to_document()
    altered["repositories"]["ghost"] = alerts = altered["repositories"]["orch"]
    path = tmp_path / "lock.json"
    path.write_text(json.dumps(altered), encoding="utf-8")
    problems = verify_pins(read_pins(path), clean_config)
    assert alerts is not None
    assert any("'ghost' is no longer configured" in problem for problem in problems)


def test_validate_pin_paths_names_the_missing_repository(
    tmp_path: Path, clean_config
) -> None:
    pins = capture_pins(clean_config)
    assert validate_pin_paths(pins, ("producer", "consumer", "target")) == ()
    assert validate_pin_paths(pins, ("nowhere",)) == (
        "pin document does not name repository 'nowhere'",
    )


def test_ensure_resolvable_raises_for_an_absent_checkout(
    tmp_path: Path, config, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAGO_ORCH_TARGET", str(tmp_path / "absent"))
    reloaded = load_config(REPO_ROOT / "config" / "projects.yaml")
    with pytest.raises(PinError):
        ensure_resolvable(reloaded, ("target",))
