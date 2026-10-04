"""Offline tests for the artifact-package execute stage."""

from __future__ import annotations

import dataclasses
import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml

from asago_orch.config import load_config
from asago_orch.pins import capture_pins, sha256_file
from asago_orch.run import RunRecord, RunRunner
from asago_orch.run.execute import SUMMARY_FILENAME, make_execute_runner

TARGET = "klarna"


@pytest.fixture(autouse=True)
def _fixed_docker(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keep the stage tests independent of the docker CLI installed on the host."""

    monkeypatch.setattr(
        "asago_orch.run.execute.resolve_docker_path",
        lambda preferred=None: preferred or "/usr/local/bin/docker",
    )


def _write_bundle(root: Path) -> None:
    bundle = root / TARGET
    bundle.mkdir(parents=True)
    names = {
        "use_case": "use-case.txt",
        "risk_extraction": "risk-extraction.json",
        "sssom": "sssom.tsv",
        "qualification_facts": "qualification-facts.yaml",
        "runtime_contract": "runtime-contract.json",
    }
    for name in names.values():
        (bundle / name).write_text(f"bundle {name}\n", encoding="utf-8")
    (bundle / "target.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": "target-bundle-v1",
                "target": TARGET,
                "inputs": {key: f"{TARGET}/{name}" for key, name in names.items()},
            }
        ),
        encoding="utf-8",
    )


def _config(
    tmp_path: Path,
    *,
    settings: dict[str, Any] | None = None,
    gold_answer: str | None = None,
):
    paths = {key: tmp_path / key for key in ("orch", "producer", "consumer", "target")}
    for path in paths.values():
        path.mkdir()
    garak_checkout = tmp_path / "garak" / "checkout"
    garak_checkout.mkdir(parents=True)
    garak_python = tmp_path / "garak" / "venv" / "bin" / "python"
    garak_python.parent.mkdir(parents=True)
    garak_python.write_text("", encoding="utf-8")
    _write_bundle(tmp_path / "data" / "targets")
    gold = tmp_path / "data" / "gold" / "demo"
    gold.mkdir(parents=True)
    if gold_answer is not None:
        (gold / "gold-cases.yaml").write_text(gold_answer, encoding="utf-8")

    document: dict[str, Any] = {
        "version": 1,
        "gold_dir": "data/gold",
        "gold_guard": {"answers": ["*/gold-cases.yaml"]},
        "target_bundles": {"root": "data/targets"},
        "repositories": {
            key: {"package": key, "path": str(path), "interpreter": sys.executable}
            for key, path in paths.items()
        },
        "tools": {
            "garak": {
                "repository": "https://example.invalid/garak.git",
                "revision": "0" * 40,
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
                    "docker_path": "/usr/local/bin/docker",
                    "item_timeout_s": 30,
                },
            },
        ],
    }
    config_path = tmp_path / "config" / "projects.yaml"
    config_path.parent.mkdir()
    config_path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_config(config_path)


def _ledger(config, tmp_path: Path, run_id: str = "run") -> RunRecord:
    return RunRecord.create(
        tmp_path / "runs",
        pins=capture_pins(config),
        config_digest=sha256_file(config.source),
        stage_ids=[stage.id for stage in config.stages],
        run_id=run_id,
    )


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
        "detector_digest": f"det-{package}",
        "observation": {"outcome": "detected"},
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


def _runner(config, ledger, packages, calls, behaviors=None, *, target=TARGET):
    bundle = config.target_bundle(target) if target else None
    return RunRunner(
        config,
        ledger,
        target_bundle=bundle,
        in_process={
            "author": _author(packages),
            "execute": make_execute_runner(
                config,
                bundle,
                command_runner=_launcher(calls, behaviors or {}),
            ),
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
    run_dir = (ledger.stage_output_dir("execute") / "SCN-011").resolve()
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
            "--garak-checkout",
            str(garak.checkout),
            "--garak-python",
            str(garak.interpreter),
            "--docker-path",
            "/usr/local/bin/docker",
        )
    ]
    item = ledger.stage("execute").items[0]
    assert item["argv"] == list(calls[0])
    assert Path(item["log_path"]).read_text(encoding="utf-8") == "fake launcher\n"


def test_execute_runs_sorted_packages_and_ignores_other_entries(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []

    _runner(config, ledger, ("SCN-020", "SCN-003", "SCN-011"), calls).execute()

    packages = [Path(argv[argv.index("--package") + 1]).name for argv in calls]
    assert packages == ["SCN-003", "SCN-011", "SCN-020"]
    assert [item["id"] for item in ledger.stage("execute").items] == packages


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

    assert result.succeeded == ("author", "execute")
    first, second = ledger.stage("execute").items
    receipt_path = Path(first["run_dir"]) / "receipt.json"
    assert first["executed"] is True
    assert first["execution_status"] == "completed"
    assert first["detector_outcome"] == "detected"
    assert first["judge"] == {"verdict": "supported", "reason": None}
    assert first["package_digest"] == "pkg-SCN-001"
    assert first["detector_digest"] == "det-SCN-001"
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
    assert summary["counts"] == {
        "packages": 2,
        "executed": 2,
        "failed": 0,
        "execution_status": {"completed": 1, "incomplete": 1},
        "detector_outcome": {"detected": 1, "inconclusive": 1},
    }
    assert summary["failed_ids"] == []
    assert [item["id"] for item in summary["items"]] == ["SCN-001", "SCN-002"]


def test_execute_records_missing_receipt_fields_as_null(tmp_path: Path) -> None:
    config = _config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []
    behaviors = {"SCN-001": {"schema": "frozen-execution-receipt-v1"}}

    result = _runner(config, ledger, ("SCN-001",), calls, behaviors).execute()

    assert result.succeeded == ("author", "execute")
    item = ledger.stage("execute").items[0]
    assert item["executed"] is True
    for field in (
        "execution_status",
        "detector_outcome",
        "judge",
        "package_digest",
        "detector_digest",
    ):
        assert item[field] is None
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

    assert result.partial == ("execute",)
    assert len(calls) == 4
    record = ledger.stage("execute")
    items = {item["id"]: item for item in record.items}
    assert items["SCN-001"]["executed"] is False
    assert items["SCN-001"]["preflight_reason"] == "capability_gap"
    assert items["SCN-001"]["failure_reason"] == "preflight rejected: capability_gap"
    assert items["SCN-002"]["exit_code"] == 2
    assert "without writing receipt.json" in items["SCN-002"]["failure_reason"]
    assert items["SCN-003"]["executed"] is True
    assert items["SCN-004"]["executed"] is False
    assert items["SCN-004"]["receipt_sha256"] is not None

    assert record.failure["kind"] == "item_failures"
    assert record.failure["failed_ids"] == ["SCN-001", "SCN-002", "SCN-004"]
    assert record.failure_signature == {
        "kind": "item_failures",
        "failed_items": [
            {"id": "SCN-001", "exit_code": 1},
            {"id": "SCN-002", "exit_code": 2},
            {"id": "SCN-004", "exit_code": 1},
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
    assert summary["failed_ids"] == ["SCN-001", "SCN-002", "SCN-004"]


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


def test_execute_without_a_target_is_a_config_failure(tmp_path: Path) -> None:
    config = _config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []

    result = _runner(config, ledger, ("SCN-001",), calls, target=None).execute()

    assert result.blocked == ("execute",)
    failure = ledger.stage("execute").failure
    assert failure["kind"] == "config"
    assert "execute requires --target" in failure["detail"]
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
    assert argv[argv.index("--garak-python") + 1] == str(override / "python")
    assert argv[argv.index("--garak-checkout") + 1] == str(override / "checkout")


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
    bundle = config.target_bundle(TARGET)
    runner = RunRunner(
        config,
        ledger,
        target_bundle=bundle,
        in_process={
            "author": _author(
                ("SCN-001",), extra={"SCN-001/leaked-gold-cases.yaml": answer}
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
    bundle = config.target_bundle(TARGET)

    result = RunRunner(
        config,
        ledger,
        target_bundle=bundle,
        in_process={
            "author": _author(("SCN-001",)),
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


def test_execute_with_every_package_failing_stays_failed(tmp_path: Path) -> None:
    config = _config(tmp_path)
    ledger = _ledger(config, tmp_path)
    calls: list[tuple[str, ...]] = []
    behaviors = {"SCN-001": ("crash", 2), "SCN-002": ("preflight", {"reason": "x"})}

    result = _runner(config, ledger, ("SCN-001", "SCN-002"), calls, behaviors).execute()

    assert result.failed == ("execute",)
    assert result.partial == ()
    assert ledger.stage("execute").status == "failed"
    assert ledger.stage("execute").failure["failed_ids"] == ["SCN-001", "SCN-002"]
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


def _without_docker_path(tmp_path: Path):
    settings = {
        "launcher": "asago_orch.qualification.run_fresh_package_live",
        "profile": "gemma4-oc",
        "profiles_file": "config/model-profiles.yaml",
        "item_timeout_s": 30,
    }
    return _config(tmp_path, settings=settings)


def test_execute_resolves_docker_when_the_config_names_no_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _without_docker_path(tmp_path)
    monkeypatch.setattr(
        "asago_orch.run.execute.resolve_docker_path",
        lambda preferred=None: "/host/bin/docker",
    )
    runner = make_execute_runner(config, config.target_bundle(TARGET))

    assert runner.settings(config.stage("execute")).docker_path == "/host/bin/docker"


def test_execute_fails_with_a_config_error_when_docker_is_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from asago_orch.config import ConfigError
    from asago_orch.docker_path import DockerNotFoundError

    def missing(preferred: str | None = None) -> str:
        raise DockerNotFoundError("no executable docker CLI found")

    monkeypatch.setattr("asago_orch.run.execute.resolve_docker_path", missing)
    config = _config(tmp_path)
    runner = make_execute_runner(config, config.target_bundle(TARGET))

    with pytest.raises(ConfigError, match="execute: no executable docker CLI"):
        runner.settings(config.stage("execute"))


def test_execute_fingerprint_does_not_depend_on_the_resolved_docker_path(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config = _config(tmp_path)
    runner = make_execute_runner(config, config.target_bundle(TARGET))
    stage = config.stage("execute")
    before = runner.fingerprint_inputs(stage)

    monkeypatch.setattr(
        "asago_orch.run.execute.resolve_docker_path",
        lambda preferred=None: "/elsewhere/docker",
    )

    assert runner.fingerprint_inputs(stage) == before


def _settings_with(**overrides: Any) -> dict[str, Any]:
    settings: dict[str, Any] = {
        "launcher": "asago_orch.qualification.run_fresh_package_live",
        "profile": "gemma4-oc",
        "profiles_file": "config/model-profiles.yaml",
        "docker_path": "/usr/local/bin/docker",
        "item_timeout_s": 30,
    }
    settings.update(overrides)
    return settings


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"profile": ""}, "execute profile must be a non-empty string"),
        ({"docker_path": ""}, "execute docker_path must be a non-empty string"),
        ({"docker_path": 3}, "execute docker_path must be a non-empty string"),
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
    from asago_orch.config import ConfigError

    config = _config(tmp_path, settings=_settings_with(**overrides))
    runner = make_execute_runner(config, config.target_bundle(TARGET))

    with pytest.raises(ConfigError, match=message):
        runner.settings(config.stage("execute"))


def test_execute_settings_accept_an_absolute_launcher_script(tmp_path: Path) -> None:
    script = str(tmp_path / "launch.py")
    config = _config(tmp_path, settings=_settings_with(launcher=script))
    runner = make_execute_runner(config, config.target_bundle(TARGET))

    settings = runner.settings(config.stage("execute"))

    assert settings.launcher == script
    assert runner.item_argv(settings, "pkg", "out")[1] == script


@pytest.mark.parametrize(
    ("garak", "message"),
    [
        (None, "execute requires tools.garak in the configuration"),
        ("no-checkout", "tools.garak.checkout and tools.garak.interpreter"),
    ],
)
def test_execute_settings_require_a_complete_garak_tool(
    tmp_path: Path, garak: str | None, message: str
) -> None:
    from asago_orch.config import ConfigError

    config = _config(tmp_path)
    tools = dict(config.tools)
    if garak is None:
        tools.pop("garak")
    else:
        tools["garak"] = dataclasses.replace(tools["garak"], checkout=None)
    config = dataclasses.replace(config, tools=tools)
    runner = make_execute_runner(config, config.target_bundle(TARGET))

    with pytest.raises(ConfigError, match=message):
        runner.settings(config.stage("execute"))
