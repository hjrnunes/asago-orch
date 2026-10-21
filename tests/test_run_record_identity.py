"""Characterization tests: what ``RunRunner`` writes for each way a stage ends.

Each case drives the runner end to end and compares the normalized run
manifest, every ``stage.json``, the stage logs and the documents the stage
fingerprints hash with a committed snapshot in ``tests/snapshots/run_records``.
A refactor of the runner or of the in-process stage interface must leave every
snapshot as it is. Never regenerate a snapshot to make a case pass; a changed
record is a behaviour change to explain.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
from run_record_harness import SNAPSHOT_DIRECTORY, Pipeline, dump

from asago_orch.run.interrupt import StageInterrupted

# The demo test target is not in the operator's safe-port allowlist.
pytestmark = pytest.mark.usefixtures("allowlist_demo_target")

Case = Callable[[Pipeline], dict[str, Any]]

CASES: dict[str, Case] = {}


def case(function: Case) -> Case:
    CASES[function.__name__.removeprefix("case_")] = function
    return function


def _all_fail() -> dict[str, str]:
    return {"A": "crash", "B": "preflight", "C": "crash"}


@case
def case_full_success(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1")
    return pipe.snapshot()


@case
def case_author_partial(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1")
    return pipe.snapshot()


@case
def case_author_all_fail_stops(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1")
    return pipe.snapshot()


@case
def case_author_all_fail_keep_going(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1", stop_on_failure=False)
    return pipe.snapshot()


@case
def case_author_interrupted_mid_foreach(pipe: Pipeline) -> dict[str, Any]:
    # Launch 1 is generate; launches 2 and 3 are author items A and B.
    pipe.go("run-1", launch_fault_at=3)
    return pipe.snapshot()


@case
def case_generate_interrupted(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1", launch_fault_at=1)
    return pipe.snapshot()


@case
def case_discover_capture_failure(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1", pipe.registry(discover={"capture_exit": 4}))
    return pipe.snapshot()


@case
def case_discover_start_failure(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1", pipe.registry(discover={"start_exit": 2}))
    return pipe.snapshot()


@case
def case_discover_stop_failure(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1", pipe.registry(discover={"stop_exit": 5}))
    return pipe.snapshot()


@case
def case_discover_interrupted(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1", pipe.registry(discover={"interrupt_at": "mcp"}))
    return pipe.snapshot()


@case
def case_discover_unexpected_exception(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1", pipe.registry(discover={"raise_at": "capture"}))
    return pipe.snapshot()


@case
def case_execute_partial(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1", pipe.registry(launcher={"B": "preflight"}))
    return pipe.snapshot()


@case
def case_execute_all_fail(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1", pipe.registry(launcher=_all_fail()))
    return pipe.snapshot()


@case
def case_execute_interrupted_after_first_item(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1", pipe.registry(launcher={"B": "interrupt"}))
    return pipe.snapshot()


@case
def case_execute_launcher_exception(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1", pipe.registry(launcher={"B": "explode"}))
    return pipe.snapshot()


@case
def case_execute_garak_runtime_missing(pipe: Pipeline) -> dict[str, Any]:
    pipe.config.tools["garak"].interpreter.unlink()
    pipe.go("run-1")
    return pipe.snapshot()


@case
def case_score_crash(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1", pipe.registry(score=pipe.stand_in("crash")))
    return pipe.snapshot()


@case
def case_score_config_error(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1", pipe.registry(score=pipe.stand_in("config")))
    return pipe.snapshot()


@case
def case_score_interrupted_with_items(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1", pipe.registry(score=pipe.stand_in("interrupt")))
    return pipe.snapshot()


@case
def case_score_interrupted_bare(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1", pipe.registry(score=pipe.stand_in("bare_interrupt")))
    return pipe.snapshot()


@case
def case_score_fingerprint_hooks_raise(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1", pipe.registry(score=pipe.stand_in(hooks_raise=True)))
    return pipe.snapshot()


@case
def case_score_declares_a_code_repository(pipe: Pipeline) -> dict[str, Any]:
    stand_in = pipe.stand_in(fingerprint_repositories=("producer",))
    pipe.go("run-1", pipe.registry(score=stand_in))
    return pipe.snapshot()


@case
def case_missing_runner_is_recorded(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1")
    return pipe.snapshot()


@case
def case_dry_run_records_every_stage_as_not_attempted(
    pipe: Pipeline,
) -> dict[str, Any]:
    pipe.go("run-1", runner_options={"dry_run": True})
    return pipe.snapshot()


@case
def case_plan_resolves_every_command(pipe: Pipeline) -> dict[str, Any]:
    return pipe.snapshot(plan=pipe.plan(pipe.registry()))


@case
def case_plan_blocks_an_in_process_stage_without_a_runner(
    pipe: Pipeline,
) -> dict[str, Any]:
    return pipe.snapshot(plan=pipe.plan(pipe.registry()))


@case
def case_plan_reports_a_planner_dependency_error(pipe: Pipeline) -> dict[str, Any]:
    stand_in = pipe.stand_in(plan_error=True)
    return pipe.snapshot(plan=pipe.plan(pipe.registry(score=stand_in)))


@case
def case_reuse_from_execute(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1")
    pipe.go("run-2", reuse_from="run-1", from_stage="execute")
    return pipe.snapshot()


@case
def case_reuse_saved_files_from_score(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1")
    pipe.go("run-2", reuse_from="run-1", from_stage="score")
    return pipe.snapshot()


@case
def case_reuse_refuses_a_failed_source(pipe: Pipeline) -> dict[str, Any]:
    pipe.go("run-1")
    pipe.go("run-2", reuse_from="run-1", from_stage="execute")
    return pipe.snapshot()


@case
def case_loop_guard_blocks_the_third_identical_failure(
    pipe: Pipeline,
) -> dict[str, Any]:
    for run_id in ("run-1", "run-2", "run-3"):
        pipe.go(run_id, pipe.registry(launcher=_all_fail()))
    return pipe.snapshot()


@case
def case_loop_guard_retry_records_the_override(pipe: Pipeline) -> dict[str, Any]:
    for run_id in ("run-1", "run-2"):
        pipe.go(run_id, pipe.registry(launcher=_all_fail()))
    pipe.go(
        "run-3", pipe.registry(launcher=_all_fail()), runner_options={"retry": True}
    )
    return pipe.snapshot()


CASE_OPTIONS: dict[str, dict[str, Any]] = {
    "missing_runner_is_recorded": {"with_report": True},
    "plan_blocks_an_in_process_stage_without_a_runner": {"with_report": True},
    "author_partial": {"failing": ("B",)},
    "author_all_fail_stops": {"failing": ("A", "B", "C")},
    "author_all_fail_keep_going": {"failing": ("A", "B", "C")},
    "reuse_refuses_a_failed_source": {"failing": ("A", "B", "C")},
}


def build(name: str, root: Path) -> dict[str, Any]:
    """Run one case in ``root`` and return its normalized snapshot."""

    return CASES[name](Pipeline(root, **CASE_OPTIONS.get(name, {})))


def snapshot_path(name: str) -> Path:
    return SNAPSHOT_DIRECTORY / f"{name}.json"


@pytest.mark.parametrize("name", sorted(CASES))
def test_run_records_match_the_committed_snapshot(name: str, tmp_path: Path) -> None:
    snapshot = build(name, tmp_path)

    path = snapshot_path(name)
    assert path.is_file(), f"no committed snapshot for case {name}"
    assert dump(snapshot) == path.read_text(encoding="utf-8")


def test_every_snapshot_belongs_to_a_case() -> None:
    names = {path.stem for path in SNAPSHOT_DIRECTORY.glob("*.json")}

    assert names == set(CASES)


def test_a_foreach_interruption_reaches_the_caller_unchanged(tmp_path: Path) -> None:
    recorded = Pipeline(tmp_path).go("run-1", launch_fault_at=3)

    assert isinstance(recorded.exception, StageInterrupted)
    assert not hasattr(recorded.exception, "items")
    assert [item["id"] for item in recorded.run.stage("author").items] == ["A", "B"]
