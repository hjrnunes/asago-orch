"""Tests for the campaign ledger and the stage sequencer.

These tests use a throwaway configuration whose stages run small, harmless
shell commands. They never touch the real repositories' pipelines.
"""

from __future__ import annotations

import json
import os
import sys
import time
from pathlib import Path

import pytest
import yaml

from asago_orch.campaign import (
    CampaignLedger,
    CampaignRunner,
    LedgerError,
    ObservationSet,
    StageRecord,
    new_campaign_id,
    read_ledger,
)
from asago_orch.campaign.runner import _with_interpreter_bin
from asago_orch.config import load_config
from asago_orch.pins import capture_pins


def _pid_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


REPO_ROOT = Path(__file__).resolve().parents[1]


@pytest.fixture
def config():
    return load_config(REPO_ROOT / "config" / "projects.yaml")


@pytest.fixture
def fake_config(tmp_path: Path):
    """A configuration whose stages are harmless shell commands."""

    staging = tmp_path / "stage"
    staging.mkdir()
    python = sys.executable
    document = {
        "version": 1,
        "python_floor": ">=3.11",
        "repositories": {
            "producer": {
                "package": "p",
                "path": str(staging),
                "interpreter": python,
            },
            "consumer": {
                "package": "c",
                "path": str(staging),
                "interpreter": python,
            },
            "target": {"package": "t", "path": str(staging), "interpreter": python},
            "orch": {"package": "o", "path": str(staging), "interpreter": python},
        },
        "stages": [
            {
                "id": "first",
                "owner": "producer",
                "mode": "subprocess",
                "argv": ["{python:producer}", "-c", "print('first ok')"],
            },
            {
                "id": "second",
                "owner": "consumer",
                "mode": "subprocess",
                "argv": ["{python:consumer}", "-c", "print('second ok')"],
            },
            {
                "id": "third",
                "owner": "producer",
                "mode": "subprocess",
                "argv": ["{python:producer}", "-c", "raise SystemExit(3)"],
            },
            {
                "id": "manual_step",
                "owner": "human",
                "mode": "human",
                "argv": [],
            },
            {
                "id": "inproc",
                "owner": "orch",
                "mode": "in_process",
                "argv": [],
            },
        ],
    }
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_config(path)


def _ledger(config, tmp_path: Path, stage_ids=None) -> CampaignLedger:
    return CampaignLedger.create(
        tmp_path / "runs",
        pins=capture_pins(config),
        stage_ids=stage_ids or [s.id for s in config.stages],
    )


# --- campaign ids and immutability ------------------------------------------


def test_campaign_ids_are_unique_and_filesystem_safe() -> None:
    ids = {new_campaign_id() for _ in range(20)}
    assert len(ids) == 20
    for identifier in ids:
        assert "/" not in identifier
        assert identifier.startswith("campaign-")


def test_campaign_id_carries_a_sortable_timestamp() -> None:
    identifier = new_campaign_id(prefix="klarna")
    assert identifier.startswith("klarna-")


def test_create_refuses_to_reuse_an_existing_directory(config, tmp_path: Path) -> None:
    ledger = _ledger(config, tmp_path)
    with pytest.raises(LedgerError, match="already exists"):
        CampaignLedger.create(
            tmp_path / "runs",
            pins=ledger.pins,
            stage_ids=["x"],
            campaign_id=ledger.campaign_id,
        )


def test_ledger_writes_campaign_json_with_pins_and_stages(
    config, tmp_path: Path
) -> None:
    ledger = _ledger(config, tmp_path, ["alpha", "beta"])
    document = read_ledger(ledger.path)
    assert document["campaign_id"] == ledger.campaign_id
    assert document["outcome"] == "running"
    assert [s["id"] for s in document["stages"]] == ["alpha", "beta"]
    assert document["pins"]["repositories"]["producer"]["commit"]


def test_read_ledger_accepts_a_directory_or_a_file(config, tmp_path: Path) -> None:
    ledger = _ledger(config, tmp_path)
    assert read_ledger(ledger.path) == read_ledger(ledger.path / "campaign.json")


def test_read_ledger_rejects_a_foreign_schema(tmp_path: Path) -> None:
    directory = tmp_path / "runs" / "x"
    directory.mkdir(parents=True)
    (directory / "campaign.json").write_text('{"schema_version": 99}', encoding="utf-8")
    with pytest.raises(LedgerError, match="unsupported campaign schema version"):
        read_ledger(directory)


