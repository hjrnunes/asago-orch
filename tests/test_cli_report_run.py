"""``report run`` and the report ``asago-orch run`` writes at the end of a run."""

from __future__ import annotations

import json
import re
import shutil
import signal
from pathlib import Path
from typing import Any

import pytest
from reporting_support import write_component_tree
from run_pipeline_support import PACKAGES, Pipeline
from stage_doubles import FunctionStage
from test_execute import _author
from test_score import _config
from twin_pairing_support import LANDED, package, run_tree, twin_use_case_root

import asago_orch.__main__ as cli
import asago_orch.reporting.render as render
import asago_orch.reporting.run_index as run_index
from asago_orch.__main__ import build_parser, main
from asago_orch.reporting.results import RESULTS_SCHEMA
from asago_orch.run.interrupt import StageInterrupted

# --- report run ----------------------------------------------------------------------


def _runs(tmp_path: Path) -> Path:
    """Return a runs directory holding one run with every component output."""

    runs = tmp_path / "runs"
    write_component_tree(runs / "run-1", with_execute=True)
    return runs


def _argv(tmp_path: Path, *extra: str, command: str = "report") -> list[str]:
    return [
        command,
        "run",
        "--run",
        "run-1",
        "--runs-dir",
        str(tmp_path / "runs"),
        "--out",
        str(tmp_path / "out"),
        *extra,
    ]


def test_report_run_names_the_missing_execute_manifest_without_a_traceback(
    tmp_path: Path,
) -> None:
    runs = _runs(tmp_path)
    execute = runs / "run-1/stages/execute/output"
    (execute / "manifest.json").unlink()

    with pytest.raises(
        SystemExit,
        match=r"error: .*no manifest.json \(asago-orch-execute-manifest-v1\)",
    ) as error:
        main(_argv(tmp_path))

    assert str(execute) in str(error.value)


@pytest.mark.parametrize("command", ["report", "reports"])
def test_report_run_writes_both_pages_and_results_into_out(
    tmp_path: Path, capsys, command: str
) -> None:
    _runs(tmp_path)

    assert main(_argv(tmp_path, command=command)) == 0

    out = (tmp_path / "out").resolve()
    assert capsys.readouterr().out.splitlines() == [
        f"summary: {out / 'summary.html'}",
        f"engineering: {out / 'engineering.html'}",
        f"index: {out / 'index.html'}",
        f"index: {out / 'index.md'}",
    ]
    assert sorted(path.name for path in out.iterdir()) == [
        "engineering.html",
        "index.html",
        "index.md",
        "results.json",
        "summary.html",
    ]
    results = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert results["schema"] == RESULTS_SCHEMA
    assert results["run_id"] == "run-1"
    assert "SCN-001" in results["scenarios"]


def test_report_run_elsewhere_writes_no_link_into_the_run_directory(
    tmp_path: Path,
) -> None:
    runs = _runs(tmp_path)
    record = json.loads((runs / "run-1" / "run.json").read_text(encoding="utf-8"))
    record["stages"] = {"generate": "reused", "author": "succeeded"}
    (runs / "run-1" / "run.json").write_text(json.dumps(record), encoding="utf-8")

    assert main(_argv(tmp_path)) == 0

    # The pages sit outside the run, so a link relative to runs/<id>/report/
    # would dangle: no stage report, author report or raw file is linked.
    for name in ("summary.html", "engineering.html"):
        page = (tmp_path / "out" / name).read_text(encoding="utf-8")
        assert 'href="../stages/' not in page, name
        assert 'href="../' not in page, name
    engineering = (tmp_path / "out" / "engineering.html").read_text(encoding="utf-8")
    assert '<li data-stage="generate"><b>generate</b>' in engineering
    assert 'data-part="files"' not in engineering


