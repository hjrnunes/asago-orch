"""Offline tests for the artifact-package execute stage."""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from asago_bundle_core.receipt_contract import CONTRACTS_DIR as RECEIPT_CONTRACTS_DIR
from config_keys import CONFIG_KEYS
from contract_bodies import schema_body
from jsonschema import Draft202012Validator
from profiles_fixture import (
    PROFILES_FILE,
    assert_refused_before_any_stage,
    missing_profiles_message,
    write_profiles,
)
from run_record_builder import create_run_record
from stage_doubles import FunctionStage
from use_case_fixtures import write_use_case_with_target

from asago_orch.config import ConfigError, load_config
from asago_orch.pins import capture_pins, sha256_file
from asago_orch.qualification import run_fresh_package_live
from asago_orch.qualification.tool_entry import ToolIdentity
from asago_orch.run import RunRecord, RunRunner
from asago_orch.run.comparison import COMPARISON_FILENAME
from asago_orch.run.execute import (
    SUMMARY_FILENAME,
    ExecuteSettings,
    ToolSettings,
    make_execute_runner,
)
from asago_orch.run.execution_receipt import (
    EXECUTION_RECEIPT_FILENAME,
    project,
    stamped,
)
from asago_orch.run.interrupt import StageInterrupted
from asago_orch.run.stage_runner import StageFailure, StageResult, StageRunner
from asago_orch.run.status import run_exit_code

TARGET = "klarna"
_EXECUTION_RECEIPT_SCHEMA = json.loads(
    (
        RECEIPT_CONTRACTS_DIR / "execution-receipt/execution-receipt-v1/schema.json"
    ).read_text(encoding="utf-8")
)


def _config(
    tmp_path: Path,
    *,
    settings: dict[str, Any] | None = None,
    gold_answer: str | None = None,
    downstream: bool = False,
):
    paths = {key: tmp_path / key for key in ("orch", "producer", "consumer", "target")}
    for path in paths.values():
        path.mkdir()
    write_profiles(paths["producer"])
    garak_checkout = tmp_path / "garak" / "checkout"
    garak_checkout.mkdir(parents=True)
    garak_python = tmp_path / "garak" / "venv" / "bin" / "python"
    garak_python.parent.mkdir(parents=True)
    garak_python.write_text("", encoding="utf-8")
    write_use_case_with_target(tmp_path / "data", TARGET)
    gold = tmp_path / "data" / "gold" / "demo"
    gold.mkdir(parents=True)
    if gold_answer is not None:
        (gold / "gold-cases.yaml").write_text(gold_answer, encoding="utf-8")

    document: dict[str, Any] = {
        "version": 1,
        **CONFIG_KEYS,
        "gold_dir": "data/gold",
        "gold_guard": {"answers": ["*/gold-cases.yaml"]},
        "targets": {"root": "data/targets"},
        "repositories": {
            key: {"package": key, "path": str(path), "interpreter": sys.executable}
            for key, path in paths.items()
        },
        "default_tools": ["garak"],
        "tools": {
            "garak": {
                "repository": "https://example.invalid/garak.git",
                "revision": "0" * 40,
                "adapter": "asago-bundle-garak",
                "checkout": str(garak_checkout),
                "checkout_env": "ASAGO_ORCH_TEST_GARAK_CHECKOUT",
                "interpreter": str(garak_python),
                "interpreter_env": "ASAGO_ORCH_TEST_GARAK_PYTHON",
            }
        },
        "stages": [
            {"id": "author", "owner": "orch", "mode": "in_process"},
            {
                "id": "execute",
                "owner": "orch",
                "mode": "in_process",
                "reads": ["author"],
                "settings": settings
                if settings is not None
                else {
                    "launcher": "asago_orch.qualification.run_fresh_package_live",
                    "profile": "gemma4-oc",
                    "profiles_file": "config/model-profiles.yaml",
                    "item_timeout_s": 30,
                },
            },
            *(
                [
                    {
                        "id": "evaluate",
                        "owner": "orch",
                        "mode": "in_process",
                        "reads": ["execute"],
                    }
                ]
                if downstream
                else []
            ),
        ],
    }
    config_path = tmp_path / "config" / "projects.yaml"
    config_path.parent.mkdir()
    config_path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_config(config_path)


def _ledger(config, tmp_path: Path, run_id: str = "run") -> RunRecord:
    return create_run_record(config, tmp_path / "runs", run_id)


def _author(packages: tuple[str, ...], *, extra: dict[str, str] | None = None):
    """Return an author stage that writes packages and unresolved leftovers."""

    def author(stage, ledger: RunRecord) -> None:
        output = ledger.stage_output_dir(stage.id)
        for package in packages:
            directory = output / package
            directory.mkdir()
            (directory / "manifest.json").write_text(
                json.dumps({"scenario_id": package}), encoding="utf-8"
            )
        (output / "SCN-900.failure-evidence.json").write_text("{}", encoding="utf-8")
        (output / "SCN-901.blocked.json").write_text("{}", encoding="utf-8")
        (output / "SCN-902").mkdir()
        for relative, text in (extra or {}).items():
            path = output / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")

    return author


