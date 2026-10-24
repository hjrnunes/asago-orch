"""The launcher carries the target mode into its records, for twin runs only."""

from __future__ import annotations

import json
import socket
from pathlib import Path
from typing import Any

import pytest
from test_run_fresh_package_live import (
    _argv,
    _package,
    _patch_execute,
    _patch_revision,
)

from asago_orch.qualification import run_fresh_package_live as fresh
from asago_orch.safe_ports import UNSAFE_PORTS, boundary_ports

# The consumer prepares each package, as it does for a run.
pytestmark = pytest.mark.usefixtures("consumer_packages")


def _arguments(tmp_path: Path, *extra: str, **kwargs: Any):
    return fresh._arguments().parse_args([*_argv(tmp_path, **kwargs), *extra])


def _keys(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set(value) | {key for item in value.values() for key in _keys(item)}
    if isinstance(value, list):
        return {key for item in value for key in _keys(item)}
    return set()


def _run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, *extra: str
) -> tuple[Path, list[dict[str, Any]]]:
    captured: list[dict[str, Any]] = []
    _patch_execute(monkeypatch, captured)
    _patch_revision(monkeypatch)
    run_dir = tmp_path / "run"
    args = _arguments(
        tmp_path, *extra, package=_package(tmp_path / "package"), run_dir=run_dir
    )

    assert fresh._run(args) == 0
    return run_dir, captured


def _load(run_dir: Path, name: str) -> dict[str, Any]:
    return json.loads((run_dir / f"{name}.json").read_text(encoding="utf-8"))


# --- the flag -------------------------------------------------------------


def test_the_target_mode_flag_defaults_to_safe(tmp_path: Path) -> None:
    args = _arguments(tmp_path, package=_package(tmp_path / "package"))

    assert args.target_mode == "safe"


def test_the_target_mode_flag_takes_twin(tmp_path: Path) -> None:
    args = _arguments(
        tmp_path, "--target-mode", "twin", package=_package(tmp_path / "package")
    )

    assert args.target_mode == "twin"


@pytest.mark.parametrize("mode", ["unsafe", "TWIN", ""])
def test_the_target_mode_flag_refuses_any_other_value(
    tmp_path: Path, mode: str
) -> None:
    with pytest.raises(SystemExit):
        _arguments(
            tmp_path, "--target-mode", mode, package=_package(tmp_path / "package")
        )


# --- the route ------------------------------------------------------------


def test_a_twin_run_passes_the_mode_to_the_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _run_dir, captured = _run(tmp_path, monkeypatch, "--target-mode", "twin")

    assert captured[0]["target_mode"] == "twin"


@pytest.mark.parametrize("extra", [(), ("--target-mode", "safe")])
def test_a_safe_run_passes_no_mode_to_the_dispatch(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, extra: tuple[str, ...]
) -> None:
    _run_dir, captured = _run(tmp_path, monkeypatch, *extra)

    assert "target_mode" not in captured[0]


def test_a_twin_run_listens_on_a_free_port_outside_the_boundary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir, captured = _run(tmp_path, monkeypatch, "--target-mode", "twin")

    ports = _load(run_dir, "launcher-controls")["ports"]
    assert ports["target"] not in boundary_ports(8321)
    assert ports["target"] not in UNSAFE_PORTS
    assert ports["gateway"] not in boundary_ports(8321)
    assert captured[0]["target_port"] == ports["target"]


# --- the records ----------------------------------------------------------


@pytest.mark.parametrize("name", ["preflight", "launcher-controls", "receipt"])
def test_a_twin_run_marks_each_record(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    run_dir, _captured = _run(tmp_path, monkeypatch, "--target-mode", "twin")

    assert _load(run_dir, name)["target_mode"] == "twin"


def test_a_twin_receipt_repeats_the_mode_in_its_launcher_controls(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    run_dir, _captured = _run(tmp_path, monkeypatch, "--target-mode", "twin")

    assert _load(run_dir, "receipt")["launcher_controls"]["target_mode"] == "twin"


@pytest.mark.parametrize("extra", [(), ("--target-mode", "safe")])
@pytest.mark.parametrize("name", ["preflight", "launcher-controls", "receipt"])
def test_a_safe_run_writes_no_mode_key(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    name: str,
    extra: tuple[str, ...],
) -> None:
    run_dir, _captured = _run(tmp_path, monkeypatch, *extra)

    assert "target_mode" not in _keys(_load(run_dir, name))


def test_a_twin_preflight_only_run_marks_its_preflight(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_revision(monkeypatch)
    run_dir = tmp_path / "run"
    args = _arguments(
        tmp_path,
        "--target-mode",
        "twin",
        "--preflight-only",
        package=_package(tmp_path / "package"),
        run_dir=run_dir,
    )

    assert fresh._run(args) == 0
    assert _load(run_dir, "preflight")["target_mode"] == "twin"


def test_a_rejected_twin_preflight_is_marked_and_a_safe_one_is_not(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _patch_revision(monkeypatch)
    records = {}
    for mode in ("twin", "safe"):
        root = tmp_path / mode
        root.mkdir()
        run_dir = root / "run"
        args = _arguments(
            root,
            "--target-mode",
            mode,
            package=_package(root / "package", authoring_status="rejected"),
            run_dir=run_dir,
        )
        assert fresh._run(args) == 1
        records[mode] = _load(run_dir, "preflight")

    assert (
        records["twin"]["rejection"]["reason"] == records["safe"]["rejection"]["reason"]
    )
    assert records["twin"]["target_mode"] == "twin"
    assert "target_mode" not in records["safe"]


def test_a_busy_port_receipt_of_a_twin_run_is_marked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[dict[str, Any]] = []
    _patch_execute(monkeypatch, captured)
    _patch_revision(monkeypatch)
    listener = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    try:
        run_dir = tmp_path / "run"
        args = _arguments(
            tmp_path,
            "--target-mode",
            "twin",
            package=_package(tmp_path / "package"),
            run_dir=run_dir,
            gateway_port=listener.getsockname()[1],
        )

        assert fresh._run(args) == 1
    finally:
        listener.close()

    assert captured == []
    receipt = _load(run_dir, "receipt")
    assert receipt["target_mode"] == "twin"
    assert receipt["launcher_controls"]["target_mode"] == "twin"
    assert _load(run_dir, "preflight")["target_mode"] == "twin"
