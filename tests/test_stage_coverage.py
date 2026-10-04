"""Tests for opt-in stage coverage: capture in a component interpreter and report."""

from __future__ import annotations

import json
import os
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest
import yaml

from asago_orch.__main__ import build_parser
from asago_orch.config import ConfigError, load_config
from asago_orch.pins import capture_pins, sha256_file
from asago_orch.run import RunRecord, RunRunner
from asago_orch.stage_coverage.capture import COVERAGE_DIRNAME, prepare
from asago_orch.stage_coverage.report import (
    CoverageReportError,
    build_report,
    render_summary,
    write_report,
)

CORE_SOURCE = """\
def used():
    return 1


def threaded():
    marker = 2  # THREAD_MARK
    return marker


def never_called():
    return 3  # NEVER_MARK
"""

TOOL_SOURCE = """\
import sys
import threading
from pathlib import Path

from fakepkg import core


def main():
    target = Path(sys.argv[1])
    worker = threading.Thread(target=core.threaded)
    worker.start()
    worker.join()
    core.used()
    if target.is_dir():
        for name in ("a", "b"):
            (target / f"{name}.yaml").write_text(name)
    else:
        target.with_suffix(".done").write_text("done")
    sys.exit(0)


if __name__ == "__main__":
    main()
"""


def _git(path: Path, *args: str) -> None:
    env = {
        "PATH": os.environ["PATH"],
        "GIT_AUTHOR_NAME": "t",
        "GIT_AUTHOR_EMAIL": "t@e",
        "GIT_COMMITTER_NAME": "t",
        "GIT_COMMITTER_EMAIL": "t@e",
    }
    subprocess.run(
        ["git", "-C", str(path), *args], check=True, capture_output=True, env=env
    )


def _line_of(source: str, marker: str) -> int:
    return next(
        number
        for number, line in enumerate(source.splitlines(), start=1)
        if marker in line
    )


@pytest.fixture
def component(tmp_path: Path):
    """A fake component: a git checkout, a console script, and an interpreter.

    The interpreter is the test interpreter behind a wrapper that puts the
    checkout's ``src`` on the path, as an editable install would.
    """

    checkout = tmp_path / "producer"
    package = checkout / "src" / "fakepkg"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("", encoding="utf-8")
    (package / "core.py").write_text(CORE_SOURCE, encoding="utf-8")
    (package / "unused.py").write_text("VALUE = 1\n\n\ndef idle():\n    return 2\n")
    (checkout / ".gitignore").write_text("__pycache__/\n", encoding="utf-8")
    (checkout / "pyproject.toml").write_text(
        "[tool.coverage.run]\nomit = ['*/core.py']\n", encoding="utf-8"
    )
    _git(checkout, "init", "-q")
    _git(checkout, "add", "-A")
    _git(checkout, "commit", "-q", "-m", "init")

    bin_dir = tmp_path / "venv" / "bin"
    bin_dir.mkdir(parents=True)
    python = bin_dir / "python"
    python.write_text(
        f'#!/bin/sh\nPYTHONPATH="{checkout / "src"}" exec "{sys.executable}" "$@"\n',
        encoding="utf-8",
    )
    python.chmod(0o755)
    tool = bin_dir / "fake-tool"
    # A shell and Python polyglot: the shell re-runs the file with the
    # wrapper interpreter, which stands in for a console script's shebang.
    tool.write_text(
        f"#!/bin/sh\n''''exec \"{python}\" \"$0\" \"$@\" # '''\n{TOOL_SOURCE}",
        encoding="utf-8",
    )
    tool.chmod(0o755)

    document = {
        "version": 1,
        "python_floor": ">=3.11",
        "repositories": {
            "producer": {
                "package": "fakepkg",
                "path": str(checkout),
                "interpreter": str(python),
            },
            **{
                key: {
                    "package": key,
                    "path": str(tmp_path),
                    "interpreter": sys.executable,
                }
                for key in ("consumer", "target", "orch")
            },
        },
        "stages": [
            {
                "id": "generate",
                "owner": "producer",
                "mode": "subprocess",
                "argv": ["{bin:producer}/fake-tool", "{output_dir}"],
            },
            {
                "id": "author",
                "owner": "producer",
                "mode": "subprocess",
                "reads": ["generate"],
                "foreach": {"glob": "{input:generate}/*.yaml"},
                "argv": ["{bin:producer}/fake-tool", "{output_dir}/{item_stem}"],
            },
        ],
    }
    config_path = tmp_path / "config" / "projects.yaml"
    config_path.parent.mkdir()
    config_path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_config(config_path), checkout, tmp_path