def test_report_run_writes_the_run_index_beside_the_pages(tmp_path: Path) -> None:
    runs = _runs(tmp_path)
    record = json.loads((runs / "run-1" / "run.json").read_text(encoding="utf-8"))
    record["stages"] = {"generate": "succeeded", "author": "succeeded"}
    (runs / "run-1" / "run.json").write_text(json.dumps(record), encoding="utf-8")
    (
        runs / "run-1" / "stages" / "author" / "output" / "report" / "index.html"
    ).write_text("<!DOCTYPE html>", encoding="utf-8")

    assert main(_argv(tmp_path)) == 0

    out = tmp_path / "out"
    html = (out / "index.html").read_text(encoding="utf-8")
    markdown = (out / "index.md").read_text(encoding="utf-8")
    # The links are relative to --out, where the index lands, and resolve.
    hrefs = re.findall(r'href="([^"#]+)"', html)
    assert set(hrefs) == set(re.findall(r"\]\(([^)]+)\)", markdown))
    assert {"summary.html", "engineering.html", "results.json"} <= set(hrefs)
    assert "../runs/run-1/stages/author/output/report/index.html" in hrefs
    for href in hrefs:
        assert (out / href).is_file(), href
    # The fixture's generate summary names a report it did not write.
    assert 'data-missing="stages/generate/output/report/index.html"' in html
    assert "| score | not run |" in markdown
    assert "- **Run:** run-1" in markdown


def test_report_run_from_component_outputs_writes_no_index(tmp_path: Path) -> None:
    root = tmp_path / "components"
    write_component_tree(root)

    status = main(
        [
            "report",
            "run",
            "--generate",
            str(root / "stages" / "generate" / "output"),
            "--out",
            str(tmp_path / "out"),
        ]
    )

    assert status == 0
    assert not (tmp_path / "out" / "index.html").exists()
    assert not (tmp_path / "out" / "index.md").exists()


def test_report_run_takes_a_run_directory_as_well_as_an_id(tmp_path: Path) -> None:
    runs = _runs(tmp_path)
    argv = _argv(tmp_path)
    argv[argv.index("run-1")] = str(runs / "run-1")

    assert main(argv) == 0

    assert (tmp_path / "out" / "summary.html").is_file()


def test_report_run_never_writes_under_the_runs_directory(tmp_path: Path) -> None:
    runs = _runs(tmp_path)
    before = sorted(path for path in runs.rglob("*"))

    main(_argv(tmp_path))

    assert sorted(path for path in runs.rglob("*")) == before


@pytest.mark.parametrize("inside", ["runs", "runs/run-1/report", "runs/other"])
def test_report_run_refuses_an_out_dir_inside_runs(tmp_path: Path, inside: str) -> None:
    _runs(tmp_path)
    argv = _argv(tmp_path)
    argv[argv.index(str(tmp_path / "out"))] = str(tmp_path / inside)

    with pytest.raises(SystemExit, match="error: output directory .* runs directory"):
        main(argv)

    assert not (tmp_path / "runs" / "run-1" / "report").exists()
    assert not (tmp_path / "runs" / "other").exists()


@pytest.mark.parametrize("inside", ["runs/run-1", "runs/run-1/report"])
def test_report_run_refuses_an_out_dir_inside_the_input_run_wherever_it_is(
    tmp_path: Path, inside: str
) -> None:
    """The run is a directory outside --runs-dir; it is still an immutable record."""

    runs = _runs(tmp_path)
    argv = _argv(tmp_path)
    argv[argv.index("--runs-dir") + 1] = str(tmp_path / "elsewhere")
    argv[argv.index("run-1")] = str(runs / "run-1")
    argv[argv.index(str(tmp_path / "out"))] = str(tmp_path / inside)
    before = sorted(runs.rglob("*"))

    with pytest.raises(SystemExit, match="error: output directory .* inside the run "):
        main(argv)

    assert sorted(runs.rglob("*")) == before


def test_report_run_refuses_an_out_dir_inside_the_twin_run(tmp_path: Path) -> None:
    runs = _runs(tmp_path)
    run_tree(runs, "twin-1", {"SCN-001": package()}, twin=True)
    argv = _argv(tmp_path, "--twin-run", str(runs / "twin-1"))
    argv[argv.index("--runs-dir") + 1] = str(tmp_path / "elsewhere")
    argv[argv.index("run-1")] = str(runs / "run-1")
    argv[argv.index(str(tmp_path / "out"))] = str(runs / "twin-1" / "report")

    with pytest.raises(SystemExit, match="error: output directory .* inside the twin"):
        main(argv)

    assert not (runs / "twin-1" / "report").exists()