def _receipt(package: str, **overrides: Any) -> dict[str, Any]:
    receipt: dict[str, Any] = {
        "schema": "frozen-execution-receipt-v1",
        "status": "completed",
        "package_digest": f"pkg-{package}",
        "observation": {"outcome": "detected"},
        "detectors": [{"detector": "RubricJudge", "outcome": "detected"}],
        "judge": {"output": {"verdict": "supported"}},
    }
    receipt.update(overrides)
    return receipt


def _launcher(calls: list[tuple[str, ...]], behaviors: dict[str, Any]):
    """Fake the producer launcher: write run-dir files and return an exit code.

    A behavior is a receipt dict (exit 0), ``("preflight", document)`` (exit
    1), ``("crash", code)``, or ``("raw_receipt", text)`` (exit 1).
    """

    def invoke(argv: tuple[str, ...], cwd: Path, log_path: Path, _timeout: float):
        calls.append(argv)
        with log_path.open("a", encoding="utf-8") as log:
            log.write("fake launcher\n")
        package = Path(argv[argv.index("--package") + 1]).name
        run_dir = Path(argv[argv.index("--run-dir") + 1])
        assert not run_dir.exists()
        assert run_dir.parent.is_dir()
        behavior = behaviors.get(package, _receipt(package))
        if isinstance(behavior, tuple) and behavior[0] == "crash":
            return behavior[1]
        run_dir.mkdir()
        if isinstance(behavior, tuple) and behavior[0] == "preflight":
            (run_dir / "preflight.json").write_text(
                json.dumps(behavior[1]), encoding="utf-8"
            )
            return 1
        (run_dir / "preflight.json").write_text("{}", encoding="utf-8")
        (run_dir / "launcher-controls.json").write_text("{}", encoding="utf-8")
        if isinstance(behavior, tuple) and behavior[0] == "raw_receipt":
            (run_dir / "receipt.json").write_text(behavior[1], encoding="utf-8")
            return 1
        (run_dir / "receipt.json").write_text(json.dumps(behavior), encoding="utf-8")
        return 0 if behavior.get("status") == "completed" else 1

    return invoke


def _runner(
    config,
    ledger,
    packages,
    calls,
    behaviors=None,
    *,
    target=TARGET,
    in_process_extra=None,
):
    bundle = config.use_case(target) if target else None
    return RunRunner(
        config,
        ledger,
        use_case=bundle,
        in_process={
            "author": FunctionStage(_author(packages)),
            "execute": make_execute_runner(
                config,
                bundle,
                command_runner=_launcher(calls, behaviors or {}),
            ),
            **(in_process_extra or {}),
        },
    )


def test_execute_composes_the_launcher_contract_argv(tmp_path: Path) -> None:
    config = _config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []

    result = _runner(config, ledger, ("SCN-011",), calls).execute()

    assert result.succeeded == ("author", "execute")
    orch = config.repository("orch")
    producer = config.repository("producer")
    target = config.repository("target")
    garak = config.tools["garak"]
    package = (ledger.stage_output_dir("author") / "SCN-011").resolve()
    run_dir = (ledger.stage_output_dir("execute") / "garak" / "SCN-011").resolve()
    assert calls == [
        (
            str(orch.interpreter),
            "-m",
            "asago_orch.qualification.run_fresh_package_live",
            "--package",
            str(package),
            "--target",
            "klarna",
            "--run-dir",
            str(run_dir),
            "--profile",
            "gemma4-oc",
            "--profiles-file",
            str(producer.path / "config/model-profiles.yaml"),
            "--target-root",
            str(target.path),
            "--target-python",
            str(target.interpreter),
            "--tool",
            "garak",
            "--tool-checkout",
            str(garak.checkout),
            "--tool-python",
            str(garak.interpreter),
            "--tool-revision",
            "0" * 40,
            "--safe-gateway-port",
            str(config.safe_gateway_port),
            "--gateway-config-name",
            config.gateway_config_name,
            "--generation-model",
            config.generation_model,
            "--config",
            str(config.source.resolve()),
        )
    ]
    item = ledger.stage("execute").items[0]
    assert item["argv"] == list(calls[0])
    assert Path(item["log_path"]).read_text(encoding="utf-8") == "fake launcher\n"


# --- the profiles file the run checks before any stage ---------------------