def _run(
    config,
    tmp_path: Path,
    run_id: str,
    *,
    coverage: bool,
    runs_root: Path | None = None,
):
    ledger = RunRecord.create(
        runs_root if runs_root is not None else tmp_path / "runs",
        pins=capture_pins(config),
        config_digest=sha256_file(config.source),
        stage_ids=[stage.id for stage in config.stages],
        run_id=run_id,
    )
    runner = RunRunner(
        config,
        ledger,
        coverage=(
            prepare(config, ["generate", "author"], tool_dir=None) if coverage else None
        ),
    )
    result = runner.execute()
    assert not result.failed, ledger.path / "stages" / "generate" / "log.txt"
    return ledger.path


def _stage_json(run_dir: Path, stage: str) -> dict:
    return json.loads((run_dir / "stages" / stage / "stage.json").read_text())


def test_run_without_coverage_is_unchanged(component) -> None:
    config, _, tmp_path = component
    run_dir = _run(config, tmp_path, "plain", coverage=False)

    for stage in ("generate", "author"):
        assert "coverage" not in _stage_json(run_dir, stage)
        assert not (run_dir / "stages" / stage / COVERAGE_DIRNAME).exists()


def test_run_with_coverage_records_data_and_reports_lines(component) -> None:
    config, checkout, tmp_path = component
    run_dir = _run(config, tmp_path, "covered", coverage=True)

    generate = _stage_json(run_dir, "generate")
    author = _stage_json(run_dir, "author")
    assert generate["coverage"]["enabled"] is True
    assert generate["coverage"]["package"] == "fakepkg"
    assert Path(generate["argv"][0]).name == "fake-tool"
    # One process per author item, each with its own parallel data file.
    assert len(list((run_dir / "stages/generate/coverage").glob(".coverage.*"))) == 1
    assert len(list((run_dir / "stages/author/coverage").glob(".coverage.*"))) == 2
    assert [item["exit_code"] for item in author["items"]] == [0, 0]

    report = build_report(config, [run_dir])
    (component_report,) = report["components"]
    head = subprocess.run(
        ["git", "-C", str(checkout), "rev-parse", "HEAD"],
        capture_output=True,
        text=True,
        check=True,
    ).stdout.strip()
    assert component_report["commit"] == head
    assert component_report["runs"] == ["covered"]
    assert component_report["data_files"] == 3

    modules = {item["module"]: item for item in component_report["modules"]}
    core = modules["fakepkg.core"]
    assert _line_of(CORE_SOURCE, "THREAD_MARK") in core["executed_lines"]
    assert _line_of(CORE_SOURCE, "NEVER_MARK") in core["missing_lines"]
    assert core["path"] == "src/fakepkg/core.py"
    # A module no process imported still appears, with no executed lines.
    assert modules["fakepkg.unused"]["executed"] == 0
    assert modules["fakepkg.unused"]["statements"] > 0
    assert component_report["totals"]["modules_never_executed"] == 1

    json_path, text_path = write_report(report, tmp_path / "out")
    assert json.loads(json_path.read_text())["components"][0]["commit"] == head
    summary = text_path.read_text()
    assert "fakepkg.unused" in summary
    assert head[:12] in summary
    assert render_summary(report) == summary
    # The report reads run records without changing them.
    assert len(list((run_dir / "stages/author/coverage").glob(".coverage.*"))) == 2


def test_coverage_data_lands_in_the_run_when_the_runs_root_is_relative(
    component, monkeypatch: pytest.MonkeyPatch
) -> None:
    # orch's default runs root is relative, while the stage child runs in the
    # component checkout.
    config, checkout, tmp_path = component
    monkeypatch.chdir(tmp_path)
    run_dir = _run(config, tmp_path, "relative", coverage=True, runs_root=Path("runs"))

    stage_dir = tmp_path / run_dir / "stages"
    assert len(list((stage_dir / "generate/coverage").glob(".coverage.*"))) == 1
    assert len(list((stage_dir / "author/coverage").glob(".coverage.*"))) == 2
    assert not (checkout / "runs").exists()


def test_report_refuses_a_checkout_at_another_commit(component) -> None:
    config, checkout, tmp_path = component
    run_dir = _run(config, tmp_path, "covered", coverage=True)
    (checkout / "src" / "fakepkg" / "unused.py").write_text("VALUE = 2\n")
    _git(checkout, "add", "-A")
    _git(checkout, "commit", "-q", "-m", "change")

    with pytest.raises(CoverageReportError, match="check out the recorded commit"):
        build_report(config, [run_dir])


def test_report_without_coverage_data_fails(component) -> None:
    config, _, tmp_path = component
    run_dir = _run(config, tmp_path, "plain", coverage=False)

    with pytest.raises(CoverageReportError, match="no coverage data"):
        build_report(config, [run_dir])


