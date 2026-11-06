"""The launcher's per-item model identity record: which model each leg names.

The record holds no key and no URL, so it can sit beside the model records of
the boundary without widening what a run persists. It leaves the execution
receipt, the preflight record and the launcher controls unchanged.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from contract_bodies import schema_body
from jsonschema import Draft202012Validator
from test_execute import _EXECUTION_RECEIPT_SCHEMA
from test_run_fresh_package_live import (
    _JUDGE_KEY,
    _JUDGE_PROFILE,
    _MODEL,
    _PROFILE,
    _TARGET_GATEWAY,
    _TARGET_GATEWAY_MODEL,
    _arguments,
    _judge_profiles_file,
    _package,
    _patch_execute,
    _patch_revision,
    _write_pinned_gateway_config,
)
from test_safe_mode_identity import _same_as_golden

from asago_orch.qualification import run_fresh_package_live as fresh

# The consumer prepares each package, as it does for a run.
pytestmark = pytest.mark.usefixtures("consumer_packages")

IDENTITY = Path("boundary") / "model-identity.json"
_GLM_PROFILE = "glm53-rits"
_GLM_KEY = "glm-target-sentinel-key-0000"


def _glm_profiles_file(tmp_path: Path) -> Path:
    """Write the profiles file of the GLM target, with a sentinel key."""

    path = tmp_path / "glm-profiles.yaml"
    path.write_text(
        "profiles:\n"
        f"  {_GLM_PROFILE}:\n"
        "    base_url: http://127.0.0.1:9/v1\n"
        f"    model: {_TARGET_GATEWAY_MODEL}\n"
        f"    api_key: {_GLM_KEY}\n",
        encoding="utf-8",
    )
    return path


def _read_identity(run_dir: Path) -> dict[str, Any]:
    return json.loads((run_dir / IDENTITY).read_text(encoding="utf-8"))


def test_a_default_run_writes_the_identity_record_of_its_one_upstream(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[dict[str, Any]] = []
    _patch_execute(monkeypatch, captured)
    _patch_revision(monkeypatch)
    run_dir = tmp_path / "run"
    args = _arguments(tmp_path, package=_package(tmp_path / "package"), run_dir=run_dir)

    assert fresh._run(args) == 0

    record = _read_identity(run_dir)
    assert record == {
        "schema": "model-identity-v1",
        "target": {"profile": _PROFILE, "model": _MODEL},
        "judge": {"profile": _PROFILE, "model": _MODEL},
        "approvals": [],
        "target_gateway": None,
    }
    # It sits beside the boundary's model records.
    assert (run_dir / "boundary" / "model-requests.jsonl").exists()
    assert (run_dir / "boundary" / "model-accounting.json").exists()
    _same_as_golden("launcher-run-model-identity", record)


def test_a_glm_target_run_names_the_glm_target_and_the_gemma_judge(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[dict[str, Any]] = []
    _patch_execute(monkeypatch, captured)
    _patch_revision(monkeypatch)
    run_dir = tmp_path / "run"
    args = _arguments(
        tmp_path,
        package=_package(tmp_path / "package"),
        run_dir=run_dir,
        profiles_file=_glm_profiles_file(tmp_path),
        profile=_GLM_PROFILE,
        model=_TARGET_GATEWAY_MODEL,
        target_gateway=_TARGET_GATEWAY,
        judge_profile=_JUDGE_PROFILE,
        judge_profiles_file=_judge_profiles_file(tmp_path, model=_MODEL),
        judge_model=_MODEL,
        approve_models=(_TARGET_GATEWAY_MODEL,),
    )
    _write_pinned_gateway_config(
        fresh._pre_service_request(args, model=_TARGET_GATEWAY_MODEL)
    )

    assert fresh._run(args) == 0

    record = _read_identity(run_dir)
    assert set(record) == {
        "schema",
        "target",
        "judge",
        "approvals",
        "target_gateway",
    }
    assert record["schema"] == "model-identity-v1"
    assert record["target"] == {
        "profile": _GLM_PROFILE,
        "model": _TARGET_GATEWAY_MODEL,
    }
    assert record["judge"] == {"profile": _JUDGE_PROFILE, "model": _MODEL}
    assert record["approvals"] == [_TARGET_GATEWAY_MODEL]
    assert record["target_gateway"] == _TARGET_GATEWAY
    # No key and no URL anywhere in the record.
    text = (run_dir / IDENTITY).read_text(encoding="utf-8")
    for secret in (_GLM_KEY, _JUDGE_KEY, "127.0.0.1:9"):
        assert secret not in text


def test_the_receipt_of_a_two_upstream_run_keeps_its_schema(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    captured: list[dict[str, Any]] = []
    # The dispatch writes the launcher's status into the receipt, as a real
    # one does; the projection then takes its execution status from it.
    _patch_execute(
        monkeypatch,
        captured,
        receipt={"status": "completed", "runtime_status": "completed"},
    )
    _patch_revision(monkeypatch)
    run_dir = tmp_path / "run"
    args = _arguments(
        tmp_path,
        package=_package(tmp_path / "package"),
        run_dir=run_dir,
        profiles_file=_glm_profiles_file(tmp_path),
        profile=_GLM_PROFILE,
        model=_TARGET_GATEWAY_MODEL,
        target_gateway=_TARGET_GATEWAY,
        judge_profile=_JUDGE_PROFILE,
        judge_profiles_file=_judge_profiles_file(tmp_path, model=_MODEL),
        judge_model=_MODEL,
        approve_models=(_TARGET_GATEWAY_MODEL,),
    )
    _write_pinned_gateway_config(
        fresh._pre_service_request(args, model=_TARGET_GATEWAY_MODEL)
    )

    assert fresh._run(args) == 0

    written = json.loads((run_dir / "execution-receipt.json").read_text())
    errors = [
        error.message
        for error in Draft202012Validator(_EXECUTION_RECEIPT_SCHEMA).iter_errors(
            schema_body(written)
        )
    ]
    assert errors == []
    # Neither upstream's key reaches any file of the run.
    found = [
        str(path.relative_to(run_dir))
        for path in run_dir.rglob("*")
        if path.is_file()
        for secret in (_GLM_KEY, _JUDGE_KEY)
        if secret.encode() in path.read_bytes()
    ]
    assert found == []
