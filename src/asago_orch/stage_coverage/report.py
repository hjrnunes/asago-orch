"""Combine stage coverage data from several runs into a per-line report.

Coverage data records which lines ran in one version of the code. The report
therefore groups data by component and code state (commit plus dirty-diff
digest), reads source from the component checkout, and refuses to map data
onto a checkout whose state differs from the one the data came from.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import tempfile
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from asago_orch.config import ProjectsConfig
from asago_orch.pins import repository_state
from asago_orch.run.record import STAGE_FILENAME, RunRecordError, read_run
from asago_orch.stage_coverage.capture import WORKER_PATH

REPORT_SCHEMA_VERSION = 1
REPORT_JSON = "coverage-report.json"
REPORT_TEXT = "coverage-summary.txt"
WORKER_TIMEOUT_S = 600.0


class CoverageReportError(RuntimeError):
    """The recorded coverage cannot be reported as asked."""


_EMPTY_DIFF_SHA256 = hashlib.sha256(b"").hexdigest()


def code_identity(
    commit: str | None, diff_sha256: str | None
) -> tuple[str | None, str | None]:
    """Return what decides which source lines exist: commit and tracked diff.

    A checkout that is dirty only through untracked files has an empty tracked
    diff and the same lines as a clean one, so it gets the same identity.
    """

    return commit, None if diff_sha256 in (None, _EMPTY_DIFF_SHA256) else diff_sha256


@dataclass(frozen=True)
class CapturedStage:
    """One stage record that ran under coverage."""

    run_id: str
    stage_id: str
    data_dir: Path
    coverage: dict[str, Any]

    @property
    def owner(self) -> str:
        return str(self.coverage["owner"])

    @property
    def state(self) -> tuple[str | None, str | None]:
        owner_state = self.coverage.get("owner_state") or {}
        return code_identity(
            owner_state.get("commit"), owner_state.get("dirty_diff_sha256")
        )

    def data_files(self) -> list[Path]:
        return sorted(self.data_dir.glob(".coverage.*"))


def collect(run_dirs: Sequence[Path]) -> list[CapturedStage]:
    """Return every stage with coverage data in the given run directories."""

    captured: list[CapturedStage] = []
    for run_dir in run_dirs:
        try:
            run_id = str(read_run(run_dir)["run_id"])
        except RunRecordError as exc:
            raise CoverageReportError(str(exc)) from exc
        for stage_file in sorted(Path(run_dir).glob(f"stages/*/{STAGE_FILENAME}")):
            try:
                document = json.loads(stage_file.read_text(encoding="utf-8"))
            except (OSError, json.JSONDecodeError) as exc:
                raise CoverageReportError(
                    f"unreadable stage record: {stage_file}"
                ) from exc
            coverage = document.get("coverage") if isinstance(document, dict) else None
            if not isinstance(coverage, dict) or not coverage.get("enabled"):
                continue
            stage = CapturedStage(
                run_id=run_id,
                stage_id=str(document.get("id")),
                data_dir=stage_file.parent / str(coverage["data_dir"]),
                coverage=coverage,
            )
            if stage.data_files():
                captured.append(stage)
    return captured


def _package_dir(checkout: Path, package: str) -> Path:
    for candidate in (checkout / "src" / package, checkout / package):
        if (candidate / "__init__.py").is_file():
            return candidate
    raise CoverageReportError(
        f"package '{package}' not found under {checkout} (looked in src/ and the root)"
    )


def _describe_state(state: tuple[str | None, str | None]) -> str:
    commit, digest = state
    short = (commit or "unknown")[:12]
    return f"{short} (plus uncommitted diff {digest[:12]})" if digest else short


def _run_worker(
    interpreter: str,
    request: dict[str, Any],
    tool_dir: Path | None,
) -> dict[str, Any]:
    with tempfile.TemporaryDirectory(prefix="asago-orch-report-") as scratch:
        request_path = Path(scratch) / "request.json"
        out_path = Path(scratch) / "out.json"
        request["tool_dir"] = str(tool_dir) if tool_dir is not None else ""
        request_path.write_text(json.dumps(request), encoding="utf-8")
        try:
            completed = subprocess.run(
                [
                    interpreter,
                    str(WORKER_PATH),
                    "report",
                    "--request",
                    str(request_path),
                    "--out",
                    str(out_path),
                ],
                capture_output=True,
                text=True,
                timeout=WORKER_TIMEOUT_S,
                check=False,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise CoverageReportError(f"coverage worker failed: {exc}") from exc
        if completed.returncode != 0:
            reason = (completed.stderr.strip().splitlines() or ["no output"])[-1]
            raise CoverageReportError(f"coverage worker failed: {reason}")
        return json.loads(out_path.read_text(encoding="utf-8"))


def _summarise(files: list[dict[str, Any]]) -> dict[str, Any]:
    statements = sum(item["statements"] for item in files)
    executed = sum(item["executed"] for item in files)
    return {
        "modules": len(files),
        "modules_never_executed": sum(
            1 for item in files if item["statements"] and not item["executed"]
        ),
        "statements": statements,
        "executed": executed,
        "percent": round(100.0 * executed / statements, 2) if statements else 100.0,
    }


def build_report(
    config: ProjectsConfig,
    run_dirs: Sequence[Path],
    *,
    tool_dir: Path | None = None,
) -> dict[str, Any]:
    """Combine the coverage data of ``run_dirs`` into one report document."""

    captured = collect(run_dirs)
    if not captured:
        raise CoverageReportError(
            "no coverage data found; run 'asago-orch run --coverage' first"
        )

    groups: dict[tuple, list[CapturedStage]] = defaultdict(list)
    for stage in captured:
        groups[(stage.owner, *stage.state)].append(stage)

    components: list[dict[str, Any]] = []
    warnings: list[str] = []
    for key in sorted(groups, key=lambda item: tuple(str(part) for part in item)):
        stages = groups[key]
        owner = key[0]
        state = stages[0].state
        repository = config.repository(owner)
        found = repository_state(repository.path)
        # repository_state hashes the diff only for a dirty checkout, and the
        # recorded state does the same; an unhashed clean state normalises away.
        current = code_identity(found["commit"], found["dirty_diff_sha256"])
        if current != state:
            raise CoverageReportError(
                f"'{owner}' data came from code at {_describe_state(state)} but "
                f"the checkout {repository.path} is at {_describe_state(current)}; "
                "check out the recorded commit (for example in a git worktree "
                "and set the repository's path_env) and run the report again"
            )
        package = str(stages[0].coverage["package"])
        probes = {item.coverage.get("python") for item in stages}
        request = {
            "package": package,
            "checkout": str(repository.path),
            "source_dir": str(_package_dir(repository.path, package)),
            "data_dirs": [str(item.data_dir) for item in stages],
            "aliases": sorted({str(item.coverage["package_dir"]) for item in stages}),
        }
        worker = _run_worker(repository.python, request, tool_dir)
        if probes != {worker["python"]}:
            warnings.append(
                f"'{owner}' was measured on Python {sorted(map(str, probes))} but "
                f"analysed on {worker['python']}; executable-line sets can differ "
                "slightly between Python versions"
            )
        for item in worker["errors"]:
            warnings.append(f"{item['path']}: {item['error']}")
        files = sorted(worker["files"], key=lambda item: item["module"])
        components.append(
            {
                "owner": owner,
                "distribution": repository.package,
                "package": package,
                "checkout": str(repository.path),
                "commit": state[0],
                "dirty_diff_sha256": state[1],
                "python": worker["python"],
                "coverage_version": worker["coverage_version"],
                "runs": sorted({item.run_id for item in stages}),
                "stages": sorted({item.stage_id for item in stages}),
                "data_files": worker["data_files"],
                "totals": _summarise(files),
                "modules": files,
            }
        )

    return {
        "schema_version": REPORT_SCHEMA_VERSION,
        "generated_at": datetime.now(UTC).isoformat(),
        "inputs": [
            {
                "run_id": item.run_id,
                "stage": item.stage_id,
                "owner": item.owner,
                "commit": item.state[0],
                "data_files": len(item.data_files()),
            }
            for item in captured
        ],
        "components": components,
        "warnings": warnings,
    }


def render_summary(report: dict[str, Any]) -> str:
    """Render the report as a short per-module text table."""

    lines = [
        "Stage coverage report",
        "Lines listed as missing were not reached by the recorded runs. That is "
        "evidence about those runs, not proof that the code is dead.",
    ]
    for component in report["components"]:
        totals = component["totals"]
        state = _describe_state((component["commit"], component["dirty_diff_sha256"]))
        lines += [
            "",
            f"{component['owner']} ({component['distribution']}) at {state}",
            f"  runs: {', '.join(component['runs'])}",
            f"  stages: {', '.join(component['stages'])}; "
            f"data files: {component['data_files']}; "
            f"Python {component['python']}; "
            f"coverage.py {component['coverage_version']}",
            f"  total: {totals['executed']}/{totals['statements']} statements "
            f"({totals['percent']:.1f}%); {totals['modules_never_executed']} of "
            f"{totals['modules']} modules never executed",
            "",
            f"  {'module':<56} {'stmts':>6} {'exec':>6} {'cover':>7}",
        ]
        for item in component["modules"]:
            lines.append(
                f"  {item['module']:<56} {item['statements']:>6} "
                f"{item['executed']:>6} {item['percent']:>6.1f}%"
            )
    if report["warnings"]:
        lines += ["", "Warnings:", *(f"  {warning}" for warning in report["warnings"])]
    return "\n".join(lines) + "\n"


def write_report(report: dict[str, Any], out_dir: Path) -> tuple[Path, Path]:
    """Write the JSON report and text summary under ``out_dir``."""

    out_dir.mkdir(parents=True, exist_ok=True)
    json_path = out_dir / REPORT_JSON
    text_path = out_dir / REPORT_TEXT
    json_path.write_text(
        json.dumps(report, indent=2, sort_keys=True) + "\n", encoding="utf-8"
    )
    text_path.write_text(render_summary(report), encoding="utf-8")
    return json_path, text_path