def test_prepare_rejects_a_range_without_component_stages(component) -> None:
    config, _, _ = component

    with pytest.raises(ConfigError, match="no component subprocess stage"):
        prepare(config, [], tool_dir=None)


def test_prepare_rejects_a_command_outside_the_component_environment(
    component, tmp_path: Path
) -> None:
    config, _, root = component
    path = root / "config" / "projects.yaml"
    document = yaml.safe_load(path.read_text())
    document["stages"][0]["argv"][0] = sys.executable
    path.write_text(yaml.safe_dump(document))

    with pytest.raises(ConfigError, match="not a console script"):
        prepare(load_config(path), ["generate"], tool_dir=None)


def test_data_is_saved_when_the_stage_is_terminated(component, tmp_path: Path) -> None:
    config, _, _ = component
    coverage = prepare(config, ["generate"], tool_dir=None)
    script = tmp_path / "venv" / "bin" / "slow-tool"
    script.write_text(
        "import sys, time\n"
        "from fakepkg import core\n"
        "core.used()\n"
        "print('ready', flush=True)\n"
        "time.sleep(60)\n",
        encoding="utf-8",
    )
    data_dir = tmp_path / "terminated"
    process = subprocess.Popen(
        coverage.argv("generate", [str(script)], data_dir),
        stdout=subprocess.PIPE,
        text=True,
    )
    try:
        assert process.stdout is not None
        assert process.stdout.readline().strip() == "ready"
        process.send_signal(signal.SIGTERM)
        deadline = time.monotonic() + 30
        while process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.05)
    finally:
        if process.poll() is None:
            process.kill()
        process.wait()

    assert process.returncode == -signal.SIGTERM
    assert len(list(data_dir.glob(".coverage.*"))) == 1


def test_run_command_exposes_the_coverage_flag() -> None:
    parser = build_parser()

    assert parser.parse_args(["run", "--coverage"]).coverage is True
    assert parser.parse_args(["run"]).coverage is False
    arguments = parser.parse_args(["coverage", "report", "run-1", "run-2"])
    assert arguments.runs == ["run-1", "run-2"]


def _no_component_coverage(monkeypatch: pytest.MonkeyPatch, fallback: object) -> list:
    """Make the first `coverage` import fail and script the fallback import."""

    from asago_orch.stage_coverage import worker

    calls: list[str] = []

    def import_module(name: str) -> object:
        calls.append(name)
        if len(calls) == 1 or isinstance(fallback, BaseException):
            raise fallback if len(calls) > 1 else ImportError("no coverage")
        return fallback

    monkeypatch.setattr(worker.importlib, "import_module", import_module)
    monkeypatch.setattr(worker.sys, "path", list(sys.path))
    return calls


