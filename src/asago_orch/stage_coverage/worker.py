"""Measure and report a component's code coverage from inside its interpreter.

orch runs this file as a script with a component's own interpreter, for
example ``<producer>/.venv/bin/python worker.py measure ...``. The component's
installed package and dependencies are therefore what coverage.py measures.
The module imports only the standard library and ``coverage``; it must not
import ``asago_orch``, which is not installed in a component environment.

Subcommands:

``probe``
    Print a JSON document that names the interpreter, the coverage.py version,
    and the package location, or exit non-zero with a one-line reason.
``measure``
    Start coverage, run a console script in this process, and save one parallel
    data file when the process ends.
``report``
    Combine data files and write per-file line coverage as JSON.
"""

from __future__ import annotations

import argparse
import atexit
import glob
import importlib
import importlib.util
import json
import os
import runpy
import signal
import sys
import tempfile
from pathlib import Path

EXIT_NO_COVERAGE = 97
EXIT_NO_PACKAGE = 98
EXIT_NO_DATA = 99

_WORKER_DIR = os.path.dirname(os.path.abspath(__file__))


def _fail(code: int, message: str) -> None:
    print(f"asago-orch coverage: {message}", file=sys.stderr)
    raise SystemExit(code)


def _drop_worker_dir() -> None:
    """Remove this script's directory from ``sys.path``.

    Python puts a script's directory first on the path. Here that directory
    belongs to orch and must not shadow anything the component imports.
    """

    sys.path[:] = [
        entry
        for entry in sys.path
        if not entry or os.path.abspath(entry) != _WORKER_DIR
    ]


def _tool_path(tool_dir: str | None) -> str | None:
    if not tool_dir:
        return None
    major, minor = sys.version_info[:2]
    return os.path.join(tool_dir, f"py{major}.{minor}")


def _load_coverage(tool_dir: str | None):
    # The component's own coverage wins. The tool directory is appended, never
    # prepended, so it cannot shadow a dependency of the measured package.
    try:
        return importlib.import_module("coverage")
    except ImportError:
        pass
    candidate = _tool_path(tool_dir)
    if candidate is None or not os.path.isdir(candidate):
        _fail(
            EXIT_NO_COVERAGE,
            f"coverage is not installed for Python "
            f"{sys.version_info.major}.{sys.version_info.minor} "
            f"({sys.executable}); run scripts/setup-coverage.sh",
        )
    sys.path.append(candidate)
    importlib.invalidate_caches()
    try:
        return importlib.import_module("coverage")
    except ImportError as exc:
        _fail(EXIT_NO_COVERAGE, f"cannot import coverage from {candidate}: {exc}")


def _package_spec(package: str):
    try:
        spec = importlib.util.find_spec(package)
    except (ImportError, ValueError):
        spec = None
    if spec is None or not spec.submodule_search_locations:
        _fail(
            EXIT_NO_PACKAGE,
            f"package '{package}' is not installed for {sys.executable}",
        )
    return spec


def _probe(args: argparse.Namespace) -> int:
    coverage = _load_coverage(args.tool_dir)
    spec = _package_spec(args.package)
    try:
        importlib.import_module("coverage.tracer")
        c_tracer = True
    except ImportError:
        c_tracer = False
    print(
        json.dumps(
            {
                "python": ".".join(str(part) for part in sys.version_info[:3]),
                "coverage_version": coverage.__version__,
                "coverage_file": coverage.__file__,
                "c_tracer": c_tracer,
                "package_dir": list(spec.submodule_search_locations)[0],
            }
        )
    )
    return 0


def _measure(args: argparse.Namespace, command: list[str]) -> int:
    if not command:
        _fail(2, "measure needs a command after --")
    script = command[0]
    coverage = _load_coverage(args.tool_dir)
    _package_spec(args.package)
    os.makedirs(args.data_dir, exist_ok=True)

    # The component's own pyproject may carry coverage settings. Ignore them so
    # every component is measured the same way.
    recorder = coverage.Coverage(
        data_file=os.path.join(args.data_dir, ".coverage"),
        data_suffix=True,
        source_pkgs=[args.package],
        config_file=False,
        messages=False,
    )
    finished: list[bool] = []

    def finish() -> None:
        if finished:
            return
        finished.append(True)
        recorder.stop()
        recorder.save()

    def on_sigterm(_signum: int, _frame: object) -> None:
        finish()
        signal.signal(signal.SIGTERM, signal.SIG_DFL)
        os.kill(os.getpid(), signal.SIGTERM)

    # atexit runs after non-daemon threads are joined, so late thread work is
    # still recorded. SIGTERM, which orch sends on timeout, would skip it.
    atexit.register(finish)
    signal.signal(signal.SIGTERM, on_sigterm)

    sys.argv = list(command)
    sys.path.insert(0, os.path.dirname(os.path.abspath(script)))
    recorder.start()
    runpy.run_path(script, run_name="__main__")
    return 0


def _package_files(source_dir: Path) -> list[Path]:
    return sorted(
        path
        for path in source_dir.rglob("*.py")
        if "__pycache__" not in path.parts and ".venv" not in path.parts
    )


