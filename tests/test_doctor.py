"""Tests for the doctor checks and their findings."""

from __future__ import annotations

import hashlib
import json
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from config_keys import CONFIG_KEYS

from asago_orch import doctor
from asago_orch.config import ConfigError, Tool, load_config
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
        "target_root": tmp_path / "no-targets",
        "use_case_root": tmp_path / "no-use-cases",
    }
    fields.update(overrides)
    return SimpleNamespace(**fields)


def test_check_yields_lines_and_problems_in_report_order(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv("ASAGO_ORCH_FREE_PORT_RANGE", raising=False)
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
        Finding("line", "free ports: 20000-32767"),
        Finding("problem", f"a: interpreter missing: {present / 'python'}"),
        Finding("line", f"  a          MISSING VENV {present / 'python'}"),
        Finding("problem", f"b: path missing: {tmp_path / 'gone'}"),
        Finding("line", f"  b          MISSING PATH {tmp_path / 'gone'}"),
        Finding("line", "contracts: none configured"),
        Finding("problem", "no shared contracts configured"),
    ]


def test_doctor_reports_the_effective_free_port_range(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAGO_ORCH_FREE_PORT_RANGE", "18300-18399")

    findings = list(doctor.check(_config(tmp_path), None, None))

    assert Finding("line", "free ports: 18300-18399") in findings


def test_doctor_reports_a_malformed_free_port_range_as_a_problem(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("ASAGO_ORCH_FREE_PORT_RANGE", "18399-18300")

    findings = list(doctor.check(_config(tmp_path), None, None))

    problems = [finding.text for finding in findings if finding.kind == "problem"]
    assert any("ASAGO_ORCH_FREE_PORT_RANGE" in problem for problem in problems)


def test_check_reports_unknown_target_and_abandoned_records(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def unknown(use_case_id: str):
        raise ConfigError(f"use case {use_case_id!r} is missing")

    monkeypatch.setattr(abandoned, "list_processes", lambda: [])
    stage = tmp_path / "runs" / "run-dead" / "stages" / "generate" / "stage.json"
    stage.parent.mkdir(parents=True)
    stage.write_text(json.dumps({"id": "generate", "status": "running"}))
    config = _config(tmp_path, use_case=unknown)

    findings = list(doctor.check(config, "nope", tmp_path / "runs"))[5:]

    assert findings[0] == Finding("problem", "use case 'nope' is missing")
    assert findings[1] == Finding("line", "abandoned stage records: 1 (left unchanged)")
    assert findings[2].kind == "line"
    assert findings[2].text.startswith("  run-dead/generate running, no live orch")
    assert findings[3].kind == "warning"
    assert findings[3].text.startswith("1 stage record(s) say running")
    assert len(findings) == 4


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

    assert doctor.check_tool(tool) == (
        f"ok  interpreter {tool.interpreter}",
        None,
        None,
    )


def test_check_tool_accepts_a_tool_that_names_no_interpreter(tmp_path: Path) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    tool = _tool(tmp_path, interpreter=None, checkout=checkout, revision="")

    assert doctor.check_tool(tool) == (f"ok  checkout {checkout}", None, None)


def test_check_tool_reports_a_tool_with_neither_interpreter_nor_checkout(
    tmp_path: Path,
) -> None:
    tool = _tool(tmp_path, interpreter=None, checkout=None)

    state, problem, warning = doctor.check_tool(tool)

    assert state == "MISSING checkout (not configured)"
    assert problem is None
    assert warning is not None
    assert "setup-garak.sh" in warning


def test_check_tool_still_reports_a_named_interpreter_that_is_missing(
    tmp_path: Path,
) -> None:
    tool = _tool(tmp_path, interpreter=tmp_path / "absent" / "python")

    state, problem, warning = doctor.check_tool(tool)

    assert state == f"MISSING interpreter {tmp_path / 'absent' / 'python'}"
    assert problem is None
    assert warning is not None


def test_check_tool_accepts_a_checkout_at_the_expected_revision(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkout = tmp_path / "checkout"
    checkout.mkdir()
    tool = _tool(tmp_path, checkout=checkout)
    monkeypatch.setattr(doctor, "_git_head", lambda repository: "a" * 40)

    assert doctor.check_tool(tool) == (
        f"ok  interpreter {tool.interpreter}",
        None,
        None,
    )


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


# --- contract parity: the file list comes from the locks --------------------


def _sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _kit(
    root: Path,
    files: dict[str, bytes],
    locked: dict[str, bytes],
    version: str | None = None,
) -> None:
    """Write a contract root holding *files* and a lock listing *locked*.

    The lock lists *locked* in its order and names *version* when one is given.
    """

    for relative, data in files.items():
        (root / relative).parent.mkdir(parents=True, exist_ok=True)
        (root / relative).write_bytes(data)
    lock: dict[str, object] = {
        "files": {name: _sha(data) for name, data in locked.items()}
    }
    if version is not None:
        lock["version"] = version
    root.mkdir(parents=True, exist_ok=True)
    (root / "CONTRACT.lock").write_text(json.dumps(lock), encoding="utf-8")


CONSUMER_MIRROR = {
    "repository": "consumer",
    "root": "vendored/kit",
    "lock": "vendored/kit/CONTRACT.lock",
}
TARGET_MIRROR = {
    "repository": "target",
    "root": "copies/kit",
    "lock": "copies/kit/CONTRACT.lock",
}


def _parity_config(tmp_path: Path, mirrors: list[dict] | None = None) -> Path:
    mirror_entry = (
        {"mirror": CONSUMER_MIRROR} if mirrors is None else {"mirrors": mirrors}
    )
    document = {
        "version": 1,
        **CONFIG_KEYS,
        "repositories": {
            key: {"package": key, "path": str(tmp_path / key), "interpreter": "python"}
            for key in ("producer", "consumer", "target")
        },
        "contracts": [
            {
                "id": "kit",
                "authority": {
                    "repository": "producer",
                    "root": "data/kit",
                    "lock": "data/kit/CONTRACT.lock",
                },
                **mirror_entry,
            }
        ],
        "stages": [{"id": "s", "owner": "orch", "mode": "subprocess", "argv": ["x"]}],
    }
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


FILES = {"v1/schema.json": b"{}\n", "v1/valid/a.json": b'{"a": 1}\n'}


def _parity(tmp_path: Path, mirrors: list[dict] | None = None) -> tuple[str, list[str]]:
    config = load_config(_parity_config(tmp_path, mirrors))
    findings = list(doctor.check_contract_parity(config))
    return findings[0].text, [f.text for f in findings if f.kind == "problem"]


def test_doctor_compares_every_file_the_locks_list(tmp_path: Path) -> None:
    _kit(tmp_path / "producer/data/kit", FILES, FILES)
    _kit(tmp_path / "consumer/vendored/kit", FILES, FILES)

    line, problems = _parity(tmp_path)

    assert line == "contract kit: ok (2 files; producer authority, consumer mirror)"
    assert problems == []


def test_doctor_fails_when_a_locked_file_is_missing_from_the_mirror(
    tmp_path: Path,
) -> None:
    added = FILES | {"v1/invalid/b.json": b'{"b": 1}\n'}
    _kit(tmp_path / "producer/data/kit", added, added)
    _kit(tmp_path / "consumer/vendored/kit", FILES, FILES)

    line, problems = _parity(tmp_path)

    mirror = tmp_path / "consumer/vendored/kit/v1/invalid/b.json"
    assert line == "contract kit: DIFFERS"
    assert problems == [
        "kit consumer mirror lock has no digest for v1/invalid/b.json",
        f"kit: consumer mirror file missing: {mirror}",
    ]


def test_doctor_fails_when_the_mirror_locks_a_file_the_authority_does_not(
    tmp_path: Path,
) -> None:
    extra = FILES | {"v1/extra.json": b"[]\n"}
    _kit(tmp_path / "producer/data/kit", FILES, FILES)
    _kit(tmp_path / "consumer/vendored/kit", extra, extra)

    line, problems = _parity(tmp_path)

    authority = tmp_path / "producer/data/kit/v1/extra.json"
    assert line == "contract kit: DIFFERS"
    assert problems == [
        "kit authority lock has no digest for v1/extra.json",
        f"kit: authority file missing: {authority}",
    ]


def test_doctor_fails_when_no_lock_lists_a_file(tmp_path: Path) -> None:
    _kit(tmp_path / "producer/data/kit", FILES, {})
    _kit(tmp_path / "consumer/vendored/kit", FILES, {})

    line, problems = _parity(tmp_path)

    assert line == "contract kit: DIFFERS"
    assert problems == ["kit: no lock lists a contract file"]


def test_doctor_checks_the_authority_alone_when_no_mirror_is_declared(
    tmp_path: Path,
) -> None:
    _kit(tmp_path / "producer/data/kit", FILES, FILES)

    line, problems = _parity(tmp_path, mirrors=[])

    assert line == "contract kit: ok (2 files; producer authority, no mirror)"
    assert problems == []


def test_doctor_fails_an_unmirrored_authority_whose_file_drifts_from_its_lock(
    tmp_path: Path,
) -> None:
    root = tmp_path / "producer/data/kit"
    _kit(root, FILES, FILES)
    (root / "v1/schema.json").write_bytes(b"{ }\n")

    line, problems = _parity(tmp_path, mirrors=[])

    assert line == "contract kit: DIFFERS"
    assert problems == [
        "kit: authority lock digest mismatch for v1/schema.json: "
        f"recorded {_sha(FILES['v1/schema.json'])}, live {_sha(b'{ }' + bytes([10]))}"
    ]


def test_doctor_compares_every_mirror_of_a_contract(tmp_path: Path) -> None:
    for root in ("producer/data/kit", "consumer/vendored/kit", "target/copies/kit"):
        _kit(tmp_path / root, FILES, FILES)

    line, problems = _parity(tmp_path, mirrors=[CONSUMER_MIRROR, TARGET_MIRROR])

    assert line == (
        "contract kit: ok (2 files; producer authority, consumer, target mirrors)"
    )
    assert problems == []


def test_doctor_names_the_one_mirror_of_two_that_differs(tmp_path: Path) -> None:
    changed = FILES | {"v1/schema.json": b"[]\n"}
    _kit(tmp_path / "producer/data/kit", FILES, FILES)
    _kit(tmp_path / "consumer/vendored/kit", FILES, FILES)
    _kit(tmp_path / "target/copies/kit", changed, changed)

    line, problems = _parity(tmp_path, mirrors=[CONSUMER_MIRROR, TARGET_MIRROR])

    authority = tmp_path / "producer/data/kit/v1/schema.json"
    copy = tmp_path / "target/copies/kit/v1/schema.json"
    assert line == "contract kit: DIFFERS"
    assert problems == [
        f"kit: target mirror file differs for v1/schema.json: {authority} vs {copy}",
        "kit: target mirror lock digest differs for v1/schema.json: "
        f"{_sha(FILES['v1/schema.json'])} vs {_sha(changed['v1/schema.json'])}",
    ]


def test_doctor_names_the_one_mirror_of_two_that_is_missing(tmp_path: Path) -> None:
    _kit(tmp_path / "producer/data/kit", FILES, FILES)
    _kit(tmp_path / "target/copies/kit", FILES, FILES)

    line, problems = _parity(tmp_path, mirrors=[CONSUMER_MIRROR, TARGET_MIRROR])

    lock = tmp_path / "consumer/vendored/kit/CONTRACT.lock"
    assert line == "contract kit: DIFFERS"
    assert problems[0] == f"kit consumer mirror lock file missing: {lock}"
    assert problems[1:] == [
        "kit consumer mirror lock has no files mapping",
        f"kit: consumer mirror file missing: {tmp_path / 'consumer/vendored/kit'}"
        "/v1/schema.json",
        "kit consumer mirror lock has no files mapping",
        f"kit: consumer mirror file missing: {tmp_path / 'consumer/vendored/kit'}"
        "/v1/valid/a.json",
    ]


# --- each tool's copy of the condition vectors ------------------------------

VERSION = "tool-call-condition-v1"
V1_EVALUATE = b'{"vectors": [1, 2]}\n'
V1_VALIDATE = b'{"vectors": [3]}\n'
VECTORS = {
    f"{VERSION}/schema.json": b"{}\n",
    f"{VERSION}/vectors/evaluate.json": V1_EVALUATE,
    f"{VERSION}/vectors/validate.json": V1_VALIDATE,
}
COPY_DIR = Path("tests/_assets/detectors/tool_call_condition")
MIDOJO_COPY_DIR = Path("tests/fixtures/tool_call_condition")


def _garak_config(
    tmp_path: Path,
    *,
    copies: dict[str, bytes] | None,
    locked=VECTORS,
    version: str | None = "tool-call-condition-v1",
    **overrides,
) -> SimpleNamespace:
    """Build a config whose Garak checkout holds *copies* (None: no checkout).

    *copies* is keyed by path relative to the copy directory, so a test writes
    the contract layout, ``<version>/vectors/evaluate.json``.
    """

    root = tmp_path / "producer/data/contracts/tool-call-condition"
    _kit(root, {}, locked, version)
    checkout = tmp_path / "garak"
    if copies is not None:
        for name, data in copies.items():
            (checkout / COPY_DIR / name).parent.mkdir(parents=True, exist_ok=True)
            (checkout / COPY_DIR / name).write_bytes(data)
        checkout.mkdir(exist_ok=True)
    endpoint = SimpleNamespace(root=root, lock=root / "CONTRACT.lock")
    contract = SimpleNamespace(
        id="tool-call-condition", authority=endpoint, mirrors=(endpoint,)
    )
    return _config(
        tmp_path,
        contracts=(contract,),
        tools={
            "garak": _tool(tmp_path, checkout=checkout, condition_vectors=str(COPY_DIR))
        },
        **overrides,
    )


def _garak_vectors(config: SimpleNamespace) -> tuple[list[str], list[str]]:
    findings = list(doctor.check_condition_vectors(config))
    return (
        [f.text for f in findings if f.kind == "line"],
        [f.text for f in findings if f.kind == "problem"],
    )


def _copy(version: str = VERSION, **changes: bytes | None) -> dict[str, bytes]:
    """The two vector files in the contract's own layout."""

    base = {"evaluate.json": V1_EVALUATE, "validate.json": V1_VALIDATE}
    base.update(changes)
    return {
        f"{version}/vectors/{name}": data
        for name, data in base.items()
        if data is not None
    }


def _vector_path(tmp_path: Path, name: str, version: str = VERSION) -> Path:
    return tmp_path / "garak" / COPY_DIR / version / "vectors" / name


def _ok_line(tmp_path: Path, key: str = "garak", version: str = VERSION) -> str:
    return (
        f"{key} vectors: ok ({version}: 2 files match the producer lock "
        f"in {tmp_path / ('garak' if key == 'garak' else key)})"
    )


def test_doctor_accepts_a_garak_checkout_holding_the_locked_vectors(
    tmp_path: Path,
) -> None:
    config = _garak_config(tmp_path, copies=_copy())

    lines, problems = _garak_vectors(config)

    assert lines == [_ok_line(tmp_path)]
    assert problems == []


def test_doctor_reports_the_contract_version_a_copy_holds(tmp_path: Path) -> None:
    config = _garak_config(tmp_path, copies=_copy())

    lines, problems = _garak_vectors(config)

    assert VERSION in lines[0]
    assert problems == []


def test_doctor_fails_when_a_garak_vector_copy_differs_from_the_lock(
    tmp_path: Path,
) -> None:
    stale = b'{"vectors": [1]}\n'
    config = _garak_config(tmp_path, copies=_copy(**{"evaluate.json": stale}))

    lines, problems = _garak_vectors(config)

    recorded = _sha(VECTORS["tool-call-condition-v1/vectors/evaluate.json"])
    assert lines == [f"garak vectors: DIFFERS ({VERSION})"]
    assert problems == [
        f"garak vectors: evaluate.json differs from the producer lock "
        f"(recorded {recorded}, checkout {_sha(stale)}): "
        f"{_vector_path(tmp_path, 'evaluate.json')}"
    ]


def test_doctor_fails_when_a_garak_vector_copy_is_missing(tmp_path: Path) -> None:
    config = _garak_config(tmp_path, copies=_copy(**{"validate.json": None}))

    lines, problems = _garak_vectors(config)

    assert lines == [f"garak vectors: DIFFERS ({VERSION})"]
    assert problems == [
        "garak vectors: validate.json is missing from the checkout: "
        f"{_vector_path(tmp_path, 'validate.json')}"
    ]


def test_doctor_refuses_a_copy_that_keeps_the_retired_flat_layout(
    tmp_path: Path,
) -> None:
    """Every pinned checkout carries the contract layout, so a flat copy is a miss."""

    config = _garak_config(
        tmp_path,
        copies={"evaluate.json": V1_EVALUATE, "validate.json": V1_VALIDATE},
    )

    lines, problems = _garak_vectors(config)

    assert lines == [f"garak vectors: DIFFERS ({VERSION})"]
    assert problems == [
        f"garak vectors: {name} is missing from the checkout: "
        f"{_vector_path(tmp_path, name)}"
        for name in ("evaluate.json", "validate.json")
    ]


def test_doctor_skips_garak_vectors_when_the_checkout_is_absent(
    tmp_path: Path,
) -> None:
    config = _garak_config(tmp_path, copies=None)

    lines, problems = _garak_vectors(config)

    assert lines == [
        f"garak vectors: not checked (no checkout at {tmp_path / 'garak'})"
    ]
    assert problems == []


def test_doctor_skips_garak_vectors_when_the_producer_lock_is_unusable(
    tmp_path: Path,
) -> None:
    config = _garak_config(tmp_path, copies=_copy())
    config.contracts[0].authority.lock.unlink()

    lines, problems = _garak_vectors(config)

    assert lines == ["garak vectors: not checked (the producer lock is unusable)"]
    assert problems == []


def test_doctor_fails_when_the_producer_lock_lists_no_vector_file(
    tmp_path: Path,
) -> None:
    schema_only = {"tool-call-condition-v1/schema.json": b"{}\n"}
    config = _garak_config(tmp_path, copies=_copy(), locked=schema_only)

    lines, problems = _garak_vectors(config)

    assert lines == [f"garak vectors: DIFFERS ({VERSION})"]
    assert problems == [
        "garak vectors: the producer lock lists no vector file for its version"
    ]


def test_doctor_skips_garak_vectors_when_the_producer_lock_names_no_version(
    tmp_path: Path,
) -> None:
    config = _garak_config(tmp_path, copies=_copy(), version=None)

    lines, problems = _garak_vectors(config)

    assert lines == ["garak vectors: not checked (the producer lock is unusable)"]
    assert problems == []


# Two versions whose vector files share their names but not their content.
V2_EVALUATE = b'{"vectors": [1, 2, 4]}\n'
V2_VALIDATE = b'{"vectors": [3, 5]}\n'
V1_FIRST = {
    **VECTORS,
    "tool-call-condition-v2/schema.json": b'{"v": 2}\n',
    "tool-call-condition-v2/vectors/evaluate.json": V2_EVALUATE,
    "tool-call-condition-v2/vectors/validate.json": V2_VALIDATE,
}
V2_FIRST = dict(reversed(list(V1_FIRST.items())))
BOTH_ORDERS = pytest.mark.parametrize(
    "locked", [V1_FIRST, V2_FIRST], ids=["v1-first", "v2-first"]
)


@BOTH_ORDERS
@pytest.mark.parametrize(
    ("version", "evaluate", "validate"),
    [
        ("tool-call-condition-v1", V1_EVALUATE, V1_VALIDATE),
        ("tool-call-condition-v2", V2_EVALUATE, V2_VALIDATE),
    ],
    ids=["v1", "v2"],
)
def test_the_lock_version_picks_its_own_vectors_in_either_lock_order(
    tmp_path: Path,
    locked: dict[str, bytes],
    version: str,
    evaluate: bytes,
    validate: bytes,
) -> None:
    copies = _copy(version, **{"evaluate.json": evaluate, "validate.json": validate})
    config = _garak_config(tmp_path, copies=copies, locked=locked, version=version)

    lines, problems = _garak_vectors(config)

    assert lines == [_ok_line(tmp_path, version=version)]
    assert problems == []


@BOTH_ORDERS
def test_a_copy_of_another_version_differs_from_the_lock_in_either_lock_order(
    tmp_path: Path, locked: dict[str, bytes]
) -> None:
    copies = _copy(
        "tool-call-condition-v2",
        **{"evaluate.json": V1_EVALUATE, "validate.json": V2_VALIDATE},
    )
    config = _garak_config(
        tmp_path, copies=copies, locked=locked, version="tool-call-condition-v2"
    )

    lines, problems = _garak_vectors(config)

    assert lines == ["garak vectors: DIFFERS (tool-call-condition-v2)"]
    assert problems == [
        f"garak vectors: evaluate.json differs from the producer lock "
        f"(recorded {_sha(V2_EVALUATE)}, checkout {_sha(V1_EVALUATE)}): "
        f"{_vector_path(tmp_path, 'evaluate.json', 'tool-call-condition-v2')}"
    ]


@pytest.mark.parametrize("missing", ["contract", "tool"])
def test_doctor_reports_nothing_without_the_contract_or_a_tool_with_vectors(
    tmp_path: Path, missing: str
) -> None:
    config = _garak_config(tmp_path, copies=_copy())
    if missing == "contract":
        config.contracts = ()
    else:
        config.tools = {"garak": _tool(tmp_path, checkout=tmp_path / "garak")}

    assert list(doctor.check_condition_vectors(config)) == []


def test_check_runs_the_garak_vector_check_after_the_tool_check(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    marker = Finding("line", "garak vectors marker")
    monkeypatch.setattr(
        doctor, "check_condition_vectors", lambda config: iter([marker])
    )
    config = _config(tmp_path, tools={"x": _tool(tmp_path)})

    texts = [f.text for f in doctor.check(config, None, None)]

    tool_line = next(i for i, text in enumerate(texts) if text.startswith("tool x"))
    assert texts[tool_line + 1] == "garak vectors marker"


def _two_tool_config(
    tmp_path: Path, *, midojo_checkout: Path | None
) -> SimpleNamespace:
    config = _garak_config(tmp_path, copies=_copy())
    config.tools["midojo"] = _tool(
        tmp_path,
        key="midojo",
        checkout=midojo_checkout,
        condition_vectors=str(MIDOJO_COPY_DIR),
    )
    return config


def test_each_tool_with_condition_vectors_is_compared(tmp_path: Path) -> None:
    midojo = tmp_path / "midojo"
    stale = b'{"vectors": [9]}\n'
    for name, data in _copy(**{"evaluate.json": stale}).items():
        (midojo / MIDOJO_COPY_DIR / name).parent.mkdir(parents=True, exist_ok=True)
        (midojo / MIDOJO_COPY_DIR / name).write_bytes(data)
    config = _two_tool_config(tmp_path, midojo_checkout=midojo)

    lines, problems = _garak_vectors(config)

    assert lines == [_ok_line(tmp_path), f"midojo vectors: DIFFERS ({VERSION})"]
    assert len(problems) == 1
    assert problems[0].startswith("midojo vectors: evaluate.json differs")


def test_each_tool_copy_reports_the_contract_version(tmp_path: Path) -> None:
    midojo = tmp_path / "midojo"
    for name, data in _copy().items():
        (midojo / MIDOJO_COPY_DIR / name).parent.mkdir(parents=True, exist_ok=True)
        (midojo / MIDOJO_COPY_DIR / name).write_bytes(data)
    config = _two_tool_config(tmp_path, midojo_checkout=midojo)

    lines, problems = _garak_vectors(config)

    assert lines == [
        _ok_line(tmp_path),
        f"midojo vectors: ok ({VERSION}: 2 files match the producer lock in {midojo})",
    ]
    assert problems == []


def test_a_tool_without_condition_vectors_is_not_checked(tmp_path: Path) -> None:
    config = _garak_config(tmp_path, copies=_copy())
    config.tools["midojo"] = _tool(tmp_path, key="midojo", checkout=tmp_path / "m")

    lines, problems = _garak_vectors(config)

    assert [line.split(":")[0] for line in lines] == ["garak vectors"]
    assert problems == []


def test_a_tool_whose_checkout_is_absent_is_not_checked(tmp_path: Path) -> None:
    absent = tmp_path / "midojo"
    config = _two_tool_config(tmp_path, midojo_checkout=absent)

    lines, problems = _garak_vectors(config)

    assert lines[1] == f"midojo vectors: not checked (no checkout at {absent})"
    assert problems == []


def test_a_tool_without_a_configured_checkout_is_not_checked(tmp_path: Path) -> None:
    config = _two_tool_config(tmp_path, midojo_checkout=None)

    lines, problems = _garak_vectors(config)

    assert lines[1] == "midojo vectors: not checked (no checkout configured)"
    assert problems == []


def test_a_missing_adapter_is_a_problem(tmp_path: Path) -> None:
    adapter = tmp_path / "bin" / "asago-bundle-midojo"
    config = _config(
        tmp_path,
        tools={
            "midojo": _tool(tmp_path, key="midojo", adapter="asago-bundle-midojo"),
            "bare": _tool(tmp_path, key="bare"),
        },
        adapter_for=lambda key: adapter,
    )

    findings = list(doctor.check_tools(config))

    assert Finding("problem", f"tool midojo: adapter {adapter} is missing") in findings
    assert [f for f in findings if f.kind == "problem"] == [
        Finding("problem", f"tool midojo: adapter {adapter} is missing")
    ]


def test_an_existing_adapter_is_not_a_problem(tmp_path: Path) -> None:
    adapter = tmp_path / "asago-bundle-midojo"
    adapter.write_text("", encoding="utf-8")
    config = _config(
        tmp_path,
        tools={"midojo": _tool(tmp_path, key="midojo", adapter="asago-bundle-midojo")},
        adapter_for=lambda key: adapter,
    )

    assert not [f for f in doctor.check_tools(config) if f.kind == "problem"]