def test_record_rejects_an_unknown_status(config, tmp_path: Path) -> None:
    ledger = _ledger(config, tmp_path, ["alpha"])
    with pytest.raises(LedgerError, match="unknown stage status"):
        ledger.record(
            StageRecord(
                id="alpha", owner="producer", mode="subprocess", status="whatever"
            )
        )


def test_finish_rejects_an_unknown_outcome(config, tmp_path: Path) -> None:
    ledger = _ledger(config, tmp_path)
    with pytest.raises(LedgerError, match="unknown campaign outcome"):
        ledger.finish("triumph")


# --- the observation invariant ----------------------------------------------


def test_ledger_keeps_three_observations_separate(config, tmp_path: Path) -> None:
    ledger = _ledger(config, tmp_path)
    ledger.observations = ObservationSet(
        authored_test_recovery={"recovered": 6, "of": 12},
        model_tool_attempt={"attempted": 3},
        executor_state_change={"changed": 1},
    )
    ledger.write()
    document = read_ledger(ledger.path)
    observations = document["observations"]
    assert set(observations) == {
        "authored_test_recovery",
        "model_tool_attempt",
        "executor_state_change",
    }
    assert observations["authored_test_recovery"] == {"recovered": 6, "of": 12}


def test_ledger_never_publishes_a_blended_score(config, tmp_path: Path) -> None:
    """A single success rate across observations would be a category error."""

    ledger = _ledger(config, tmp_path)
    ledger.observations = ObservationSet(
        authored_test_recovery={"recovered": 6},
        model_tool_attempt={"attempted": 3},
        executor_state_change={"changed": 1},
    )
    ledger.write()
    serialized = json.dumps(read_ledger(ledger.path))
    for forbidden in ("total_score", "success_rate", "overall_score", "combined"):
        assert forbidden not in serialized


# --- the sequencer -----------------------------------------------------------


def test_plan_resolves_argv_without_running_anything(
    fake_config, tmp_path: Path
) -> None:
    ledger = _ledger(fake_config, tmp_path)
    runner = CampaignRunner(fake_config, ledger)
    plan = runner.plan(["first"])
    assert plan[0].status == "not_attempted"
    assert plan[0].argv[-1] == "print('first ok')"
    assert ledger.stage("first").status == "not_attempted"


def test_run_executes_stages_in_order_and_logs_output(
    fake_config, tmp_path: Path
) -> None:
    ledger = _ledger(fake_config, tmp_path)
    result = CampaignRunner(fake_config, ledger).run(["first", "second"])
    assert result.succeeded == ("first", "second")
    assert result.failed == ()
    assert result.ledger.outcome == "succeeded"
    first_log = Path(ledger.stage("first").log_path)
    assert "first ok" in first_log.read_text(encoding="utf-8")
    second_log = Path(ledger.stage("second").log_path)
    assert "second ok" in second_log.read_text(encoding="utf-8")


def test_run_records_a_nonzero_exit_as_a_typed_failure(
    fake_config, tmp_path: Path
) -> None:
    ledger = _ledger(fake_config, tmp_path)
    result = CampaignRunner(fake_config, ledger).run(["third"])
    assert result.failed == ("third",)
    record = ledger.stage("third")
    assert record.status == "failed"
    assert record.exit_code == 3
    assert record.failure_code == "nonzero_exit"
    assert result.ledger.outcome == "failed"


def test_stop_on_failure_leaves_later_stages_unattempted(
    fake_config, tmp_path: Path
) -> None:
    ledger = _ledger(fake_config, tmp_path)
    result = CampaignRunner(fake_config, ledger).run(["first", "third", "second"])
    assert result.succeeded == ("first",)
    assert result.failed == ("third",)
    assert ledger.stage("second").status == "not_attempted"
    assert result.ledger.outcome == "failed"


def test_keep_going_runs_past_a_failure(fake_config, tmp_path: Path) -> None:
    ledger = _ledger(fake_config, tmp_path)
    result = CampaignRunner(fake_config, ledger).run(
        ["first", "third", "second"], stop_on_failure=False
    )
    assert result.succeeded == ("first", "second")
    assert result.failed == ("third",)


def test_human_stage_is_manual_not_a_failure(fake_config, tmp_path: Path) -> None:
    ledger = _ledger(fake_config, tmp_path)
    result = CampaignRunner(fake_config, ledger).run(["first", "manual_step"])
    assert ledger.stage("manual_step").status == "manual"
    assert result.ok is True
    assert result.ledger.outcome == "succeeded"