def test_worker_without_coverage_or_tool_dir_exits_with_a_setup_hint(
    monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    from asago_orch.stage_coverage import worker

    _no_component_coverage(monkeypatch, ImportError("unused"))

    with pytest.raises(SystemExit) as caught:
        worker._load_coverage(None)

    assert caught.value.code == worker.EXIT_NO_COVERAGE
    assert "run scripts/setup-coverage.sh" in capsys.readouterr().err


def test_worker_appends_the_tool_dir_and_imports_coverage_from_it(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    from asago_orch.stage_coverage import worker

    major, minor = sys.version_info[:2]
    (tmp_path / f"py{major}.{minor}").mkdir()
    marker = object()
    calls = _no_component_coverage(monkeypatch, marker)

    assert worker._load_coverage(str(tmp_path)) is marker
    assert calls == ["coverage", "coverage"]
    assert worker.sys.path[-1] == str(tmp_path / f"py{major}.{minor}")


def test_worker_reports_a_tool_dir_that_cannot_import_coverage(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    from asago_orch.stage_coverage import worker

    major, minor = sys.version_info[:2]
    (tmp_path / f"py{major}.{minor}").mkdir()
    _no_component_coverage(monkeypatch, ImportError("broken wheel"))

    with pytest.raises(SystemExit) as caught:
        worker._load_coverage(str(tmp_path))

    assert caught.value.code == worker.EXIT_NO_COVERAGE
    assert "cannot import coverage from" in capsys.readouterr().err


def _toy_checkout(tmp_path: Path) -> tuple[Path, Path]:
    """Write a throwaway package; return the checkout and its package dir."""

    checkout = tmp_path.resolve() / "checkout"
    package = checkout / "src" / "toypkg"
    package.mkdir(parents=True)
    (package / "__init__.py").write_text("VALUE = 1\n", encoding="utf-8")
    (package / "used.py").write_text(
        "def add(a, b):\n    return a + b\n\n\ndef sub(a, b):\n    return a - b\n",
        encoding="utf-8",
    )
    (package / "unused.py").write_text("def never():\n    return 1\n", encoding="utf-8")
    return checkout, package


def _write_coverage_data(data_dir: Path, lines: dict[str, list[int]]) -> None:
    from coverage import CoverageData

    data_dir.mkdir(parents=True, exist_ok=True)
    data = CoverageData(basename=str(data_dir / ".coverage"), suffix=True)
    data.add_lines(lines)
    data.write()


def _report_request(
    tmp_path: Path, checkout: Path, package: Path, data_dirs: list[Path], **extra
) -> Path:
    request = tmp_path / "request.json"
    request.write_text(
        json.dumps(
            {
                "tool_dir": None,
                "source_dir": str(package),
                "checkout": str(checkout),
                "package": "toypkg",
                "data_dirs": [str(path) for path in data_dirs],
                **extra,
            }
        ),
        encoding="utf-8",
    )
    return request


def test_report_writes_per_file_line_coverage_in_process(tmp_path: Path) -> None:
    import argparse

    import coverage

    from asago_orch.stage_coverage import worker

    # With no tool directory the worker uses the coverage already installed.
    assert worker._load_coverage(None) is coverage
    checkout, package = _toy_checkout(tmp_path)
    elsewhere = tmp_path.resolve() / "other-worktree" / "src" / "toypkg"
    _write_coverage_data(tmp_path / "data-a", {str(package / "used.py"): [1, 2, 5]})
    _write_coverage_data(
        tmp_path / "data-b",
        {
            # A copy in another worktree maps onto the checkout via an alias.
            str(elsewhere / "__init__.py"): [1],
            # Files outside the package are left out of the report.
            str(tmp_path.resolve() / "outside.py"): [1],
        },
    )
    request = _report_request(
        tmp_path,
        checkout,
        package,
        [tmp_path / "data-a", tmp_path / "data-b"],
        aliases=[str(elsewhere)],
    )
    out = tmp_path / "report.json"

    status = worker._report(argparse.Namespace(request=str(request), out=str(out)))

    assert status == 0
    document = json.loads(out.read_text(encoding="utf-8"))
    assert document["coverage_version"] == coverage.__version__
    assert document["data_files"] == 2
    assert document["errors"] == []
    files = {item["module"]: item for item in document["files"]}
    assert files == {
        "toypkg": {
            "path": "src/toypkg/__init__.py",
            "module": "toypkg",
            "statements": 1,
            "executed": 1,
            "percent": 100.0,
            "executed_lines": [1],
            "missing_lines": [],
        },
        "toypkg.unused": {
            "path": "src/toypkg/unused.py",
            "module": "toypkg.unused",
            "statements": 2,
            "executed": 0,
            "percent": 0.0,
            "executed_lines": [],
            "missing_lines": [1, 2],
        },
        "toypkg.used": {
            "path": "src/toypkg/used.py",
            "module": "toypkg.used",
            "statements": 4,
            "executed": 3,
            "percent": 75.0,
            "executed_lines": [1, 2, 5],
            "missing_lines": [6],
        },
    }


def test_report_lists_a_file_it_cannot_analyse_as_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import argparse

    import coverage

    from asago_orch.stage_coverage import worker

    checkout, package = _toy_checkout(tmp_path)
    _write_coverage_data(tmp_path / "data", {str(package / "used.py"): [1, 2]})
    analysis2 = coverage.Coverage.analysis2

    def failing_analysis2(self, morf):
        if str(morf).endswith("unused.py"):
            raise OSError("unreadable")
        return analysis2(self, morf)

    monkeypatch.setattr(coverage.Coverage, "analysis2", failing_analysis2)
    request = _report_request(tmp_path, checkout, package, [tmp_path / "data"])
    out = tmp_path / "report.json"

    assert worker._report(argparse.Namespace(request=str(request), out=str(out))) == 0

    document = json.loads(out.read_text(encoding="utf-8"))
    assert document["errors"] == [
        {"path": str(package / "unused.py"), "error": "OSError: unreadable"}
    ]
    assert sorted(item["module"] for item in document["files"]) == [
        "toypkg",
        "toypkg.used",
    ]


def test_report_without_data_files_exits_with_no_data(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    import argparse

    from asago_orch.stage_coverage import worker

    checkout, package = _toy_checkout(tmp_path)
    (tmp_path / "empty").mkdir()
    request = _report_request(tmp_path, checkout, package, [tmp_path / "empty"])
    out = tmp_path / "report.json"

    with pytest.raises(SystemExit) as caught:
        worker._report(argparse.Namespace(request=str(request), out=str(out)))

    assert caught.value.code == worker.EXIT_NO_DATA
    assert "no coverage data files" in capsys.readouterr().err
    assert not out.exists()