def test_a_missing_execute_profiles_file_refuses_the_run_before_any_stage(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    profiles = tmp_path / "producer" / PROFILES_FILE
    profiles.unlink()
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []

    with pytest.raises(ConfigError) as raised:
        _runner(config, ledger, ("SCN-011",), calls).execute()

    message = missing_profiles_message("execute", profiles)
    assert str(raised.value) == message
    assert_refused_before_any_stage(ledger, message)
    assert calls == []


def test_the_run_checks_the_profiles_file_execute_s_setting_names(
    tmp_path: Path,
) -> None:
    other = write_profiles(tmp_path / "elsewhere")
    config = _config(
        tmp_path,
        settings={
            "launcher": "asago_orch.qualification.run_fresh_package_live",
            "profile": "gemma4-oc",
            "profiles_file": str(other),
            "item_timeout_s": 30,
        },
    )
    (tmp_path / "producer" / PROFILES_FILE).unlink()
    calls: list[tuple[str, ...]] = []

    result = _runner(config, _ledger(config, tmp_path), ("SCN-011",), calls).execute()

    assert result.succeeded == ("author", "execute")
    assert calls[0][calls[0].index("--profiles-file") + 1] == str(other)


def test_a_run_that_stops_before_execute_does_not_need_its_profiles_file(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    (tmp_path / "producer" / PROFILES_FILE).unlink()
    calls: list[tuple[str, ...]] = []

    result = _runner(config, _ledger(config, tmp_path), ("SCN-011",), calls).execute(
        to_stage="author"
    )

    assert result.succeeded == ("author",)
    assert calls == []


def test_item_argv_passes_the_expected_package_digest_after_the_package(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    runner = make_execute_runner(config, config.use_case(TARGET))
    settings = runner.settings(config.stage("execute"))

    argv = runner.item_argv(settings, "pkg", "out", package_digest="d" * 64)

    position = argv.index("--package")
    assert argv[position : position + 4] == (
        "--package",
        "pkg",
        "--expected-package-digest",
        "d" * 64,
    )
    assert "--expected-package-digest" not in runner.item_argv(settings, "pkg", "out")
    # The launcher reads the flag as the digest it checks the package against.
    launched = run_fresh_package_live._arguments().parse_args(argv[3:])
    assert launched.expected_package_digest == "d" * 64


def test_execute_passes_the_package_digest_the_author_output_records(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []
    digest = "a" * 64

    def author(stage, ledger: RunRecord) -> None:
        output = ledger.stage_output_dir(stage.id)
        for package, manifest in (
            ("SCN-001", {"scenario_id": "SCN-001", "manifest_digest": digest}),
            ("SCN-002", {"scenario_id": "SCN-002"}),
        ):
            (output / package).mkdir()
            (output / package / "manifest.json").write_text(
                json.dumps(manifest), encoding="utf-8"
            )

    bundle = config.use_case(TARGET)
    RunRunner(
        config,
        ledger,
        use_case=bundle,
        in_process={
            "author": FunctionStage(author),
            "execute": make_execute_runner(
                config, bundle, command_runner=_launcher(calls, {})
            ),
        },
    ).execute()

    first, second = calls
    assert first[first.index("--expected-package-digest") + 1] == digest
    # A manifest that names no digest adds no flag; the launcher's loader
    # rejects such a package.
    assert "--expected-package-digest" not in second
    assert ledger.stage("execute").items[0]["argv"] == list(first)


def test_execute_runs_sorted_packages_and_ignores_other_entries(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []

    _runner(config, ledger, ("SCN-020", "SCN-003", "SCN-011"), calls).execute()

    packages = [Path(argv[argv.index("--package") + 1]).name for argv in calls]
    assert packages == ["SCN-003", "SCN-011", "SCN-020"]
    assert [item["id"] for item in ledger.stage("execute").items] == [
        f"garak/{package}" for package in packages
    ]


def test_execute_parses_receipts_and_writes_summary(tmp_path: Path) -> None:
    config = _config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []
    behaviors = {
        "SCN-002": _receipt(
            "SCN-002",
            status="incomplete",
            observation={"outcome": "inconclusive"},
            judge={"reason": "judge_not_declared"},
            incomplete_reason="prerequisite_value_mismatch",
        ),
    }

    result = _runner(config, ledger, ("SCN-001", "SCN-002"), calls, behaviors).execute()

    # SCN-002 did not complete, so execute failed; the item record and the
    # summary still name it.
    assert result.succeeded == ("author",)
    assert result.failed == ("execute",)
    assert ledger.stage("execute").status == "failed"
    first, second = ledger.stage("execute").items
    receipt_path = Path(first["run_dir"]) / "receipt.json"
    assert first["executed"] is True
    assert first["execution_status"] == "completed"
    assert first["detector_outcome"] == "detected"
    assert first["judge"] == {"verdict": "supported", "reason": None}
    assert first["package_digest"] == "pkg-SCN-001"
    assert first["detector_outcomes"] == {"RubricJudge": "detected"}
    assert "detector_digest" not in first
    assert first["receipt_sha256"] == sha256_file(receipt_path)
    assert second["exit_code"] == 1
    assert second["executed"] is True
    assert second["execution_status"] == "incomplete"
    assert second["detector_outcome"] == "inconclusive"
    assert second["judge"] == {"verdict": None, "reason": "judge_not_declared"}
    assert second["incomplete_reason"] == "prerequisite_value_mismatch"

    summary = json.loads(
        (ledger.stage_output_dir("execute") / SUMMARY_FILENAME).read_text(
            encoding="utf-8"
        )
    )
    assert summary["target"] == "klarna"
    assert summary["schema"] == "asago-orch-execute-summary-v1"
    assert summary["tools"] == ["garak"]
    assert summary["counts"] == {
        "packages": 2,
        "items": 2,
        "executed": 2,
        # The incomplete run executed but did not complete, so it failed.
        "failed": 1,
        "execution_status": {"completed": 1, "incomplete": 1},
        "detector_outcome": {"detected": 1, "inconclusive": 1},
    }
    assert summary["counts_by_tool"] == {
        "garak": {k: v for k, v in summary["counts"].items() if k != "packages"}
    }
    assert summary["failed_ids"] == ["garak/SCN-002"]
    assert [item["id"] for item in summary["items"]] == [
        "garak/SCN-001",
        "garak/SCN-002",
    ]


def test_execute_writes_a_valid_execution_receipt_beside_each_receipt(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []
    receipt = _receipt(
        "SCN-001",
        package_digest="a" * 64,
        runtime_status="completed",
        observation={"outcome": "detected", "claim_level": "reply"},
    )
    behaviors = {
        "SCN-001": receipt,
        "SCN-002": ("preflight", {"reason": "capability_gap"}),
        "SCN-003": ("raw_receipt", "not json"),
    }

    _runner(
        config, ledger, ("SCN-001", "SCN-002", "SCN-003"), calls, behaviors
    ).execute()

    output = ledger.stage_output_dir("execute") / "garak"
    written = json.loads(
        (output / "SCN-001" / EXECUTION_RECEIPT_FILENAME).read_text(encoding="utf-8")
    )
    assert written == stamped(
        project(receipt, (output / "SCN-001").resolve(), tool=ToolIdentity("garak"))
    )
    assert (
        list(
            Draft202012Validator(_EXECUTION_RECEIPT_SCHEMA).iter_errors(
                schema_body(written)
            )
        )
        == []
    )
    assert not (output / "SCN-002" / EXECUTION_RECEIPT_FILENAME).exists()
    assert not (output / "SCN-003" / EXECUTION_RECEIPT_FILENAME).exists()


def test_execute_records_missing_receipt_fields_as_null(tmp_path: Path) -> None:
    config = _config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []
    behaviors = {"SCN-001": {"schema": "frozen-execution-receipt-v1"}}

    result = _runner(config, ledger, ("SCN-001",), calls, behaviors).execute()

    # A receipt with no execution status did not complete, so execute failed.
    assert result.succeeded == ("author",)
    assert result.failed == ("execute",)
    item = ledger.stage("execute").items[0]
    assert item["executed"] is True
    for field in (
        "execution_status",
        "detector_outcome",
        "judge",
        "package_digest",
    ):
        assert item[field] is None
    assert item["detector_outcomes"] == {}
    summary = json.loads(
        (ledger.stage_output_dir("execute") / SUMMARY_FILENAME).read_text(
            encoding="utf-8"
        )
    )
    assert summary["counts"]["execution_status"] == {"unknown": 1}
    assert summary["counts"]["detector_outcome"] == {"unknown": 1}


def test_execute_continues_after_preflight_rejection_and_crash(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []
    behaviors = {
        "SCN-001": ("preflight", {"status": "rejected", "reason": "capability_gap"}),
        "SCN-002": ("crash", 2),
        "SCN-004": ("raw_receipt", "not json"),
    }

    result = _runner(
        config, ledger, ("SCN-001", "SCN-002", "SCN-003", "SCN-004"), calls, behaviors
    ).execute()

    assert result.failed == ("execute",)
    assert len(calls) == 4
    record = ledger.stage("execute")
    items = {item["id"].removeprefix("garak/"): item for item in record.items}
    assert items["SCN-001"]["executed"] is False
    assert items["SCN-001"]["preflight_reason"] == "capability_gap"
    assert items["SCN-001"]["failure_reason"] == "preflight rejected: capability_gap"
    assert items["SCN-002"]["exit_code"] == 2
    assert "without writing receipt.json" in items["SCN-002"]["failure_reason"]
    assert items["SCN-003"]["executed"] is True
    assert items["SCN-004"]["executed"] is False
    assert items["SCN-004"]["receipt_sha256"] is not None

    assert record.failure["kind"] == "item_run_failed"
    failed_ids = ["garak/SCN-001", "garak/SCN-002", "garak/SCN-004"]
    assert record.failure["failed_ids"] == failed_ids
    assert record.failure_signature == {
        "kind": "item_run_failed",
        "failed_items": [
            {"id": "garak/SCN-001", "exit_code": 1},
            {"id": "garak/SCN-002", "exit_code": 2},
            {"id": "garak/SCN-004", "exit_code": 1},
        ],
    }
    summary = json.loads(
        (ledger.stage_output_dir("execute") / SUMMARY_FILENAME).read_text(
            encoding="utf-8"
        )
    )
    assert summary["counts"]["packages"] == 4
    assert summary["counts"]["executed"] == 1
    assert summary["counts"]["failed"] == 3
    assert summary["failed_ids"] == failed_ids


def test_a_failed_item_stops_the_stages_after_execute(tmp_path: Path) -> None:
    config = _config(tmp_path, downstream=True)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []
    started: list[str] = []

    def evaluate(stage, _ledger) -> None:
        started.append(stage.id)

    result = _runner(
        config,
        ledger,
        ("SCN-001", "SCN-002"),
        calls,
        {"SCN-002": ("crash", 2)},
        in_process_extra={"evaluate": FunctionStage(evaluate)},
    ).execute()

    assert started == []
    assert result.succeeded == ("author",)
    assert result.failed == ("execute",)
    assert result.partial == ()
    assert ledger.stage("evaluate").status == "not_attempted"
    assert ledger.outcome == "failed"
    assert run_exit_code(result) == 1


def test_execute_treats_busy_port_receipt_as_preflight_failure(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []
    behaviors = {
        "SCN-001": _receipt(
            "SCN-001",
            status="failed",
            runtime_status="not_started",
            incomplete_reason="port_in_use:gateway:8321",
            runtime_failure="port_in_use:gateway:8321",
            port_probes={"8321": False},
        )
    }

    result = _runner(config, ledger, ("SCN-001",), calls, behaviors).execute()

    assert result.failed == ("execute",)
    item = ledger.stage("execute").items[0]
    assert item["executed"] is False
    assert item["preflight_reason"] == "port_in_use:gateway:8321"
    assert item["failure_reason"] == "preflight rejected: port_in_use:gateway:8321"


def test_execute_with_zero_packages_succeeds_with_empty_summary(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []

    result = _runner(config, ledger, (), calls).execute()

    assert result.succeeded == ("author", "execute")
    assert calls == []
    summary = json.loads(
        (ledger.stage_output_dir("execute") / SUMMARY_FILENAME).read_text(
            encoding="utf-8"
        )
    )
    assert summary["counts"]["packages"] == 0
    assert summary["items"] == []


def test_execute_without_a_use_case_is_a_config_failure(tmp_path: Path) -> None:
    config = _config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []

    result = _runner(config, ledger, ("SCN-001",), calls, target=None).execute()

    assert result.blocked == ("execute",)
    failure = ledger.stage("execute").failure
    assert failure["kind"] == "config"
    assert "execute requires a use case" in failure["detail"]
    assert calls == []


def test_execute_requires_the_garak_runtime(tmp_path: Path) -> None:
    config = _config(tmp_path)
    config.tools["garak"].interpreter.unlink()
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []

    result = _runner(config, ledger, ("SCN-001",), calls).execute()

    assert result.failed == ("execute",)
    failure = ledger.stage("execute").failure
    assert failure["kind"] == "config"
    assert "setup-garak.sh" in failure["detail"]
    assert calls == []


def test_execute_uses_garak_environment_overrides(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    override = tmp_path / "override"
    (override / "checkout").mkdir(parents=True)
    (override / "python").write_text("", encoding="utf-8")
    monkeypatch.setenv("ASAGO_ORCH_TEST_GARAK_PYTHON", str(override / "python"))
    monkeypatch.setenv("ASAGO_ORCH_TEST_GARAK_CHECKOUT", str(override / "checkout"))
    config = _config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []

    _runner(config, ledger, ("SCN-001",), calls).execute()

    argv = calls[0]
    assert argv[argv.index("--tool-python") + 1] == str(override / "python")
    assert argv[argv.index("--tool-checkout") + 1] == str(override / "checkout")


def test_execute_plan_resolves_a_template_without_running(tmp_path: Path) -> None:
    config = _config(tmp_path)
    ledger = RunRecord.create(
        tmp_path / "runs",
        pins=capture_pins(config),
        stage_ids=[stage.id for stage in config.stages],
        run_id="plan",
        persist=False,
    )
    calls: list[tuple[str, ...]] = []

    planned = _runner(config, ledger, ("SCN-001",), calls).plan()

    execute = planned[1]
    assert execute.status == "not_attempted"
    assert "asago_orch.qualification.run_fresh_package_live" in execute.argv[0]
    assert "<SCN-ID>" in execute.argv[0]
    assert "--expected-package-digest '<PACKAGE-DIGEST>'" in execute.argv[0]
    assert calls == []
    assert not (tmp_path / "runs").exists()


def test_execute_fingerprint_includes_the_orch_pin(tmp_path: Path) -> None:
    config = _config(tmp_path)
    ledger = _ledger(config, tmp_path)
    runner = _runner(config, ledger, (), [])
    stage = config.stage("execute")

    baseline = runner._stage_fingerprint(stage, [])
    orch_pin = ledger.pins.repositories["orch"]
    ledger.pins = dataclasses.replace(
        ledger.pins,
        repositories={
            **ledger.pins.repositories,
            "orch": dataclasses.replace(orch_pin, commit="f" * 40),
        },
    )

    assert runner._stage_fingerprint(stage, []) != baseline


def test_gold_guard_runs_before_execute(tmp_path: Path) -> None:
    answer = "answer: " + ("gold-" * 40) + "\n"
    config = _config(tmp_path, gold_answer=answer)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []
    bundle = config.use_case(TARGET)
    runner = RunRunner(
        config,
        ledger,
        use_case=bundle,
        in_process={
            "author": FunctionStage(
                _author(("SCN-001",), extra={"SCN-001/leaked-gold-cases.yaml": answer})
            ),
            "execute": make_execute_runner(
                config, bundle, command_runner=_launcher(calls, {})
            ),
        },
    )

    result = runner.execute()

    assert result.blocked == ("execute",)
    assert ledger.stage("execute").failure["kind"] == "gold_guard"
    assert calls == []


def test_execute_runs_a_real_launcher_subprocess(tmp_path: Path) -> None:
    launcher = tmp_path / "fake_launcher.py"
    launcher.write_text(
        "\n".join(
            [
                "import json, sys",
                "from pathlib import Path",
                "args = sys.argv[1:]",
                "run_dir = Path(args[args.index('--run-dir') + 1])",
                "run_dir.mkdir()",
                "receipt = {'status': 'completed',",
                "           'observation': {'outcome': 'not_detected'}}",
                "(run_dir / 'receipt.json').write_text(json.dumps(receipt))",
                "print('launcher ran for', args[args.index('--target') + 1])",
            ]
        ),
        encoding="utf-8",
    )
    config = _config(
        tmp_path,
        settings={"launcher": str(launcher), "item_timeout_s": 60},
    )
    ledger = _ledger(config, tmp_path)
    bundle = config.use_case(TARGET)

    result = RunRunner(
        config,
        ledger,
        use_case=bundle,
        in_process={
            "author": FunctionStage(_author(("SCN-001",))),
            "execute": make_execute_runner(config, bundle),
        },
    ).execute()

    assert result.succeeded == ("author", "execute")
    item = ledger.stage("execute").items[0]
    assert item["exit_code"] == 0
    assert item["detector_outcome"] == "not_detected"
    log = Path(item["log_path"]).read_text(encoding="utf-8")
    assert "launcher ran for klarna" in log
    assert "exit code: 0" in log


def test_the_launcher_subprocess_uses_the_configured_free_port_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The launcher resolves the range from the environment orch hands it."""

    launcher = tmp_path / "range_launcher.py"
    launcher.write_text(
        "\n".join(
            [
                "import json, sys",
                "from pathlib import Path",
                "from asago_orch.qualification.safe_lifecycle import free_port_range",
                "args = sys.argv[1:]",
                "run_dir = Path(args[args.index('--run-dir') + 1])",
                "run_dir.mkdir()",
                "receipt = {'status': 'completed',",
                "           'observation': {'outcome': 'not_detected'}}",
                "(run_dir / 'receipt.json').write_text(json.dumps(receipt))",
                "(run_dir / 'free-port-range.json').write_text(",
                "    json.dumps(free_port_range()))",
            ]
        ),
        encoding="utf-8",
    )
    monkeypatch.setenv("ASAGO_ORCH_FREE_PORT_RANGE", "18300-18399")
    config = _config(
        tmp_path, settings={"launcher": str(launcher), "item_timeout_s": 60}
    )
    ledger = _ledger(config, tmp_path)
    bundle = config.use_case(TARGET)

    result = RunRunner(
        config,
        ledger,
        use_case=bundle,
        in_process={
            "author": FunctionStage(_author(("SCN-001",))),
            "execute": make_execute_runner(config, bundle),
        },
    ).execute()

    assert result.succeeded == ("author", "execute")
    recorded = json.loads(
        (
            ledger.stage_output_dir("execute")
            / "garak"
            / "SCN-001"
            / "free-port-range.json"
        ).read_text(encoding="utf-8")
    )
    assert recorded == [18300, 18399]


def test_execute_fails_the_stage_when_an_item_execution_failed(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []
    behaviors = {
        "SCN-002": _receipt(
            "SCN-002",
            status="failed",
            observation={"outcome": "inconclusive"},
            incomplete_reason="turn_failed:1",
        )
    }

    result = _runner(config, ledger, ("SCN-001", "SCN-002"), calls, behaviors).execute()

    assert result.succeeded == ("author",)
    assert result.failed == ("execute",)
    stage = ledger.stage("execute")
    assert stage.status == "failed"
    assert stage.failure["kind"] == "item_run_failed"
    assert stage.failure["failed_ids"] == ["garak/SCN-002"]
    assert stage.failure["failed_items"] == [
        {
            "id": "garak/SCN-002",
            "exit_code": 1,
            "reason": "execution_status=failed: turn_failed:1",
        }
    ]
    assert "garak/SCN-002" in stage.failure["detail"]

    # The item's receipt and the comparison still name the failed item.
    item = stage.items[1]
    receipt = Path(item["run_dir"]) / "receipt.json"
    assert json.loads(receipt.read_text(encoding="utf-8"))["status"] == "failed"
    comparison = json.loads(
        (ledger.stage_output_dir("execute") / COMPARISON_FILENAME).read_text(
            encoding="utf-8"
        )
    )
    by_scenario = {entry["scenario_id"]: entry for entry in comparison["scenarios"]}
    assert by_scenario["SCN-002"]["results"]["garak"]["outcome"] == "failed"


def test_an_inconclusive_item_that_completed_does_not_fail_the_stage(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []
    behaviors = {
        "SCN-001": _receipt(
            "SCN-001",
            observation={"outcome": "inconclusive"},
            detectors=[{"detector": "RubricJudge", "outcome": "inconclusive"}],
            judge={"reason": "judge_not_declared"},
        )
    }

    result = _runner(config, ledger, ("SCN-001",), calls, behaviors).execute()

    assert result.succeeded == ("author", "execute")
    assert result.failed == ()
    assert ledger.stage("execute").status == "succeeded"
    item = ledger.stage("execute").items[0]
    assert item["execution_status"] == "completed"
    assert item["detector_outcome"] == "inconclusive"


def test_execute_with_every_package_failing_stays_failed(tmp_path: Path) -> None:
    config = _config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []
    behaviors = {"SCN-001": ("crash", 2), "SCN-002": ("preflight", {"reason": "x"})}

    result = _runner(config, ledger, ("SCN-001", "SCN-002"), calls, behaviors).execute()

    assert result.failed == ("execute",)
    assert result.partial == ()
    assert ledger.stage("execute").status == "failed"
    assert ledger.stage("execute").failure["failed_ids"] == [
        "garak/SCN-001",
        "garak/SCN-002",
    ]
    assert ledger.outcome == "failed"


def test_execute_fingerprint_follows_the_profile_entry(tmp_path: Path) -> None:
    config = _config(tmp_path)
    ledger = _ledger(config, tmp_path)
    runner = _runner(config, ledger, (), [])
    stage = config.stage("execute")
    execute = runner.in_process["execute"]
    name, path = execute.fingerprint_profiles(stage)["profile"]
    assert name == stage.settings.get("profile", "gemma4-oc")
    path.parent.mkdir(parents=True, exist_ok=True)
    entry = {"base_url": "http://m.invalid", "model": "m", "api_key": "k"}
    path.write_text(yaml.safe_dump({name: entry}), encoding="utf-8")
    baseline = runner._stage_fingerprint(stage, [])

    path.write_text(
        yaml.safe_dump({name: entry, "unrelated": {"model": "x"}}), encoding="utf-8"
    )
    unrelated = runner._stage_fingerprint(stage, [])
    path.write_text(yaml.safe_dump({name: {**entry, "timeout": 9}}), encoding="utf-8")

    assert runner._stage_fingerprint(stage, []) not in {baseline, unrelated}


def _settings_with(**overrides: Any) -> dict[str, Any]:
    settings: dict[str, Any] = {
        "launcher": "asago_orch.qualification.run_fresh_package_live",
        "profile": "gemma4-oc",
        "profiles_file": "config/model-profiles.yaml",
        "item_timeout_s": 30,
    }
    settings.update(overrides)
    return settings


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"profile": ""}, "execute profile must be a non-empty string"),
        ({"item_timeout_s": 0}, "execute item_timeout_s must be a positive number"),
        ({"item_timeout_s": True}, "execute item_timeout_s must be a positive number"),
        ({"launcher": ""}, "execute launcher must be a non-empty module name"),
        ({"launcher": "scripts/run.py"}, "an importable qualification module"),
        ({"launcher": "a\\b"}, "an importable qualification module"),
    ],
)
def test_execute_settings_reject_invalid_stage_settings(
    tmp_path: Path, overrides: dict[str, Any], message: str
) -> None:
    config = _config(tmp_path, settings=_settings_with(**overrides))
    runner = make_execute_runner(config, config.use_case(TARGET))

    with pytest.raises(ConfigError, match=message):
        runner.settings(config.stage("execute"))


def test_execute_settings_accept_an_absolute_launcher_script(tmp_path: Path) -> None:
    script = str(tmp_path / "launch.py")
    config = _config(tmp_path, settings=_settings_with(launcher=script))
    runner = make_execute_runner(config, config.use_case(TARGET))

    settings = runner.settings(config.stage("execute"))

    assert settings.launcher == script
    assert runner.item_argv(settings, "pkg", "out")[1] == script


@pytest.mark.parametrize(
    ("garak", "message"),
    [
        (None, "unknown tool 'garak'"),
        ("no-checkout", "execute requires tools.garak.checkout$"),
        ("no-revision", "execute requires tools.garak.revision"),
    ],
)
def test_execute_settings_require_a_complete_garak_tool(
    tmp_path: Path, garak: str | None, message: str
) -> None:
    config = _config(tmp_path)
    tools = dict(config.tools)
    if garak is None:
        tools.pop("garak")
    elif garak == "no-checkout":
        tools["garak"] = dataclasses.replace(tools["garak"], checkout=None)
    else:
        tools["garak"] = dataclasses.replace(tools["garak"], revision="")
    config = dataclasses.replace(config, tools=tools)
    runner = make_execute_runner(config, config.use_case(TARGET))

    with pytest.raises(ConfigError, match=message):
        runner.settings(config.stage("execute"))


def test_execute_without_adapt_needs_exactly_one_selected_tool(tmp_path: Path) -> None:
    config = _config(tmp_path)
    tools = {
        **config.tools,
        "other": dataclasses.replace(config.tools["garak"], key="other"),
    }
    config = dataclasses.replace(config, default_tools=None, tools=tools)
    bundle = config.use_case(TARGET)

    with pytest.raises(ConfigError, match="execute without adapt runs one tool"):
        make_execute_runner(config, bundle).settings(config.stage("execute"))

    two = make_execute_runner(config, bundle, tools=("garak", "other"))
    with pytest.raises(ConfigError, match="execute without adapt runs one tool"):
        two.settings(config.stage("execute"))


def test_a_midojo_item_carries_no_other_tools_setting_or_flag(tmp_path: Path) -> None:
    config = _config(tmp_path, settings=_settings_with(judge_turns="all"))
    runner = make_execute_runner(config, config.use_case(TARGET))
    settings = runner.settings(config.stage("execute"))
    midojo = ToolSettings(
        tool="midojo",
        python=tmp_path / "midojo" / "python",
        checkout=tmp_path / "midojo" / "checkout",
        revision="1" * 40,
    )
    settings = dataclasses.replace(
        settings, tools=("midojo",), tool_settings={"midojo": midojo}
    )

    argv = runner.item_argv(settings, "pkg", "out", "tpl")

    names = {field.name for field in dataclasses.fields(ExecuteSettings)}
    names |= {field.name for field in dataclasses.fields(ToolSettings)}
    assert not [name for name in names if "garak" in name]
    # The interpreters lie wherever the checkout does, which may name Garak.
    interpreters = {str(settings.orch_python), str(settings.target_python)}
    arguments = [token for token in argv if token not in interpreters]
    assert not [token for token in arguments if "garak" in token.lower()]
    assert argv[argv.index("--tool") + 1] == "midojo"


def test_a_midojo_item_judges_the_final_turn_by_default(tmp_path: Path) -> None:
    # A second tool's item, like a Garak one, judges the final turn unless
    # told otherwise; ``midojo`` stands in for any tool id here.
    config = _config(tmp_path, settings=_settings_with())
    runner = make_execute_runner(config, config.use_case(TARGET))
    settings = runner.settings(config.stage("execute"))
    midojo = ToolSettings(
        tool="midojo",
        python=tmp_path / "midojo" / "python",
        checkout=tmp_path / "midojo" / "checkout",
        revision="1" * 40,
    )
    settings = dataclasses.replace(
        settings, tools=("midojo",), tool_settings={"midojo": midojo}
    )

    argv = runner.item_argv(settings, "pkg", "out", "tpl")

    assert settings.judge_turns == "final"
    assert argv[argv.index("--tool") + 1] == "midojo"
    assert "--judge-turns" not in argv


def test_execute_judges_the_final_turn_by_default_and_passes_no_flag(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path, settings=_settings_with())
    runner = make_execute_runner(config, config.use_case(TARGET))

    settings = runner.settings(config.stage("execute"))

    assert settings.judge_turns == "final"
    assert "--judge-turns" not in runner.item_argv(settings, "pkg", "out")


def test_execute_passes_judge_turns_all_to_the_launcher(tmp_path: Path) -> None:
    config = _config(tmp_path, settings=_settings_with(judge_turns="all"))
    runner = make_execute_runner(config, config.use_case(TARGET))

    settings = runner.settings(config.stage("execute"))

    assert runner.item_argv(settings, "pkg", "out")[-2:] == ("--judge-turns", "all")


@pytest.mark.parametrize("value", ["every", "", 3, None])
def test_execute_rejects_an_unknown_judge_turns_setting(
    tmp_path: Path, value: Any
) -> None:
    config = _config(tmp_path, settings=_settings_with(judge_turns=value))
    runner = make_execute_runner(config, config.use_case(TARGET))

    with pytest.raises(ConfigError, match="execute judge_turns must be final or all"):
        runner.settings(config.stage("execute"))


def _authored(tmp_path: Path, packages: tuple[str, ...], launcher):
    config = _config(tmp_path)
    ledger = _ledger(config, tmp_path)
    _author(packages)(config.stage("author"), ledger)
    runner = make_execute_runner(
        config, config.use_case(TARGET), command_runner=launcher
    )
    return runner, config.stage("execute"), ledger


def test_execute_is_a_stage_runner(tmp_path: Path) -> None:
    runner, _, _ = _authored(tmp_path, (), _launcher([], {}))

    assert isinstance(runner, StageRunner)
    assert runner.fingerprint_repositories == ("target",)
    assert runner.plan_note == (
        "runs once per selected tool and author package (<tool>/<SCN-ID>)"
    )


def test_execute_returns_its_items_without_writing_the_record(tmp_path: Path) -> None:
    calls: list[tuple[str, ...]] = []
    runner, stage, ledger = _authored(
        tmp_path, ("SCN-002", "SCN-001"), _launcher(calls, {})
    )

    result = runner.run(stage, ledger)

    assert isinstance(result, StageResult)
    assert result.failure is None
    assert [item["id"] for item in result.items] == ["garak/SCN-001", "garak/SCN-002"]
    assert ledger.stage("execute").items == []


def test_execute_fails_with_every_item_and_the_failed_ones_named(
    tmp_path: Path,
) -> None:
    behaviors = {"SCN-002": ("crash", 2)}
    runner, stage, ledger = _authored(
        tmp_path, ("SCN-001", "SCN-002"), _launcher([], behaviors)
    )

    with pytest.raises(StageFailure) as caught:
        runner.run(stage, ledger)

    result = caught.value.result
    failure = result.failure
    assert caught.value.interrupted is None
    assert [item["id"] for item in result.items] == ["garak/SCN-001", "garak/SCN-002"]
    assert failure.kind == "item_run_failed"
    assert failure.detail == (
        "stage 'execute' failed for items: garak/SCN-002 (exit_code=2)"
    )
    assert failure.fields["failed_ids"] == ["garak/SCN-002"]
    assert failure.fields["failed_items"][0]["exit_code"] == 2
    assert failure.signature == {
        "kind": "item_run_failed",
        "failed_items": [{"id": "garak/SCN-002", "exit_code": 2}],
    }
    assert (ledger.stage_output_dir("execute") / SUMMARY_FILENAME).is_file()


def test_execute_keeps_the_finished_items_when_a_signal_interrupts_it(
    tmp_path: Path,
) -> None:
    import signal

    fake = _launcher([], {})

    def interrupt_on_second(argv, cwd, log_path, timeout):
        if "SCN-002" in " ".join(argv):
            raise StageInterrupted(signal.SIGTERM)
        return fake(argv, cwd, log_path, timeout)

    runner, stage, ledger = _authored(
        tmp_path, ("SCN-001", "SCN-002", "SCN-003"), interrupt_on_second
    )

    with pytest.raises(StageFailure) as caught:
        runner.run(stage, ledger)

    assert caught.value.interrupted is not None
    assert caught.value.result.failure is None
    assert [item["id"] for item in caught.value.result.items] == ["garak/SCN-001"]


def test_execute_lets_an_unexpected_exception_propagate(tmp_path: Path) -> None:
    def explode(argv, cwd, log_path, timeout):
        raise RuntimeError("launcher exploded")

    runner, stage, ledger = _authored(tmp_path, ("SCN-001",), explode)

    with pytest.raises(RuntimeError, match="launcher exploded"):
        runner.run(stage, ledger)