@pytest.mark.parametrize("flag", ["generate", "author", "adapt"])
def test_report_run_refuses_an_out_dir_inside_a_component_directory(
    tmp_path: Path, flag: str
) -> None:
    root = tmp_path / "components"
    write_component_tree(root)
    stages = root / "stages"
    argv = [
        "report",
        "run",
        "--generate",
        str(stages / "generate" / "output"),
        "--author",
        str(stages / "author" / "output"),
        "--adapt",
        str(stages / "adapt" / "output"),
        "--out",
        str(stages / flag / "output" / "reports-out"),
    ]

    with pytest.raises(
        SystemExit, match=f"error: output directory .* inside the --{flag} directory"
    ):
        main(argv)

    assert not (stages / flag / "output" / "reports-out").exists()


def test_report_run_refuses_a_non_empty_out_dir(tmp_path: Path) -> None:
    _runs(tmp_path)
    (tmp_path / "out").mkdir()
    (tmp_path / "out" / "keep.txt").write_text("x", encoding="utf-8")

    with pytest.raises(SystemExit, match="error: output directory .* is not empty"):
        main(_argv(tmp_path))

    assert [path.name for path in (tmp_path / "out").iterdir()] == ["keep.txt"]


def test_report_run_accepts_an_empty_out_dir(tmp_path: Path) -> None:
    _runs(tmp_path)
    (tmp_path / "out").mkdir()

    assert main(_argv(tmp_path)) == 0


def test_report_run_from_component_outputs_needs_no_run_record(
    tmp_path: Path, capsys
) -> None:
    root = tmp_path / "components"
    write_component_tree(root, with_execute=True)
    (root / "run.json").unlink()
    stages = root / "stages"

    status = main(
        [
            "report",
            "run",
            "--generate",
            str(stages / "generate" / "output"),
            "--author",
            str(stages / "author" / "output"),
            "--adapt",
            str(stages / "adapt" / "output"),
            "--out",
            str(tmp_path / "out"),
        ]
    )

    assert status == 0
    out = (tmp_path / "out").resolve()
    assert capsys.readouterr().out.splitlines() == [
        f"summary: {out / 'summary.html'}",
        f"engineering: {out / 'engineering.html'}",
    ]
    # No run, so no results file.
    assert not (out / "results.json").exists()
    engineering = (out / "engineering.html").read_text(encoding="utf-8")
    assert 'data-layer="run-record"' in engineering
    assert 'data-layer="execute"' in engineering
    assert 'data-layer="author"' not in engineering
    assert 'data-layer="adapt"' not in engineering


def test_report_run_from_the_generate_output_alone(tmp_path: Path) -> None:
    root = tmp_path / "components"
    write_component_tree(root)

    status = main(
        [
            "report",
            "run",
            "--generate",
            str(root / "stages" / "generate" / "output"),
            "--out",
            str(tmp_path / "out"),
        ]
    )

    assert status == 0
    engineering = (tmp_path / "out" / "engineering.html").read_text(encoding="utf-8")
    assert 'data-layer="author"' in engineering
    assert 'data-layer="adapt"' in engineering


def test_report_run_with_a_twin_run_adds_pairs_to_results(
    tmp_path: Path,
) -> None:
    runs = tmp_path / "runs"
    _config(tmp_path)
    twin_use_case_root(tmp_path)
    write_component_tree(runs / "safe-1")
    run_tree(
        runs,
        "safe-1",
        {"SCN-001": package()},
    )
    run_tree(
        runs,
        "twin-1",
        {"SCN-001": package(outcome="detected", call_result=LANDED)},
        twin=True,
    )

    status = main(
        [
            "report",
            "run",
            "--config",
            str(tmp_path / "config/projects.yaml"),
            "--run",
            "safe-1",
            "--twin-run",
            "twin-1",
            "--runs-dir",
            str(runs),
            "--out",
            str(tmp_path / "out"),
        ]
    )

    assert status == 0
    results = json.loads((tmp_path / "out" / "results.json").read_text())
    assert results["twin"]["twin_run"] == "twin-1"
    assert set(results["twin"]["pairs"]) == {"SCN-001"}
    (pair,) = results["twin"]["pairs"]["SCN-001"].values()
    assert pair["cell"] == "twin_only"
    assert (tmp_path / "out" / "summary.html").is_file()


