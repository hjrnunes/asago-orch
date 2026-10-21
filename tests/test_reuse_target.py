"""A run reuses a saved run only when both name the same use case (D405).

Stage copying verifies output digests, which show the files are intact but not
that they belong to the requested use case. A copied stage that read the
target also needs the same target.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from stage_doubles import FunctionStage
from test_cli_target_mode import PACKAGES, Pipeline
from test_execute import TARGET
from test_execute_adapt import _author, _score

import asago_orch.__main__ as cli
from asago_orch.config import Foreach, Stage, load_config
from asago_orch.run.target_mode_policy import recorded_target_readers, target_readers

# The demo test target is not in the operator's safe-port allowlist.
pytestmark = pytest.mark.usefixtures("allowlist_demo_target")

OTHER = "airbnb"
# A second use case on the source run's target.
SIBLING = f"{TARGET}-disputes"
STAGES = ("author", "adapt", "execute", "score")
TWIN = ("--target-mode", "twin", "--from", "adapt", "--reuse", "src")


class ScoredPipeline(Pipeline):
    """The target-mode pipeline with a score stage and two more use cases.

    ``OTHER`` is a use case of its own target; ``SIBLING`` shares ``TARGET``.
    Author takes the target's runtime contract, as the shipped author does, so
    it reads the target; adapt compiles for Garak only, so it does not.
    """

    def __init__(self, tmp_path: Path, *, author_reads_target: bool = True) -> None:
        super().__init__(tmp_path)
        self.set_author_reads_target(author_reads_target)
        data = self.config.target_root.parent
        _copy_use_case(data, TARGET, OTHER, target=OTHER)
        _copy_target(data, TARGET, OTHER)
        _copy_use_case(data, TARGET, SIBLING, target=TARGET)

    def registry(self, config, bundle, **options: Any):
        registry = super().registry(config, bundle, **options)
        registry["score"] = FunctionStage(_score)
        return registry

    def set_author_reads_target(self, reads: bool) -> None:
        """Give author the target's runtime contract as an input, or take it away."""

        document = yaml.safe_load(self.config.source.read_text(encoding="utf-8"))
        author = next(s for s in document["stages"] if s["id"] == "author")
        author["target_inputs"] = ["runtime_contract"] if reads else []
        self.config.source.write_text(yaml.safe_dump(document), encoding="utf-8")
        self.config = load_config(self.config.source)

    def edit_source(self, **changes: Any) -> None:
        """Rewrite fields of the source record, as an older or other run left it."""

        path = self.runs / "src" / "run.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        for key, value in changes.items():
            if value is _ABSENT:
                document.pop(key, None)
            else:
                document[key] = value
        path.write_text(json.dumps(document), encoding="utf-8")

    def run_for(self, use_case: str, run_id: str, *extra: str) -> int:
        # ``--target ID`` selects the use case of that id.
        return self.run("--run-id", run_id, "--target", use_case, *extra)

    def retarget(self, use_case: str, target: str) -> None:
        manifest = self.config.use_case_root / use_case / "use-case.yaml"
        entry = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        manifest.write_text(yaml.safe_dump({**entry, "target": target}), "utf-8")


def _copy_use_case(data: Path, source: str, name: str, *, target: str) -> None:
    root = data / "use-cases"
    shutil.copytree(root / source, root / name)
    manifest = root / name / "use-case.yaml"
    entry = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    manifest.write_text(
        yaml.safe_dump({**entry, "use_case": name, "target": target}), "utf-8"
    )


def _copy_target(data: Path, source: str, name: str) -> None:
    root = data / "targets"
    shutil.copytree(root / source, root / name)
    manifest = root / name / "target.yaml"
    entry = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    manifest.write_text(yaml.safe_dump({**entry, "target": name}), "utf-8")


_ABSENT = object()


def _saved(built: ScoredPipeline, monkeypatch: pytest.MonkeyPatch) -> ScoredPipeline:
    monkeypatch.setattr(cli, "default_registry", built.registry)
    assert built.run_for(TARGET, "src") == 0
    built.calls.clear()
    return built


@pytest.fixture
def scored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ScoredPipeline:
    return _saved(ScoredPipeline(tmp_path), monkeypatch)


