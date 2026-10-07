"""Tests for the doctor checks and their findings."""

from __future__ import annotations

import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from config_keys import write_target_server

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


def _operations_config(
    tmp_path: Path,
    bundles: dict[str, tuple[list[str], list[str]]],
    *,
    exposed: dict[str, list[str]],
    broken: tuple[str, ...] = (),
) -> SimpleNamespace:
    """Return a config whose bundles and target checkout are in ``tmp_path``."""

    root = tmp_path / "bundles"
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    root.mkdir()
    (root / "shared").mkdir()
    for key in (*bundles, *broken):
        (root / key).mkdir()
        (root / key / "target.yaml").write_text("", encoding="utf-8")
    for key, tools in exposed.items():
        write_target_server(checkout, key, tools)

    def target_bundle(key: str) -> SimpleNamespace:
        if key in broken or key not in bundles:
            raise ConfigError(f"target bundle {key!r} is broken")
        read_only, mutating = bundles[key]
        return SimpleNamespace(
            discovery=SimpleNamespace(
                read_only_operations=tuple(read_only),
                mutating_operations=tuple(mutating),
            )
        )

    return _config(
        tmp_path,
        repositories={"target": SimpleNamespace(path=checkout)},
        target_bundle_root=root,
        target_bundle=target_bundle,
    )


def test_target_operations_report_each_bundle_with_its_counts(tmp_path: Path) -> None:
    config = _operations_config(
        tmp_path,
        {"a": (["get"], ["put"]), "b": (["look"], [])},
        exposed={"a": ["put", "get"], "b": ["look"]},
    )

    assert list(doctor.check_target_operations(config, None)) == [
        Finding("line", "target operations: a 2 exposed (1 read-only, 1 mutating)"),
        Finding("line", "target operations: b 1 exposed (1 read-only, 0 mutating)"),
    ]


def test_target_operations_name_every_unclassified_and_unexposed_operation(
    tmp_path: Path,
) -> None:
    config = _operations_config(
        tmp_path,
        {"a": (["get", "old_read"], ["put", "old_write"])},
        exposed={"a": ["get", "put", "zap", "wipe"]},
    )

    findings = list(doctor.check_target_operations(config, "a"))

    neither = (
        "is exposed but listed in neither read_only_operations nor mutating_operations"
    )
    assert [f.text for f in findings if f.kind == "problem"] == [
        f"target 'a': operation 'wipe' {neither}",
        f"target 'a': operation 'zap' {neither}",
        "target 'a': read_only_operations lists 'old_read', "
        "which the target does not expose",
        "target 'a': mutating_operations lists 'old_write', "
        "which the target does not expose",
    ]
    assert findings[-1] == Finding(
        "line", "target operations: a 4 exposed (2 read-only, 2 mutating)"
    )


def test_target_operations_report_a_server_file_that_cannot_be_read(
    tmp_path: Path,
) -> None:
    config = _operations_config(tmp_path, {"a": ([], [])}, exposed={})

    findings = list(doctor.check_target_operations(config, "a"))

    assert [f.kind for f in findings] == ["problem"]
    assert findings[0].text.startswith("target 'a': cannot read ")


def test_target_operations_leave_an_unloadable_bundle_to_the_bundle_check(
    tmp_path: Path,
) -> None:
    config = _operations_config(tmp_path, {}, exposed={}, broken=("a",))

    assert list(doctor.check_target_operations(config, "a")) == []
    assert list(doctor.check_target_operations(config, None)) == [
        Finding("problem", "target bundle 'a' is broken")
    ]


def test_target_operations_need_a_target_checkout(tmp_path: Path) -> None:
    missing = _config(
        tmp_path,
        repositories={"target": SimpleNamespace(path=tmp_path / "gone")},
        target_bundle_root=tmp_path,
    )
    absent = _config(tmp_path, repositories={}, target_bundle_root=tmp_path)

    assert list(doctor.check_target_operations(missing, None)) == []
    assert list(doctor.check_target_operations(absent, None)) == []


def test_target_operations_skip_a_missing_bundle_root(tmp_path: Path) -> None:
    config = _operations_config(tmp_path, {}, exposed={})
    config.target_bundle_root = tmp_path / "no-bundles"

    assert list(doctor.check_target_operations(config, None)) == []