def test_report_run_turns_a_twin_run_that_cannot_be_paired_into_an_exit(
    tmp_path: Path,
) -> None:
    runs = _runs(tmp_path)
    safe_record = runs / "run-1" / "run.json"
    safe = json.loads(safe_record.read_text(encoding="utf-8"))
    safe["target"] = {"id": "klarna"}
    safe_record.write_text(json.dumps(safe), encoding="utf-8")
    run_tree(runs, "not-twin", {"SCN-001": package()})

    with pytest.raises(SystemExit, match="error: the runs must name different targets"):
        main(_argv(tmp_path, "--twin-run", "not-twin"))

    assert not (tmp_path / "out").exists()


def test_report_run_turns_a_run_without_policy_coverage_into_an_exit(
    tmp_path: Path,
) -> None:
    (tmp_path / "runs" / "empty").mkdir(parents=True)
    argv = _argv(tmp_path)
    argv[argv.index("run-1")] = "empty"

    with pytest.raises(SystemExit, match="error: .*policy-coverage.json"):
        main(argv)

    # No page and no results file; the run's index still names what it lacks.
    out = tmp_path / "out"
    assert sorted(path.name for path in out.iterdir()) == ["index.html", "index.md"]
    assert "No run record (run.json)" in (out / "index.md").read_text(encoding="utf-8")


def test_report_run_writes_the_index_of_a_run_that_never_generated(
    tmp_path: Path, capsys
) -> None:
    run = tmp_path / "runs" / "stopped"
    (run / "stages" / "discover").mkdir(parents=True)
    (run / "run.json").write_text(
        json.dumps(
            {
                "schema_version": 1,
                "run_id": "stopped",
                "outcome": "failed",
                "use_case": {"id": "klarna"},
                "target": {"id": "klarna"},
                "stages": {
                    "discover": "succeeded",
                    "generate": "failed",
                    "author": "not_attempted",
                },
            }
        ),
        encoding="utf-8",
    )
    (run / "stages" / "discover" / "stage.json").write_text(
        json.dumps({"id": "discover", "status": "succeeded", "items": []}),
        encoding="utf-8",
    )
    before = sorted(run.rglob("*"))
    argv = _argv(tmp_path)
    argv[argv.index("run-1")] = "stopped"

    # The pages cannot be rendered, and the command still says so.
    with pytest.raises(SystemExit, match="error: .*policy-coverage.json"):
        main(argv)

    out = (tmp_path / "out").resolve()
    assert capsys.readouterr().out.splitlines() == [
        f"index: {out / 'index.html'}",
        f"index: {out / 'index.md'}",
    ]
    assert sorted(path.name for path in out.iterdir()) == ["index.html", "index.md"]
    html = (out / "index.html").read_text(encoding="utf-8")
    markdown = (out / "index.md").read_text(encoding="utf-8")
    # Nothing the run lacks is linked; each page reads as missing.
    assert re.findall(r'href="([^"#]+)"', html) == []
    for name in ("summary.html", "engineering.html", "results.json"):
        assert f'data-missing="{name}"' in html, name
    assert "- Summary: missing (summary.html)" in markdown
    assert "- **Run:** stopped" in markdown
    assert "- **Outcome:** failed" in markdown
    assert "| discover | succeeded | no items recorded |" in markdown
    assert "| generate | failed | no stage record |" in markdown
    assert "| author | not run (not\\_attempted) |" in markdown
    # The run is an immutable record: nothing was written into it.
    assert sorted(run.rglob("*")) == before