@pytest.fixture
def garak_only(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ScoredPipeline:
    """A saved run whose only target readers are execute and score."""

    return _saved(ScoredPipeline(tmp_path, author_reads_target=False), monkeypatch)


def _refuse(
    pipeline: ScoredPipeline, message: str, *extra: str, use_case: str = OTHER
) -> None:
    with pytest.raises(SystemExit, match=message):
        pipeline.run_for(use_case, "resumed", *extra)

    assert not (pipeline.runs / "resumed").exists()
    assert pipeline.calls == []


def _drop_use_case(pipeline: ScoredPipeline) -> None:
    """Rewrite the source record as a run from before use cases wrote it."""

    path = pipeline.runs / "src" / "run.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    del document["use_case"]
    path.write_text(json.dumps(document), encoding="utf-8")


@pytest.mark.parametrize("stage", STAGES)
@pytest.mark.parametrize("use_case", [OTHER, SIBLING])
def test_reuse_from_every_boundary_refuses_another_use_case(
    scored: ScoredPipeline, stage: str, use_case: str
) -> None:
    _refuse(
        scored,
        f"error: cannot reuse run 'src': its use case is '{TARGET}' and this "
        f"run's is '{use_case}'",
        "--from",
        stage,
        "--reuse",
        "src",
        use_case=use_case,
    )


@pytest.mark.parametrize("stage", STAGES)
def test_reuse_from_every_boundary_accepts_the_same_use_case(
    scored: ScoredPipeline, stage: str
) -> None:
    assert scored.run_for(TARGET, "resumed", "--from", stage, "--reuse", "src") == 0

    assert scored.document("resumed")["reused_from"] == "src"


def test_a_use_case_that_names_another_target_reuses_what_did_not_read_it(
    scored: ScoredPipeline,
) -> None:
    scored.retarget(TARGET, OTHER)

    assert scored.run_for(TARGET, "resumed", "--from", "author", "--reuse", "src") == 0


@pytest.mark.parametrize("stage", ["adapt", "execute", "score"])
def test_a_use_case_that_names_another_target_cannot_reuse_its_author_output(
    scored: ScoredPipeline, stage: str
) -> None:
    scored.retarget(TARGET, OTHER)

    _refuse(
        scored,
        f"its target is '{TARGET}' and this run's is '{OTHER}'; its author "
        "output belongs to its target",
        "--from",
        stage,
        "--reuse",
        "src",
        use_case=TARGET,
    )


def test_the_source_record_decides_when_the_config_no_longer_names_the_input(
    scored: ScoredPipeline,
) -> None:
    # The source author recorded the target's runtime contract as an input.
    scored.set_author_reads_target(False)
    scored.retarget(TARGET, OTHER)

    _refuse(
        scored,
        "its author output belongs to its target",
        "--from",
        "adapt",
        "--reuse",
        "src",
        use_case=TARGET,
    )


def test_a_garak_adapt_output_is_reused_under_another_target(
    garak_only: ScoredPipeline,
) -> None:
    garak_only.retarget(TARGET, OTHER)

    assert (
        garak_only.run_for(TARGET, "resumed", "--from", "execute", "--reuse", "src")
        == 0
    )


@pytest.mark.parametrize(
    "tools",
    [["midojo"], ["garak", "midojo"], _ABSENT],
    ids=["midojo", "garak-and-midojo", "no-tools-recorded"],
)
def test_a_source_adapt_that_compiled_for_midojo_needs_the_same_target(
    garak_only: ScoredPipeline, tools: Any
) -> None:
    # This run selects Garak; the source run's adapt read the target's domain.
    garak_only.edit_source(tools=tools)
    garak_only.retarget(TARGET, OTHER)

    _refuse(
        garak_only,
        "its adapt output belongs to its target",
        "--from",
        "execute",
        "--reuse",
        "src",
        use_case=TARGET,
    )


def test_a_source_adapt_that_compiled_for_midojo_reuses_under_the_same_target(
    garak_only: ScoredPipeline,
) -> None:
    garak_only.edit_source(tools=["midojo"])

    assert (
        garak_only.run_for(TARGET, "resumed", "--from", "execute", "--reuse", "src")
        == 0
    )


def test_a_source_without_a_readable_stage_record_counts_as_a_reader(
    garak_only: ScoredPipeline,
) -> None:
    (garak_only.runs / "src" / "stages" / "author" / "stage.json").write_text(
        "{broken", encoding="utf-8"
    )
    garak_only.retarget(TARGET, OTHER)

    _refuse(
        garak_only,
        "its author output belongs to its target",
        "--from",
        "adapt",
        "--reuse",
        "src",
        use_case=TARGET,
    )


def test_a_record_from_before_use_cases_reads_its_target_as_the_use_case(
    scored: ScoredPipeline,
) -> None:
    _drop_use_case(scored)

    assert scored.run_for(TARGET, "accepted", "--from", "score", "--reuse", "src") == 0
    scored.calls.clear()
    _refuse(
        scored,
        f"its use case is '{TARGET}' and this run's is '{SIBLING}'",
        "--from",
        "score",
        "--reuse",
        "src",
        use_case=SIBLING,
    )


def test_a_twin_run_refuses_a_saved_run_of_another_use_case(
    scored: ScoredPipeline,
) -> None:
    _refuse(
        scored,
        f"its use case is '{TARGET}' and this run's is '{OTHER}'",
        *TWIN,
    )


def test_a_twin_run_reuses_a_saved_run_of_its_use_case(scored: ScoredPipeline) -> None:
    assert scored.run_for(TARGET, "twin-1", *TWIN) == 0

    assert scored.document("twin-1")["target_mode"] == "twin"


def test_a_source_that_records_no_use_case_is_refused(scored: ScoredPipeline) -> None:
    path = scored.runs / "src" / "run.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    document["target"] = None
    document["use_case"] = None
    path.write_text(json.dumps(document), encoding="utf-8")

    with pytest.raises(
        SystemExit, match="error: cannot reuse run 'src': it records no use case"
    ):
        scored.run_for(TARGET, "resumed", "--from", "adapt", "--reuse", "src")

    assert not (scored.runs / "resumed").exists()
    assert scored.calls == []


# --- a chain of reuses --------------------------------------------------------


def _relay(pipeline: ScoredPipeline, from_stage: str) -> None:
    """Reuse ``src`` on its own target as ``mid``, then forget the calls."""

    assert pipeline.run_for(TARGET, "mid", "--from", from_stage, "--reuse", "src") == 0
    pipeline.calls.clear()


def test_a_reuse_chain_cannot_carry_author_output_to_another_target(
    scored: ScoredPipeline,
) -> None:
    # After the drift, mid records its copied author without the runtime
    # contract, so only src's record shows that the output read the target.
    scored.set_author_reads_target(False)
    _relay(scored, "adapt")
    scored.retarget(TARGET, OTHER)

    _refuse(
        scored,
        "cannot reuse run 'mid': its target is "
        f"'{TARGET}' and this run's is '{OTHER}'; its author output belongs to "
        "its target",
        "--from",
        "adapt",
        "--reuse",
        "mid",
        use_case=TARGET,
    )


def test_a_reuse_chain_cannot_carry_midojo_adapt_output_to_another_target(
    garak_only: ScoredPipeline,
) -> None:
    # src compiled for MiDojo; mid selects Garak, so its record of the copied
    # adapt does not show that the output read the target's domain.
    garak_only.edit_source(tools=["midojo"])
    _relay(garak_only, "execute")
    garak_only.retarget(TARGET, OTHER)

    _refuse(
        garak_only,
        "cannot reuse run 'mid': its target is "
        f"'{TARGET}' and this run's is '{OTHER}'; its adapt output belongs to "
        "its target",
        "--from",
        "execute",
        "--reuse",
        "mid",
        use_case=TARGET,
    )


@pytest.mark.parametrize("from_stage", ["adapt", "execute"])
def test_a_reuse_chain_on_one_target_is_accepted(
    scored: ScoredPipeline, from_stage: str
) -> None:
    scored.set_author_reads_target(False)
    _relay(scored, from_stage)

    assert (
        scored.run_for(TARGET, "resumed", "--from", from_stage, "--reuse", "mid") == 0
    )
    assert scored.document("resumed")["reused_from"] == "mid"


def test_a_reuse_chain_whose_producer_did_not_read_the_target_crosses_targets(
    garak_only: ScoredPipeline,
) -> None:
    _relay(garak_only, "execute")
    garak_only.retarget(TARGET, OTHER)

    assert (
        garak_only.run_for(TARGET, "resumed", "--from", "execute", "--reuse", "mid")
        == 0
    )


def _remove_source(runs: Path) -> None:
    shutil.rmtree(runs / "src")


def _break_source_record(runs: Path) -> None:
    (runs / "src" / "run.json").write_text("{broken", encoding="utf-8")


def _break_source_stage(runs: Path) -> None:
    (runs / "src" / "stages" / "author" / "stage.json").write_text(
        "{broken", encoding="utf-8"
    )


def _drop_reuse_link(runs: Path) -> None:
    path = runs / "mid" / "stages" / "author" / "stage.json"
    record = json.loads(path.read_text(encoding="utf-8"))
    record["reused_from"] = None
    path.write_text(json.dumps(record), encoding="utf-8")


def _drop_source_stage(runs: Path) -> None:
    path = runs / "src" / "run.json"
    document = json.loads(path.read_text(encoding="utf-8"))
    del document["stages"]["author"]
    path.write_text(json.dumps(document), encoding="utf-8")


@pytest.mark.parametrize(
    "breakage",
    [
        _remove_source,
        _break_source_record,
        _break_source_stage,
        _drop_reuse_link,
        _drop_source_stage,
    ],
    ids=[
        "source-run-missing",
        "source-record-unreadable",
        "source-stage-unreadable",
        "reused-without-link",
        "source-without-the-stage",
    ],
)
def test_a_broken_reuse_chain_counts_as_a_reader(
    garak_only: ScoredPipeline, breakage: Any
) -> None:
    # Followed intact, this chain would cross targets (see the test above).
    _relay(garak_only, "execute")
    breakage(garak_only.runs)
    garak_only.retarget(TARGET, OTHER)

    _refuse(
        garak_only,
        "its author output belongs to its target",
        "--from",
        "execute",
        "--reuse",
        "mid",
        use_case=TARGET,
    )


def _reused_stage(
    runs: Path, run_id: str, link: Any, *, stage: str = "generate"
) -> tuple[Path, dict[str, Any]]:
    """Write a run that reused ``stage`` over ``link``; return its root and record.

    Without a link, the run produced ``stage`` and recorded no inputs.
    """

    root = runs / run_id
    stage_dir = root / "stages" / stage
    stage_dir.mkdir(parents=True)
    record: dict[str, Any] = {"status": "succeeded", "inputs": []}
    if link is not None:
        record.update(status="reused", reused_from=link)
    (stage_dir / "stage.json").write_text(json.dumps(record), "utf-8")
    document: dict[str, Any] = {
        "schema_version": 1,
        "run_id": run_id,
        "stages": {stage: "reused"},
        "target": {"id": "klarna", "root": str(runs.parent / "targets")},
    }
    (root / "run.json").write_text(json.dumps(document), "utf-8")
    return root, document


def _link(run_id: str, stage: str = "generate") -> dict[str, Any]:
    return {"run_id": run_id, "stage": stage}


def test_a_reuse_cycle_counts_as_a_reader(tmp_path: Path) -> None:
    runs = tmp_path / "runs"
    root, document = _reused_stage(runs, "a", _link("b"))
    _reused_stage(runs, "b", _link("a"))

    assert recorded_target_readers(root, document, ["generate"]) == {"generate"}


def test_a_run_that_reuses_itself_counts_as_a_reader(tmp_path: Path) -> None:
    root, document = _reused_stage(tmp_path / "runs", "a", _link("a"))

    assert recorded_target_readers(root, document, ["generate"]) == {"generate"}


@pytest.mark.parametrize(
    "link",
    [
        _link("../a"),
        _link(""),
        _link("b", stage="author"),
        {"stage": "generate"},
        "b",
    ],
    ids=["path", "empty-id", "other-stage", "no-run-id", "not-a-mapping"],
)
def test_a_reuse_link_that_names_no_sibling_run_counts_as_a_reader(
    tmp_path: Path, link: Any
) -> None:
    runs = tmp_path / "runs"
    root, document = _reused_stage(runs, "c", link)
    # Producers that did not read the target, beside the run and above it.
    _reused_stage(runs, "b", None)
    _reused_stage(tmp_path, "a", None)

    assert recorded_target_readers(root, document, ["generate"]) == {"generate"}


@pytest.mark.parametrize(
    ("relative", "reads"),
    [
        ("targets/klarna/runtime-contract.json", True),
        ("use-cases/klarna/use-case.txt", False),
    ],
)
def test_the_producing_run_two_reuses_back_decides(
    tmp_path: Path, relative: str, reads: bool
) -> None:
    runs = tmp_path / "runs"
    root, document = _reused_stage(runs, "c", _link("b"))
    _reused_stage(runs, "b", _link("a"))
    producer, _ = _reused_stage(runs, "a", None)
    record = {"status": "succeeded", "inputs": [_bundle_input(tmp_path / relative)]}
    (producer / "stages" / "generate" / "stage.json").write_text(
        json.dumps(record), "utf-8"
    )

    assert recorded_target_readers(root, document, ["generate"]) == (
        {"generate"} if reads else set()
    )


# --- the rule on its own ---------------------------------------------------


def _check(
    run_use_case: str | None,
    source_use_case: str | None,
    *,
    run_target: str | None = TARGET,
    source_target: str | None = TARGET,
    reused: tuple[str, ...] = ("discover",),
    readers: frozenset[str] = frozenset({"discover", "author", "execute"}),
) -> None:
    from asago_orch.run.target_mode_policy import check_reuse_use_case

    check_reuse_use_case(
        run_use_case=run_use_case,
        run_target=run_target,
        source_use_case=source_use_case,
        source_target=source_target,
        source_id="s",
        reused=reused,
        readers=readers,
    )


def test_the_same_use_case_passes() -> None:
    _check(TARGET, TARGET)


def test_another_use_case_names_both() -> None:
    from asago_orch.config import ConfigError

    with pytest.raises(
        ConfigError,
        match=f"cannot reuse run 's': its use case is '{TARGET}' and this run's is "
        f"'{SIBLING}'",
    ):
        _check(SIBLING, TARGET)


def test_a_source_without_a_use_case_is_refused_for_any_requested_use_case() -> None:
    from asago_orch.config import ConfigError

    with pytest.raises(
        ConfigError, match="cannot reuse run 's': it records no use case"
    ):
        _check(TARGET, None)


def test_a_run_that_names_no_use_case_cannot_reuse_a_use_case_run() -> None:
    from asago_orch.config import ConfigError

    with pytest.raises(
        ConfigError,
        match=f"its use case is '{TARGET}' and this run names no use case",
    ):
        _check(None, TARGET)


READERS = frozenset({"discover", "author", "adapt", "execute"})


@pytest.mark.parametrize("reader", sorted(READERS))
def test_a_reused_stage_that_read_the_target_needs_the_same_target(
    reader: str,
) -> None:
    from asago_orch.config import ConfigError

    with pytest.raises(ConfigError, match=f"its {reader} output belongs to"):
        _check(
            TARGET,
            TARGET,
            run_target=OTHER,
            reused=("generate", reader),
            readers=READERS,
        )


@pytest.mark.parametrize("reader", sorted(READERS))
def test_a_reused_stage_that_read_the_target_passes_with_the_same_target(
    reader: str,
) -> None:
    _check(TARGET, TARGET, reused=("generate", reader), readers=READERS)


def test_reused_stages_that_did_not_read_the_target_ignore_it() -> None:
    _check(
        TARGET,
        TARGET,
        run_target=OTHER,
        reused=("generate", "adapt"),
        readers=frozenset({"discover", "author", "execute"}),
    )


# --- a stage after score ----------------------------------------------------


def _report(stage, ledger) -> None:
    (ledger.stage_output_dir(stage.id) / "report.txt").write_text("reported\n")


class ReportPipeline(ScoredPipeline):
    """Author, score, and a stage after score; score is the only target reader."""

    def __init__(self, tmp_path: Path) -> None:
        super().__init__(tmp_path, author_reads_target=False)
        document = yaml.safe_load(self.config.source.read_text(encoding="utf-8"))
        author = next(s for s in document["stages"] if s["id"] == "author")
        document["stages"] = [
            author,
            {
                "id": "score",
                "owner": "orch",
                "mode": "in_process",
                "reads": ["author"],
                "settings": {"gold_sets": {TARGET: {}}},
            },
            {"id": "report", "owner": "orch", "mode": "in_process", "reads": ["score"]},
        ]
        self.config.source.write_text(yaml.safe_dump(document), encoding="utf-8")
        self.config = load_config(self.config.source)

    def registry(self, config, bundle, **options: Any):
        return {
            "author": FunctionStage(_author(PACKAGES)),
            "score": FunctionStage(_score),
            "report": FunctionStage(_report),
        }


@pytest.fixture
def reported(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ReportPipeline:
    return _saved(ReportPipeline(tmp_path), monkeypatch)


def test_a_stage_after_score_refuses_score_output_of_another_target(
    reported: ReportPipeline,
) -> None:
    reported.retarget(TARGET, OTHER)

    _refuse(
        reported,
        f"its target is '{TARGET}' and this run's is '{OTHER}'; its score "
        "output belongs to its target",
        "--from",
        "report",
        "--reuse",
        "src",
        use_case=TARGET,
    )


def test_a_stage_after_score_reuses_score_output_of_the_same_target(
    reported: ReportPipeline,
) -> None:
    assert (
        reported.run_for(TARGET, "resumed", "--from", "report", "--reuse", "src") == 0
    )


def test_score_reruns_under_another_target_when_only_author_is_copied(
    reported: ReportPipeline,
) -> None:
    reported.retarget(TARGET, OTHER)

    assert reported.run_for(TARGET, "resumed", "--from", "score", "--reuse", "src") == 0


# --- which stages read the target ------------------------------------------

SHIPPED = Path(__file__).resolve().parents[1] / "config" / "projects.yaml"


@pytest.mark.parametrize(
    ("tools", "expected"),
    [
        (("garak",), {"discover", "author", "execute", "score"}),
        (("midojo",), {"discover", "author", "adapt", "execute", "score"}),
        (("garak", "midojo"), {"discover", "author", "adapt", "execute", "score"}),
    ],
)
def test_the_shipped_stages_that_read_the_target(
    tools: tuple[str, ...], expected: set[str]
) -> None:
    config = load_config(SHIPPED, overrides={})

    assert target_readers(config.stages, {}, tools) == expected


def test_a_stage_arg_that_names_a_target_file_makes_its_stage_a_reader() -> None:
    config = load_config(SHIPPED, overrides={})
    extra = {"generate": ["--runtime-contract", "{target:runtime_contract}"]}

    assert "generate" in target_readers(config.stages, extra, ("garak",))


@pytest.mark.parametrize(
    "foreach",
    [
        Foreach(glob="{target:runtime_contract}"),
        Foreach(
            glob="{input:generate}/*.yaml", finalize=("{target:runtime_contract}",)
        ),
    ],
    ids=["glob", "finalize"],
)
def test_a_foreach_template_that_names_a_target_file_makes_its_stage_a_reader(
    foreach: Foreach,
) -> None:
    stage = Stage(
        id="author", owner="consumer", mode="subprocess", argv=("x",), foreach=foreach
    )

    assert target_readers((stage,), {}, ()) == {"author"}


def _source(
    tmp_path: Path, inputs: Any, *, target: Any = _ABSENT, stage: str = "generate"
) -> tuple[Path, dict[str, Any]]:
    root = tmp_path / "src"
    stage_dir = root / "stages" / stage
    stage_dir.mkdir(parents=True)
    (stage_dir / "stage.json").write_text(json.dumps({"inputs": inputs}), "utf-8")
    document: dict[str, Any] = {
        "stages": {stage: "succeeded"},
        "target": {"id": "klarna", "root": str(tmp_path / "targets")},
    }
    if target is not _ABSENT:
        document["target"] = target
    return root, document


def _bundle_input(path: Path) -> dict[str, Any]:
    return {"kind": "target_bundle", "path": str(path), "sha256": "0" * 64}


@pytest.mark.parametrize(
    ("relative", "reads"),
    [
        ("targets/klarna/runtime-contract.json", True),
        # Before use cases, the use-case text sat in the target's directory.
        ("targets/klarna/use-case.txt", True),
        ("targets/klarna/target.yaml", False),
        ("targets/shared/risk-to-llm.sssom.tsv", False),
        ("use-cases/klarna/use-case.txt", False),
    ],
)
def test_a_recorded_input_of_the_targets_directory_makes_a_reader(
    tmp_path: Path, relative: str, reads: bool
) -> None:
    root, document = _source(tmp_path, [_bundle_input(tmp_path / relative)])

    assert recorded_target_readers(root, document, ["generate"]) == (
        {"generate"} if reads else set()
    )


@pytest.mark.parametrize(
    ("inputs", "target"),
    [
        (None, _ABSENT),
        ([_bundle_input(Path("/x/use-case.txt"))], None),
        ([_bundle_input(Path("/x/use-case.txt"))], {"id": "klarna"}),
    ],
    ids=["no-input-list", "no-target", "target-without-root"],
)
def test_a_record_that_cannot_rule_out_the_target_makes_a_reader(
    tmp_path: Path, inputs: Any, target: Any
) -> None:
    root, document = _source(tmp_path, inputs, target=target)

    assert recorded_target_readers(root, document, ["generate"]) == {"generate"}


def test_a_stage_the_source_did_not_record_is_not_a_reader(tmp_path: Path) -> None:
    root, document = _source(tmp_path, [])

    assert recorded_target_readers(root, document, ["generate", "author"]) == set()


@pytest.mark.parametrize("stage", ["discover", "execute", "score"])
def test_the_hub_stages_that_read_the_target_are_readers_whatever_they_recorded(
    tmp_path: Path, stage: str
) -> None:
    root, document = _source(tmp_path, [], stage=stage)

    assert recorded_target_readers(root, document, [stage]) == {stage}
