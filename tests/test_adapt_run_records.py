"""Characterization tests for runs of the six-stage pipeline with an adapt stage.

They drive the same harness as ``test_run_record_identity.py`` over a
configuration that adds ``adapt`` between ``author`` and ``execute``, and pin
the records the new stage, a capability gap, and a source run that predates
``adapt`` leave. The snapshots live apart from the five-stage ones, which this
file leaves as they are. Never regenerate a snapshot to make a case pass; a
changed record is a behaviour change to explain.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from pathlib import Path
from typing import Any

import pytest
import yaml
from adapt_support import FakeCompile
from run_record_harness import (
    TARGET,
    Pipeline,
    Recorded,
    dump,
    fixed_pins,
    load_default_like,
)

from asago_orch.__main__ import _use_case_document
from asago_orch.pins import sha256_file
from asago_orch.run import RunRecord
from asago_orch.run.adapt import make_adapt_runner

# The demo test target is not in the operator's safe-port allowlist.
pytestmark = pytest.mark.usefixtures("allowlist_demo_target")

SNAPSHOT_DIRECTORY = Path(__file__).parent / "snapshots" / "adapt_run_records"

Case = Callable[["AdaptPipeline"], dict[str, Any]]

CASES: dict[str, Case] = {}


class AdaptPipeline(Pipeline):
    """The harness pipeline with an adapt stage, and the one it replaces."""

    def __init__(self, root: Path, **config_options: Any) -> None:
        super().__init__(root, **config_options)
        self.before = (self.config, self.bundle)
        self.config = _with_adapt(self.config)
        self.bundle = self.config.use_case(TARGET)

    def registry(self, *, compile_script: Mapping[str, str] | None = None, **fakes):
        registry = super().registry(**fakes)
        if self.config.has_stage("adapt"):
            registry["adapt"] = make_adapt_runner(
                self.config, self.bundle, adapter_runner=FakeCompile(compile_script)
            )
        return registry

    def new_run(
        self, run_id: str, *, reused_from: str | None = None, persist: bool = True
    ) -> RunRecord:
        tools = ("garak",) if self.config.has_stage("adapt") else ()
        return RunRecord.create(
            self.root / "runs",
            pins=fixed_pins(self.config),
            config_digest=sha256_file(self.config.source),
            stage_ids=[stage.id for stage in self.config.stages],
            run_id=run_id,
            reused_from=reused_from,
            target={"key": TARGET},
            use_case=_use_case_document(self.bundle),
            persist=persist,
            tools=tools,
        )

    def go_before_adapt(self, run_id: str, **options: Any) -> Recorded:
        """Run the pipeline as it was before the adapt stage existed."""

        with self._before_adapt():
            return self.go(run_id, **options)

    @contextmanager
    def _before_adapt(self) -> Iterator[None]:
        after = (self.config, self.bundle)
        self.config, self.bundle = self.before
        try:
            yield
        finally:
            self.config, self.bundle = after


def _with_adapt(config):
    document = yaml.safe_load(config.source.read_text(encoding="utf-8"))
    document["default_tools"] = ["garak"]
    document["tools"]["garak"]["adapter"] = "asago-bundle-garak"
    stages = document["stages"]
    for stage in stages:
        if stage["id"] == "execute":
            stage["reads"] = ["author", "adapt"]
    position = next(i for i, stage in enumerate(stages) if stage["id"] == "execute")
    stages.insert(
        position,
        {"id": "adapt", "owner": "orch", "mode": "in_process", "reads": ["author"]},
    )
    path = config.source.with_name("projects.adapt.yaml")
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_default_like(path)


def case(function: Case) -> Case:
    CASES[function.__name__.removeprefix("case_")] = function
    return function


@case
def case_adapt_full_success(pipe: AdaptPipeline) -> dict[str, Any]:
    pipe.go("run-1")
    return pipe.snapshot()


@case
def case_adapt_capability_gap_passes_through_execute(
    pipe: AdaptPipeline,
) -> dict[str, Any]:
    pipe.go("run-1", pipe.registry(compile_script={"B": "gap"}))
    return pipe.snapshot()


@case
def case_adapt_every_package_a_gap(pipe: AdaptPipeline) -> dict[str, Any]:
    gaps = {name: "gap" for name in ("A", "B", "C")}
    pipe.go("run-1", pipe.registry(compile_script=gaps))
    return pipe.snapshot()


@case
def case_adapt_item_failure_is_partial(pipe: AdaptPipeline) -> dict[str, Any]:
    pipe.go("run-1", pipe.registry(compile_script={"B": "error"}))
    return pipe.snapshot()


@case
def case_adapt_gap_beside_a_launcher_failure(pipe: AdaptPipeline) -> dict[str, Any]:
    registry = pipe.registry(compile_script={"B": "gap"}, launcher={"C": "crash"})
    pipe.go("run-1", registry)
    return pipe.snapshot()


@case
def case_adapt_plan_names_the_adapter_and_the_template(
    pipe: AdaptPipeline,
) -> dict[str, Any]:
    return pipe.snapshot(plan=pipe.plan(pipe.registry()))


@case
def case_pre_adapt_run_rescored_leaves_adapt_not_attempted(
    pipe: AdaptPipeline,
) -> dict[str, Any]:
    pipe.go_before_adapt("run-1")
    pipe.go("run-2", reuse_from="run-1", from_stage="score")
    return pipe.snapshot()


@case
def case_pre_adapt_run_resumed_from_adapt(pipe: AdaptPipeline) -> dict[str, Any]:
    pipe.go_before_adapt("run-1")
    pipe.go("run-2", reuse_from="run-1", from_stage="adapt")
    return pipe.snapshot()


@case
def case_pre_adapt_run_resumed_from_execute_is_refused(
    pipe: AdaptPipeline,
) -> dict[str, Any]:
    pipe.go_before_adapt("run-1")
    pipe.go("run-2", reuse_from="run-1", from_stage="execute")
    return pipe.snapshot()


@case
def case_run_with_adapt_resumed_from_execute(pipe: AdaptPipeline) -> dict[str, Any]:
    pipe.go("run-1", pipe.registry(compile_script={"B": "gap"}))
    pipe.go("run-2", reuse_from="run-1", from_stage="execute")
    return pipe.snapshot()


def build(name: str, root: Path) -> dict[str, Any]:
    """Run one case in ``root`` and return its normalized snapshot."""

    return CASES[name](AdaptPipeline(root))


def snapshot_path(name: str) -> Path:
    return SNAPSHOT_DIRECTORY / f"{name}.json"


@pytest.mark.parametrize("name", sorted(CASES))
def test_adapt_run_records_match_the_committed_snapshot(
    name: str, tmp_path: Path
) -> None:
    snapshot = build(name, tmp_path)

    path = snapshot_path(name)
    assert path.is_file(), f"no committed snapshot for case {name}"
    assert dump(snapshot) == path.read_text(encoding="utf-8")


def test_every_adapt_snapshot_belongs_to_a_case() -> None:
    names = {path.stem for path in SNAPSHOT_DIRECTORY.glob("*.json")}

    assert names == set(CASES)
