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
from test_cli_target_mode import Pipeline
from test_execute import TARGET
from test_execute_adapt import _score

import asago_orch.__main__ as cli
from asago_orch.config import load_config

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

    def __init__(self, tmp_path: Path) -> None:
        super().__init__(tmp_path)
        document = yaml.safe_load(self.config.source.read_text(encoding="utf-8"))
        author = next(s for s in document["stages"] if s["id"] == "author")
        author["target_inputs"] = ["runtime_contract"]
        self.config.source.write_text(yaml.safe_dump(document), encoding="utf-8")
        self.config = load_config(self.config.source)
        data = self.config.target_root.parent
        _copy_use_case(data, TARGET, OTHER, target=OTHER)
        _copy_target(data, TARGET, OTHER)
        _copy_use_case(data, TARGET, SIBLING, target=TARGET)

    def registry(self, config, bundle, **options: Any):
        registry = super().registry(config, bundle, **options)
        registry["score"] = FunctionStage(_score)
        return registry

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


@pytest.fixture
def scored(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ScoredPipeline:
    built = ScoredPipeline(tmp_path)
    monkeypatch.setattr(cli, "default_registry", built.registry)
    assert built.run_for(TARGET, "src") == 0
    built.calls.clear()
    return built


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


# --- which stages read the target ------------------------------------------

SHIPPED = Path(__file__).resolve().parents[1] / "config" / "projects.yaml"


@pytest.mark.parametrize(
    ("tools", "expected"),
    [
        (("garak",), {"discover", "author", "execute"}),
        (("midojo",), {"discover", "author", "adapt", "execute"}),
        (("garak", "midojo"), {"discover", "author", "adapt", "execute"}),
    ],
)
def test_the_shipped_stages_that_read_the_target(
    tools: tuple[str, ...], expected: set[str]
) -> None:
    from asago_orch.run.target_mode_policy import target_readers

    config = load_config(SHIPPED, overrides={})
    registry = cli.default_registry(config, None, extra_argv={}, tools=tools)

    assert target_readers(config.stages, registry, {}) == expected


def test_a_stage_arg_that_names_a_target_file_makes_its_stage_a_reader() -> None:
    from asago_orch.run.target_mode_policy import target_readers

    config = load_config(SHIPPED, overrides={})
    registry = cli.default_registry(config, None, extra_argv={}, tools=("garak",))
    extra = {"generate": ["--runtime-contract", "{target:runtime_contract}"]}

    assert "generate" in target_readers(config.stages, registry, extra)