def _module_name(path: Path, source_dir: Path) -> str:
    relative = path.relative_to(source_dir.parent).with_suffix("")
    parts = list(relative.parts)
    if parts[-1] == "__init__":
        parts.pop()
    return ".".join(parts)


def _write_alias_rcfile(
    scratch: Path, source_dir: Path, package: str, extra_aliases: list[str]
) -> Path:
    # Data from another worktree or an installed copy of the same package
    # is mapped onto the checkout so every file has one name.
    aliases = [str(source_dir), f"*/site-packages/{package}"]
    aliases += [str(Path(item)) for item in extra_aliases]
    rcfile = scratch / "coveragerc"
    rcfile.write_text(
        "[run]\n"
        f"data_file = {scratch / '.coverage'}\n"
        "[paths]\n"
        "source =\n" + "".join(f"    {alias}\n" for alias in aliases),
        encoding="utf-8",
    )
    return rcfile


def _candidate_files(data, source_dir: Path) -> list[Path]:
    measured = {
        Path(name).resolve()
        for name in data.measured_files()
        if Path(name).resolve().is_relative_to(source_dir)
    }
    # A module no process imported is absent from the data; list it so it
    # appears with zero coverage.
    return sorted(measured | set(_package_files(source_dir)))


def _analyse_files(
    analysis, candidates: list[Path], checkout: Path, source_dir: Path
) -> tuple[list[dict], list[dict]]:
    files = []
    errors = []
    for path in candidates:
        try:
            _, statements, _, missing, _ = analysis.analysis2(str(path))
        except Exception as exc:  # noqa: BLE001 - one bad file must not hide the rest
            errors.append({"path": str(path), "error": f"{type(exc).__name__}: {exc}"})
            continue
        files.append(_file_entry(path, statements, missing, checkout, source_dir))
    return files, errors


def _file_entry(
    path: Path, statements, missing, checkout: Path, source_dir: Path
) -> dict:
    missing_set = set(missing)
    executed = [line for line in statements if line not in missing_set]
    total = len(statements)
    return {
        "path": path.relative_to(checkout).as_posix(),
        "module": _module_name(path, source_dir),
        "statements": total,
        "executed": len(executed),
        "percent": round(100.0 * len(executed) / total, 2) if total else 100.0,
        "executed_lines": executed,
        "missing_lines": sorted(missing_set),
    }


def _report(args: argparse.Namespace) -> int:
    request = json.loads(Path(args.request).read_text(encoding="utf-8"))
    coverage = _load_coverage(request.get("tool_dir"))
    source_dir = Path(request["source_dir"]).resolve()
    checkout = Path(request["checkout"]).resolve()
    package = request["package"]
    data_dirs = [str(Path(item).resolve()) for item in request["data_dirs"]]

    with tempfile.TemporaryDirectory(prefix="asago-orch-coverage-") as scratch:
        rcfile = _write_alias_rcfile(
            Path(scratch), source_dir, package, request.get("aliases", [])
        )
        data_files = sorted(
            {name for item in data_dirs for name in glob.glob(f"{item}/.coverage.*")}
        )
        if not data_files:
            _fail(EXIT_NO_DATA, "no coverage data files in the given directories")
        # An explicit data_file wins over a caller's COVERAGE_FILE, which would
        # otherwise rename the files combine looks for.
        analysis = coverage.Coverage(
            data_file=str(Path(scratch) / ".coverage"),
            config_file=str(rcfile),
            messages=False,
        )
        # keep=True leaves the run records untouched.
        analysis.combine(data_paths=data_dirs, strict=True, keep=True)
        files, errors = _analyse_files(
            analysis,
            _candidate_files(analysis.get_data(), source_dir),
            checkout,
            source_dir,
        )

    document = {
        "python": ".".join(str(part) for part in sys.version_info[:3]),
        "coverage_version": coverage.__version__,
        "data_files": len(data_files),
        "files": files,
        "errors": errors,
    }
    Path(args.out).write_text(
        json.dumps(document, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    command: list[str] = []
    if "--" in arguments:
        split = arguments.index("--")
        arguments, command = arguments[:split], arguments[split + 1 :]

    parser = argparse.ArgumentParser(prog="worker.py")
    commands = parser.add_subparsers(dest="command", required=True)

    probe = commands.add_parser("probe")
    probe.add_argument("--package", required=True)
    probe.add_argument("--tool-dir", default="")

    measure = commands.add_parser("measure")
    measure.add_argument("--package", required=True)
    measure.add_argument("--data-dir", required=True)
    measure.add_argument("--tool-dir", default="")

    report = commands.add_parser("report")
    report.add_argument("--request", required=True)
    report.add_argument("--out", required=True)

    args = parser.parse_args(arguments)
    _drop_worker_dir()
    if args.command == "probe":
        return _probe(args)
    if args.command == "measure":
        return _measure(args, command)
    return _report(args)


if __name__ == "__main__":
    raise SystemExit(main())
