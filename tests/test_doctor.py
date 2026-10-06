"""Tests for the doctor checks and their findings."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from asago_orch import doctor
from asago_orch.config import ConfigError, Tool
from asago_orch.doctor import Finding
from asago_orch.run import abandoned


def test_doctor_tool_check_reports_missing_runtime_and_wrong_revision(
    tmp_path: Path,
) -> None:
    missing = Tool(
        key="garak",
        repository="https://example.invalid/garak.git",
        revision="0" * 40,
        interpreter=tmp_path / "absent" / "python",
        checkout=tmp_path / "absent-checkout",
    )
    state, problem, warning = doctor.check_tool(missing)
    assert state.startswith("MISSING")
    assert problem is None
    assert "setup-garak.sh" in warning

    checkout = tmp_path / "checkout"
    checkout.mkdir()
    interpreter = tmp_path / "python"
    interpreter.write_text("", encoding="utf-8")
    not_a_repository = Tool(
        key="garak",
        repository="https://example.invalid/garak.git",
        revision="0" * 40,
        interpreter=interpreter,
        checkout=checkout,
    )
    state, problem, warning = doctor.check_tool(not_a_repository)
    assert state.startswith("REVISION")
    assert "expected " + "0" * 40 in problem
    assert warning is None


@pytest.mark.parametrize(
    ("problems", "warnings", "expected", "code"),
    [
        ([], [], ["\nenvironment ok"], 0),
        ([], ["w"], ["\n1 warning(s):", "  - w", "\nenvironment ok"], 0),
        (["p", "q"], [], ["\n2 problem(s):", "  - p", "  - q"], 1),
        (["p"], ["w"], ["\n1 warning(s):", "  - w", "\n1 problem(s):", "  - p"], 1),
    ],
)
def test_summary_lists_warnings_then_problems(
    problems, warnings, expected, code
) -> None:
    assert doctor.summary(problems, warnings) == (expected, code)


def _config(tmp_path: Path, **overrides) -> SimpleNamespace:
    fields = {
        "source": tmp_path / "projects.yaml",
        "python_floor": ">=3.11",
        "repositories": {},
        "contracts": (),
        "tools": {},
        "target_bundle_root": tmp_path / "no-bundles",
    }
    fields.update(overrides)
    return SimpleNamespace(**fields)


def test_check_yields_lines_and_problems_in_report_order(tmp_path: Path) -> None:
    present = tmp_path / "present"
    present.mkdir()
    config = _config(
        tmp_path,
        repositories={
            "b": SimpleNamespace(path=tmp_path / "gone", interpreter=None),
            "a": SimpleNamespace(path=present, interpreter=present / "python"),
        },
    )

    findings = list(doctor.check(config, None, None))

    assert findings == [
        Finding("line", f"config: {tmp_path / 'projects.yaml'}"),
        Finding("line", "python floor: >=3.11"),
        Finding("problem", f"a: interpreter missing: {present / 'python'}"),
        Finding("line", f"  a          MISSING VENV {present / 'python'}"),
        Finding("problem", f"b: path missing: {tmp_path / 'gone'}"),
        Finding("line", f"  b          MISSING PATH {tmp_path / 'gone'}"),
        Finding("line", "contracts: none configured"),
        Finding("problem", "no shared contracts configured"),
    ]


def test_check_reports_unknown_target_and_abandoned_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unknown(target_id: str):
        raise ConfigError(f"target bundle {target_id!r} is missing")

    monkeypatch.setattr(abandoned, "list_processes", lambda: [])
    stage = tmp_path / "runs" / "run-dead" / "stages" / "generate" / "stage.json"
    stage.parent.mkdir(parents=True)
    stage.write_text(json.dumps({"id": "generate", "status": "running"}))
    config = _config(tmp_path, target_bundle=unknown)

    findings = list(doctor.check(config, "nope", tmp_path / "runs"))[4:]

    assert findings[0] == Finding("problem", "target bundle 'nope' is missing")
    assert findings[1] == Finding("line", "abandoned stage records: 1 (left unchanged)")
    assert findings[2].kind == "line"
    assert findings[2].text.startswith("  run-dead/generate running, no live orch")
    assert findings[3].kind == "warning"
    assert findings[3].text.startswith("1 stage record(s) say running")
    assert len(findings) == 4