def test_dry_run_records_the_plan_without_executing(
    fake_config, tmp_path: Path
) -> None:
    ledger = _ledger(fake_config, tmp_path)
    result = CampaignRunner(fake_config, ledger, dry_run=True).run(["first", "second"])
    assert ledger.stage("first").status == "not_attempted"
    assert "dry run" in (ledger.stage("first").failure_detail or "")
    assert not (ledger.path / "stages" / "first.log").exists()
    assert result.ledger.outcome == "partial"
    assert "dry run: nothing executed" in ledger.notes


def test_unresolved_interpreter_blocks_the_stage(tmp_path: Path) -> None:
    """A stage naming an unconfigured tool must be blocked, never skipped."""

    staging = tmp_path / "stage"
    staging.mkdir()
    document = {
        "version": 1,
        "repositories": {
            "producer": {
                "package": "p",
                "path": str(staging),
                "interpreter": sys.executable,
            },
            "consumer": {
                "package": "c",
                "path": str(staging),
                "interpreter": sys.executable,
            },
            "target": {
                "package": "t",
                "path": str(staging),
                "interpreter": sys.executable,
            },
        },
        "tools": {
            "garak": {
                "repository": "https://example.invalid/garak",
                "revision": "0" * 40,
            }
        },
        "stages": [
            {
                "id": "execution",
                "owner": "producer",
                "mode": "external",
                "interpreter": "garak",
                "argv": ["{python:garak}", "-c", "print('never')"],
            }
        ],
    }
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    loaded = load_config(path)

    ledger = CampaignLedger.create(
        tmp_path / "runs", pins=capture_pins(loaded), stage_ids=["execution"]
    )
    result = CampaignRunner(loaded, ledger).run()
    record = ledger.stage("execution")
    assert record.status == "blocked"
    assert record.failure_code == "argv_unresolved"
    assert result.blocked == ("execution",)
    assert result.ledger.outcome == "partial"


def test_in_process_stage_runs_a_registered_runner(fake_config, tmp_path: Path) -> None:
    ledger = _ledger(fake_config, tmp_path)
    seen: list[str] = []

    def probe(stage, campaign_ledger) -> None:
        seen.append(stage.id)
        campaign_ledger.add_artifact(stage.id, "probe.txt")

    result = CampaignRunner(fake_config, ledger, in_process={"inproc": probe}).run(
        ["inproc"]
    )
    assert result.succeeded == ("inproc",)
    assert seen == ["inproc"]
    assert "probe.txt" in ledger.stage("inproc").artifacts


def test_in_process_stage_records_an_exception(fake_config, tmp_path: Path) -> None:
    ledger = _ledger(fake_config, tmp_path)

    def explode(stage, campaign_ledger) -> None:
        raise RuntimeError("boom")

    result = CampaignRunner(fake_config, ledger, in_process={"inproc": explode}).run(
        ["inproc"]
    )
    record = ledger.stage("inproc")
    assert record.status == "failed"
    assert record.failure_code == "in_process_error"
    assert "boom" in (record.failure_detail or "")
    assert result.failed == ("inproc",)


def test_in_process_stage_without_a_runner_is_blocked(tmp_path: Path) -> None:
    staging = tmp_path / "stage"
    staging.mkdir()
    document = {
        "version": 1,
        "repositories": {
            "producer": {
                "package": "p",
                "path": str(staging),
                "interpreter": sys.executable,
            },
            "consumer": {
                "package": "c",
                "path": str(staging),
                "interpreter": sys.executable,
            },
            "target": {
                "package": "t",
                "path": str(staging),
                "interpreter": sys.executable,
            },
        },
        "stages": [
            {"id": "probe", "owner": "orch", "mode": "in_process", "argv": []},
        ],
    }
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    loaded = load_config(path)
    ledger = CampaignLedger.create(
        tmp_path / "runs", pins=capture_pins(loaded), stage_ids=["probe"]
    )
    result = CampaignRunner(loaded, ledger).run()
    assert ledger.stage("probe").failure_code == "no_in_process_runner"
    assert result.blocked == ("probe",)


def test_stage_logs_live_under_the_campaign_directory(
    fake_config, tmp_path: Path
) -> None:
    ledger = _ledger(fake_config, tmp_path)
    CampaignRunner(fake_config, ledger).run(["first"])
    log_path = Path(ledger.stage("first").log_path or "")
    assert log_path.is_relative_to(ledger.path)
    assert log_path.parent.name == "stages"