def _tool(tmp_path: Path, **overrides) -> Tool:
    interpreter = tmp_path / "python"
    interpreter.write_text("", encoding="utf-8")
    fields = {
        "key": "garak",
        "repository": "https://example.invalid/garak.git",
        "revision": "a" * 40,
        "interpreter": interpreter,
        "checkout": None,
    }
    fields.update(overrides)
    return Tool(**fields)


def test_check_tool_accepts_an_interpreter_without_a_checkout(tmp_path: Path) -> None:
    tool = _tool(tmp_path)

    assert doctor.check_tool(tool) == (f"ok  {tool.interpreter}", None, None)


def test_check_tool_accepts_a_checkout_at_the_expected_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    tool = _tool(tmp_path, checkout=checkout)
    monkeypatch.setattr(doctor, "_git_head", lambda repository: "a" * 40)

    assert doctor.check_tool(tool) == (f"ok  {tool.interpreter}", None, None)


def _fake_git(monkeypatch: pytest.MonkeyPatch, outcome) -> list[list[str]]:
    calls: list[list[str]] = []

    def run(argv, **kwargs):
        calls.append(argv)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(doctor.subprocess, "run", run)
    return calls


def test_git_head_returns_the_revision_git_prints(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    done = subprocess.CompletedProcess([], 0, stdout="abc123\n", stderr="")
    calls = _fake_git(monkeypatch, done)

    assert doctor._git_head(tmp_path) == "abc123"
    assert calls == [["git", "-C", str(tmp_path), "rev-parse", "HEAD"]]


@pytest.mark.parametrize(
    "outcome",
    [
        subprocess.CompletedProcess([], 128, stdout="", stderr="not a repository"),
        FileNotFoundError("git"),
        subprocess.TimeoutExpired("git", 10),
    ],
    ids=["git-fails", "git-missing", "git-times-out"],
)
def test_git_head_reports_no_revision_when_git_cannot_answer(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, outcome
) -> None:
    _fake_git(monkeypatch, outcome)

    assert doctor._git_head(tmp_path) is None


def test_read_contract_lock_returns_a_json_object(tmp_path: Path) -> None:
    lock = tmp_path / "CONTRACT.lock"
    lock.write_text('{"files": {"a": "digest"}}', encoding="utf-8")
    problems: list[str] = []

    assert doctor._read_contract_lock(lock, "c authority", problems) == {
        "files": {"a": "digest"}
    }
    assert problems == []


@pytest.mark.parametrize(
    ("content", "message"),
    [
        (None, "c mirror lock file missing: {path}"),
        ("[1, 2]", "c mirror lock file must contain a JSON object: {path}"),
        ("{not json", "c mirror lock file is invalid: {path} (Expecting property"),
        (b"\xff\xfe", "c mirror lock file is invalid: {path} ('utf-8' codec"),
    ],
    ids=["missing", "not-an-object", "malformed-json", "not-utf8"],
)
def test_read_contract_lock_reports_an_unusable_lock_as_a_problem(
    tmp_path: Path, content, message: str
) -> None:
    lock = tmp_path / "CONTRACT.lock"
    if isinstance(content, str):
        lock.write_text(content, encoding="utf-8")
    elif content is not None:
        lock.write_bytes(content)
    problems: list[str] = []

    assert doctor._read_contract_lock(lock, "c mirror", problems) == {}
    assert len(problems) == 1
    assert problems[0].startswith(message.format(path=lock))


@pytest.mark.parametrize(
    ("document", "digest", "problem"),
    [
        ({"files": {"a": "d1"}}, "d1", None),
        ({}, None, "c mirror lock has no files mapping"),
        ({"files": ["a"]}, None, "c mirror lock has no files mapping"),
        ({"files": {}}, None, "c mirror lock has no digest for a"),
        ({"files": {"a": 7}}, None, "c mirror lock has no digest for a"),
    ],
    ids=["digest", "no-files", "files-not-a-mapping", "no-entry", "digest-not-text"],
)
def test_lock_file_digest_returns_the_recorded_digest_or_a_problem(
    document, digest, problem
) -> None:
    problems: list[str] = []

    assert doctor._lock_file_digest(document, "a", "c mirror", problems) == digest
    assert problems == ([problem] if problem else [])