def test_a_page_that_fails_to_render_is_a_warning_line_and_the_exit_is_zero(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    def broken(*args: object, **kwargs: object) -> str:
        raise RuntimeError("no map")

    monkeypatch.setattr(render, "render_summary", broken)
    _runs(tmp_path)

    assert main(_argv(tmp_path)) == 0

    out = (tmp_path / "out").resolve()
    assert capsys.readouterr().out.splitlines() == [
        f"engineering: {out / 'engineering.html'}",
        f"index: {out / 'index.html'}",
        f"index: {out / 'index.md'}",
        "warning: summary.html not written: RuntimeError: no map",
    ]
    # The index names the page that could not be written as missing.
    assert 'data-missing="summary.html"' in (out / "index.html").read_text(
        encoding="utf-8"
    )


def test_report_run_exits_nonzero_when_no_page_could_be_written(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    def broken(*args: object, **kwargs: object) -> str:
        raise RuntimeError("no map")

    monkeypatch.setattr(render, "render_summary", broken)
    monkeypatch.setattr(render, "render_engineering", broken)
    _runs(tmp_path)

    assert main(_argv(tmp_path)) == 1

    lines = capsys.readouterr().out.splitlines()
    assert [line.split(" not written")[0] for line in lines if "warning" in line] == [
        "warning: summary.html",
        "warning: engineering.html",
    ]


@pytest.mark.parametrize(
    "argv",
    [
        ["--out", "o"],
        ["--run", "r", "--generate", "g", "--out", "o"],
        ["--run", "r"],
    ],
    ids=["no input", "both inputs", "no out"],
)
def test_report_run_needs_one_input_and_an_output_directory(argv: list[str]) -> None:
    with pytest.raises(SystemExit):
        build_parser().parse_args(["report", "run", *argv])


@pytest.mark.parametrize(
    "argv, message",
    [
        (["--run", "r", "--author", "a"], "--author needs --generate"),
        (["--run", "r", "--adapt", "a"], "--adapt needs --generate"),
        (["--generate", "g", "--twin-run", "t"], "--twin-run needs --run"),
    ],
)
def test_report_run_refuses_an_option_that_does_not_go_with_the_input(
    tmp_path: Path, argv: list[str], message: str
) -> None:
    with pytest.raises(SystemExit, match=f"error: {message}"):
        main(["report", "run", *argv, "--out", str(tmp_path / "out")])


def test_the_other_reports_keep_their_commands() -> None:
    parser = build_parser()

    assert parser.parse_args(["report", "beyond-gold", "--run", "r", "--out", "o"])
    assert parser.parse_args(
        ["report", "twin-pairing", "--safe-run", "s", "--twin-run", "t", "--out", "o"]
    )


# --- the end of a run ----------------------------------------------------------------


class ReportingPipeline(Pipeline):
    """The target-mode pipeline whose author stage also leaves the generate output."""

    def __init__(self, tmp_path: Path) -> None:
        super().__init__(tmp_path)
        self.components = tmp_path / "components"
        write_component_tree(self.components, scenarios=2)

    def registry(self, config, bundle, **options: Any):
        registry = super().registry(config, bundle, **options)
        registry["author"] = FunctionStage(self._author)
        return registry

    def _author(self, stage, ledger) -> None:
        _author(PACKAGES)(stage, ledger)
        shutil.copytree(
            self.components / "stages" / "generate" / "output",
            ledger.path / "stages" / "generate" / "output",
        )

    def report(self, run_id: str) -> Path:
        return self.runs / run_id / "report"


@pytest.fixture
def pipeline(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> ReportingPipeline:
    built = ReportingPipeline(tmp_path)
    monkeypatch.setattr(cli, "default_registry", built.registry)
    return built


def test_command_run_writes_the_run_report_and_records_failures_as_run_warnings(
    pipeline: ReportingPipeline,
    monkeypatch: pytest.MonkeyPatch,
    capsys,
) -> None:
    def broken(*args: object, **kwargs: object) -> str:
        raise RuntimeError("no map")

    assert pipeline.run("--run-id", "clean", "--to", "author") == 0
    monkeypatch.setattr(render, "render_summary", broken)
    capsys.readouterr()

    assert pipeline.run("--run-id", "broken", "--to", "author") == 0

    # The run outcome does not change; the failed page is a run warning.
    document = pipeline.document("broken")
    assert document["outcome"] == "succeeded"
    assert document["warnings"] == [
        "summary.html not written: RuntimeError: no map",
    ]
    report = pipeline.report("broken")
    assert not (report / "summary.html").exists()
    assert (report / "engineering.html").is_file()
    assert (report / "results.json").is_file()
    assert "warning: summary.html not written: RuntimeError: no map" in (
        capsys.readouterr().out
    )
    # The earlier run, which rendered cleanly, is unaffected.
    assert (pipeline.report("clean") / "summary.html").is_file()


def test_command_run_writes_the_run_report_into_the_run(
    pipeline: ReportingPipeline, capsys
) -> None:
    assert pipeline.run("--run-id", "full", "--to", "execute") == 0

    report = pipeline.report("full")
    assert sorted(path.name for path in report.iterdir()) == [
        "engineering.html",
        "results.json",
        "summary.html",
    ]
    results = json.loads((report / "results.json").read_text(encoding="utf-8"))
    assert results["run_id"] == "full"
    engineering = (report / "engineering.html").read_text(encoding="utf-8")
    assert "<b>full</b>" in engineering
    assert "outcome: succeeded" in capsys.readouterr().out
    # The pages sit in runs/<id>/report/, so the links into the run resolve.
    hrefs = re.findall(r'href="(\.\./stages/[^"#]+)', engineering)
    assert any("/scenarios/SCN-" in href for href in hrefs)
    for href in hrefs:
        assert (report / href).exists(), href


def test_command_run_writes_the_run_index_at_the_root_of_the_run(
    pipeline: ReportingPipeline,
) -> None:
    assert pipeline.run("--run-id", "full", "--to", "execute") == 0

    run = pipeline.runs / "full"
    html = (run / "index.html").read_text(encoding="utf-8")
    markdown = (run / "index.md").read_text(encoding="utf-8")
    hrefs = re.findall(r'href="([^"#]+)"', html)
    assert {
        "report/summary.html",
        "report/engineering.html",
        "report/results.json",
    } <= set(hrefs)
    for href in hrefs:
        assert (run / href).is_file(), href
    assert "- **Run:** full" in markdown
    assert "- **Outcome:** succeeded" in markdown
    assert "| execute | succeeded |" in markdown
    assert "| score | not run" in markdown
    assert "warnings" not in pipeline.document("full")
    # The index sits at the run's root, outside every stage output.
    for stage in ("author", "adapt", "execute"):
        files = pipeline.stage_record("full", stage)["output_digest"]["files"]
        assert not any(name.startswith("index.") for name in files)


def test_an_index_that_cannot_be_written_is_a_run_warning(
    pipeline: ReportingPipeline, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    def broken(*args: object, **kwargs: object) -> str:
        raise RuntimeError("no index")

    monkeypatch.setattr(run_index, "render_index_html", broken)
    monkeypatch.setattr(run_index, "render_index_markdown", broken)

    assert pipeline.run("--run-id", "r1", "--to", "author") == 0

    document = pipeline.document("r1")
    assert document["outcome"] == "succeeded"
    assert document["warnings"] == [
        "index.html not written: RuntimeError: no index",
        "index.md not written: RuntimeError: no index",
    ]
    assert not (pipeline.runs / "r1" / "index.html").exists()
    assert (pipeline.report("r1") / "summary.html").is_file()
    assert "warning: index.html not written: RuntimeError: no index" in (
        capsys.readouterr().out
    )


def test_a_run_that_never_generated_writes_no_report_and_no_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    built = Pipeline(tmp_path)
    monkeypatch.setattr(cli, "default_registry", built.registry)

    assert built.run("--run-id", "bare", "--to", "execute") == 0

    assert not (built.runs / "bare" / "stages" / "generate").exists()
    assert not (built.runs / "bare" / "report").exists()
    # The index is written for every run; it names the pages as missing.
    index = (built.runs / "bare" / "index.md").read_text(encoding="utf-8")
    assert "- Summary: missing (report/summary.html)" in index
    assert "warnings" not in built.document("bare")
    out = capsys.readouterr().out
    assert "outcome: succeeded" in out
    assert "warning:" not in out


def test_a_generate_output_without_policy_coverage_records_a_warning_and_succeeds(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    built = Pipeline(tmp_path)

    def registry(config, bundle, **options: Any):
        stages = built.registry(config, bundle, **options)

        def author(stage, ledger) -> None:
            _author(PACKAGES)(stage, ledger)
            (ledger.path / "stages" / "generate" / "output").mkdir(parents=True)

        stages["author"] = FunctionStage(author)
        return stages

    monkeypatch.setattr(cli, "default_registry", registry)

    assert built.run("--run-id", "empty", "--to", "execute") == 0

    document = built.document("empty")
    assert document["outcome"] == "succeeded"
    assert len(document["warnings"]) == 1
    assert document["warnings"][0].startswith("reports not written: ReportError: ")
    assert "policy-coverage.json" in document["warnings"][0]
    assert not (built.runs / "empty" / "report" / "summary.html").exists()
    out = capsys.readouterr().out
    assert f"warning: {document['warnings'][0]}" in out
    assert out.index("outcome: succeeded") < out.index("warning:")


def test_a_results_file_that_cannot_be_built_is_a_warning_and_the_pages_render(
    pipeline: ReportingPipeline, monkeypatch: pytest.MonkeyPatch
) -> None:
    def broken(run_dir: Path, **kwargs: object) -> dict[str, Any]:
        raise OSError("disk full")

    monkeypatch.setattr(cli, "build_report_results", broken)

    assert pipeline.run("--run-id", "r1", "--to", "author") == 0

    document = pipeline.document("r1")
    assert document["warnings"] == ["results.json not written: OSError: disk full"]
    report = pipeline.report("r1")
    assert not (report / "results.json").exists()
    assert (report / "summary.html").is_file()
    assert (report / "engineering.html").is_file()


def test_a_dry_run_writes_no_report_but_an_index(pipeline: ReportingPipeline) -> None:
    assert pipeline.run("--run-id", "plan", "--dry-run") == 0

    assert not pipeline.report("plan").exists()
    index = (pipeline.runs / "plan" / "index.md").read_text(encoding="utf-8")
    assert "- **Run:** plan" in index
    assert "- Summary: missing (report/summary.html)" in index
    assert (pipeline.runs / "plan" / "index.html").is_file()
    assert "warnings" not in pipeline.document("plan")


def test_an_interrupted_run_writes_its_index(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    built = Pipeline(tmp_path)

    def interrupt(stage, ledger) -> None:
        raise StageInterrupted(signal.SIGTERM)

    def registry(config, bundle, **options: Any):
        stages = built.registry(config, bundle, **options)
        stages["author"] = FunctionStage(interrupt)
        return stages

    monkeypatch.setattr(cli, "default_registry", registry)

    assert built.run("--run-id", "stopped", "--to", "execute") == 128 + signal.SIGTERM

    run = built.runs / "stopped"
    assert built.document("stopped")["outcome"] == "interrupted"
    assert "warnings" not in built.document("stopped")
    html = (run / "index.html").read_text(encoding="utf-8")
    markdown = (run / "index.md").read_text(encoding="utf-8")
    assert "- **Outcome:** interrupted" in markdown
    assert "| author | interrupted |" in markdown
    assert "| adapt | not run" in markdown
    for href in re.findall(r'href="([^"#]+)"', html):
        assert (run / href).is_file(), href
    out = capsys.readouterr().out
    assert "outcome: interrupted (SIGTERM)" in out
    assert "warning:" not in out


def test_an_interrupted_run_records_an_index_failure_as_a_warning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys
) -> None:
    built = Pipeline(tmp_path)

    def interrupt(stage, ledger) -> None:
        raise StageInterrupted(signal.SIGTERM)

    def registry(config, bundle, **options: Any):
        stages = built.registry(config, bundle, **options)
        stages["author"] = FunctionStage(interrupt)
        return stages

    def broken(index: object) -> str:
        raise RuntimeError("no index")

    monkeypatch.setattr(cli, "default_registry", registry)
    monkeypatch.setattr(run_index, "render_index_markdown", broken)

    assert built.run("--run-id", "stopped", "--to", "execute") == 128 + signal.SIGTERM

    document = built.document("stopped")
    assert document["outcome"] == "interrupted"
    assert document["warnings"] == ["index.md not written: RuntimeError: no index"]
    assert (built.runs / "stopped" / "index.html").is_file()
    assert "warning: index.md not written: RuntimeError: no index" in (
        capsys.readouterr().out
    )


def test_run_json_has_no_warnings_key_when_reports_render_cleanly(
    pipeline: ReportingPipeline,
) -> None:
    assert pipeline.run("--run-id", "clean", "--to", "author") == 0

    assert (pipeline.report("clean") / "summary.html").is_file()
    assert "warnings" not in pipeline.document("clean")


def test_the_run_report_sits_outside_every_stage_output(
    pipeline: ReportingPipeline,
) -> None:
    assert pipeline.run("--run-id", "full", "--to", "execute") == 0

    for stage in ("author", "adapt", "execute"):
        files = pipeline.stage_record("full", stage)["output_digest"]["files"]
        assert not any(name.startswith("report/") for name in files)
    assert (pipeline.report("full") / "summary.html").is_file()