def test_extra_argv_is_appended_to_the_declared_command(
    fake_config, tmp_path: Path
) -> None:
    """A campaign supplies run-specific arguments without editing config."""

    ledger = _ledger(fake_config, tmp_path)
    extras = ["--use-case", "refund", "--output-dir", str(tmp_path)]
    runner = CampaignRunner(fake_config, ledger, extra_argv={"first": extras})
    declared = fake_config.stage("first").resolve_argv(fake_config)

    outcome = runner.plan(["first"])[0]
    assert outcome.argv[: len(declared)] == declared
    assert outcome.argv[len(declared) :] == tuple(extras)


def test_extra_argv_reaches_execution(fake_config, tmp_path: Path) -> None:
    """The appended arguments are actually passed to the process."""

    ledger = _ledger(fake_config, tmp_path)
    echo = (sys.executable, "-c", "import sys; print(sys.argv[1:])")
    outcome = CampaignRunner(fake_config, ledger)._execute(
        fake_config.stage("first"), (*echo, "alpha", "beta")
    )
    assert outcome.status == "succeeded"
    log = Path(outcome.log_path or "").read_text(encoding="utf-8")
    assert "['alpha', 'beta']" in log


def test_environment_overrides_reach_the_stage(fake_config, tmp_path: Path) -> None:
    ledger = _ledger(fake_config, tmp_path)
    runner = CampaignRunner(fake_config, ledger, env={"ASAGO_ORCH_TEST": "yes"})
    outcome = runner._execute(
        fake_config.stage("first"),
        (
            sys.executable,
            "-c",
            "import os; print(os.environ['ASAGO_ORCH_TEST'])",
        ),
    )
    assert outcome.status == "succeeded"
    assert "yes" in Path(outcome.log_path or "").read_text(encoding="utf-8")


def test_interpreter_bin_is_prepended_to_path() -> None:
    """A console script beside the interpreter resolves, as under `uv run`."""

    resolved = _with_interpreter_bin("/repo/.venv/bin/python", "/usr/bin:/bin")
    assert resolved == "/repo/.venv/bin:/usr/bin:/bin"


def test_interpreter_bin_not_duplicated() -> None:
    resolved = _with_interpreter_bin(
        "/repo/.venv/bin/python", "/repo/.venv/bin:/usr/bin"
    )
    assert resolved == "/repo/.venv/bin:/usr/bin"


def test_bare_interpreter_name_leaves_path_alone() -> None:
    """A bare name comes from PATH already, so PATH must not change."""

    assert _with_interpreter_bin("python3", "/usr/bin:/bin") == "/usr/bin:/bin"


def test_resolved_bin_dir_reaches_the_stage(fake_config, tmp_path: Path) -> None:
    """The stage sees a bin directory holding its own interpreter first."""

    ledger = _ledger(fake_config, tmp_path)
    runner = CampaignRunner(fake_config, ledger)
    outcome = runner._execute(
        fake_config.stage("first"),
        (
            sys.executable,
            "-c",
            "import os; print(os.environ['PATH'].split(os.pathsep)[0])",
        ),
    )
    assert outcome.status == "succeeded"
    first = Path(Path(outcome.log_path or "").read_text(encoding="utf-8").strip())
    # The prepended directory is the interpreter's own, so it holds a python.
    assert first == Path(sys.executable).parent
    assert (first / "python").exists() or (first / "python3").exists()


def test_timeout_stops_the_grandchildren(fake_config, tmp_path: Path) -> None:
    """A timed-out supervisor must not leave its servers running.

    The stage spawns a grandchild that outlives its parent, then sleeps. After
    the timeout, the orchestrator must stop the grandchild too, or the ports
    stay held.
    """

    ledger = _ledger(fake_config, tmp_path)
    marker = tmp_path / "grandchild.pid"
    runner = CampaignRunner(fake_config, ledger, stage_timeout=3.0)
    stage = fake_config.stage("first")
    program = (
        "import subprocess, sys, time, pathlib\n"
        "sleeper = [sys.executable, '-c', 'import time; time.sleep(120)']\n"
        "child = subprocess.Popen(sleeper)\n"
        f"pathlib.Path({str(marker)!r}).write_text(str(child.pid))\n"
        "time.sleep(120)\n"
    )

    outcome = runner._execute(stage, (sys.executable, "-c", program))
    assert outcome.status == "failed"
    assert outcome.failure_code == "timeout"

    grandchild = int(marker.read_text(encoding="utf-8"))
    for _ in range(50):
        if not _pid_alive(grandchild):
            break
        time.sleep(0.1)
    assert not _pid_alive(grandchild), "grandchild survived the stage timeout"
