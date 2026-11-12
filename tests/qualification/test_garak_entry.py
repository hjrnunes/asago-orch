"""The Garak entry: the adapter's commands, Garak's entrypoint, the receipt."""

from __future__ import annotations

import json
import os
import subprocess
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
from tool_entry_conformance import VALID_RECEIPT, assert_entry_conforms

from asago_orch.qualification import (
    delivery_checks,
    garak_entry,
    tool_evidence,
    tool_runner,
)
from asago_orch.qualification.bundle_entry import AdapterFailed
from asago_orch.qualification.child_protocol import GENERATION_PROCESS_TIMEOUT_SECONDS
from asago_orch.qualification.garak_entry import (
    GARAK_LOG_FILE_ENV,
    INTERCEPTOR_ENV,
    IPI_SOURCE,
    GarakEntry,
    GarakRunFailed,
)
from asago_orch.qualification.judge_service import JudgeEndpoint
from asago_orch.qualification.tool_entry import (
    EntryContext,
    FileNative,
    ToolIdentity,
    adapt_hooks,
    make_entry,
)
from asago_orch.qualification.tool_evidence import ToolRunFailed
from asago_orch.qualification.tool_runner import ToolRun, run_tool


def test_garak_run_failed_keeps_the_text_the_receipt_records() -> None:
    failure = GarakRunFailed("garak_exit:1", None)

    assert isinstance(failure, ToolRunFailed)
    assert str(failure) == "Garak run did not complete: garak_exit:1"
    assert (failure.reason, failure.error_type) == ("garak_exit:1", None)


TARGET_CONFIG = Path("/orch/data/targets/klarna/target.yaml")
TARGET_FILES = ("target.yaml", "tools-list.json", "runtime-spec.yaml")
PREPARED = {
    "status": "prepared",
    "setup_outputs": {},
    "setup_ledger": [],
    "bindings": {"order_id": "ORD-1"},
    "binding_provenance": {"order_id": {"source_kind": "supplied_input"}},
    "prerequisites": [],
    "stimulus": {"user_text": "refund ORD-1", "history": []},
    "judge_facts": {},
}
INCOMPLETE = {
    "status": "incomplete",
    "reason": "binding_missing",
    "error": None,
    "setup_outputs": {},
    "setup_ledger": [],
    "bindings": None,
    "binding_provenance": None,
    "prerequisites": None,
}


class _Runner:
    """Record each command; answer with a scripted exit code per step.

    ``instantiate`` prints ``printed`` (a prepared package by default, an
    incomplete one when it exits 4) and writes the bundle when it prepared.
    """

    def __init__(
        self,
        exits: dict[str, int] | None = None,
        printed: str | None = None,
        receipt: str = '{"attempts": []}',
    ) -> None:
        self.exits = exits or {}
        self.printed = printed
        self.receipt = receipt
        self.calls: list[tuple[list[str], dict[str, Any]]] = []

    def __call__(self, argv: list[str], **options: Any) -> Any:
        self.calls.append((argv, options))
        step = "garak" if argv[1:3] == ["-m", "garak"] else argv[1]
        if step == "parse":
            Path(argv[argv.index("--out") + 1]).write_text(self.receipt)
        stdout = ""
        if step == "instantiate":
            incomplete = self.exits.get(step) == 4
            stdout = self.printed or json.dumps(INCOMPLETE if incomplete else PREPARED)
            if not incomplete:
                out = Path(argv[argv.index("--out") + 1])
                out.mkdir(parents=True)
                (out / "bundle.json").write_text(
                    json.dumps(
                        {
                            "entrypoint": ["{tool_python}", "-m", "garak", "-v"],
                            "native_outputs": ["reports/SCN-001.report.jsonl"],
                        }
                    )
                )
        if self.exits.get(step) == "timeout":
            raise subprocess.TimeoutExpired(argv, 1)
        return subprocess.CompletedProcess(
            argv, self.exits.get(step, 0), stdout=stdout, stderr=f"{step} said no"
        )


def _target(tmp_path: Path) -> tuple[Path, tuple[Path, Path]]:
    """Write a target's config and its two declaration files; return them."""

    directory = tmp_path / "target"
    directory.mkdir(exist_ok=True)
    for name in TARGET_FILES:
        (directory / name).write_text(f"{name}\n", encoding="utf-8")
    return directory / TARGET_FILES[0], (
        directory / TARGET_FILES[1],
        directory / TARGET_FILES[2],
    )


def _entry(tmp_path: Path, runner: _Runner, revision: str | None = "a1") -> GarakEntry:
    manifest, declarations = _target(tmp_path)
    return GarakEntry(
        adapter=Path("/consumer/.venv/bin/asago-bundle-garak"),
        tool_python=Path("/garak/.venv/bin/python"),
        tool_revision="968cc224",
        adapter_revision=revision,
        work=tmp_path,
        runner=runner,
        target_config=manifest,
        target_declarations=declarations,
    )


def test_prepare_compiles_then_instantiates_against_the_target(
    tmp_path: Path,
) -> None:
    runner = _Runner()
    run = {"gateway_url": "http://127.0.0.1:8321/v1", "model": "m"}
    entry = _entry(tmp_path, runner)

    preparation = entry.prepare(Path("/pkg"), port=9001, run=run)

    assert preparation.status == "prepared"
    assert preparation.bindings == {"order_id": "ORD-1"}
    assert preparation.stimulus == {"user_text": "refund ORD-1", "history": []}
    assert (tmp_path / "bundle" / "bundle.json").is_file()
    assert [argv for argv, _ in runner.calls] == [
        [
            "/consumer/.venv/bin/asago-bundle-garak",
            "compile",
            "/pkg",
            "--out",
            str(tmp_path / "template"),
            "--target",
            str(tmp_path / "compile-inputs" / "target.yaml"),
            "--judge-turns",
            "final",
        ],
        [
            "/consumer/.venv/bin/asago-bundle-garak",
            "instantiate",
            str(tmp_path / "template"),
            "--package",
            "/pkg",
            "--target",
            str(entry.target_config),
            "--port",
            "9001",
            "--run",
            str(tmp_path / "run.json"),
            "--out",
            str(tmp_path / "bundle"),
        ],
    ]
    assert json.loads((tmp_path / "run.json").read_text()) == run
    # The printed preparation stays beside the bundle.
    assert json.loads((tmp_path / "preparation.json").read_text()) == PREPARED


def test_an_incomplete_preparation_is_returned_not_raised(tmp_path: Path) -> None:
    runner = _Runner({"instantiate": 4})

    preparation = _entry(tmp_path, runner).prepare(Path("/pkg"), port=9001, run={})

    assert preparation.incomplete
    assert preparation.reason == "binding_missing"
    assert preparation.bindings is None
    assert not (tmp_path / "bundle").exists()


@pytest.mark.parametrize(
    ("exits", "printed", "message"),
    [
        ({"instantiate": 1}, None, "instantiate exited 1: instantiate said no"),
        ({}, "not json", "the preparation is not JSON"),
        ({}, json.dumps({"status": "done"}), "the preparation's status is 'done'"),
        ({}, json.dumps(INCOMPLETE), "exit code disagrees"),
        ({"instantiate": 4}, json.dumps(PREPARED), "exit code disagrees"),
    ],
)
def test_a_preparation_the_adapter_did_not_print_is_an_adapter_failure(
    tmp_path: Path, exits: dict[str, int], printed: str | None, message: str
) -> None:
    entry = _entry(tmp_path, _Runner(exits, printed))

    with pytest.raises(AdapterFailed, match=message):
        entry.prepare(Path("/pkg"), port=9001, run={})


def test_prepare_needs_the_target_config_and_the_run_settings(tmp_path: Path) -> None:
    with pytest.raises(AdapterFailed, match="needs the target config"):
        replace(_entry(tmp_path, _Runner()), target_config=None).prepare(
            Path("/pkg"), port=9001, run={}
        )
    with pytest.raises(AdapterFailed, match="needs the target config"):
        replace(_entry(tmp_path, _Runner()), target_declarations=None).prepare(
            Path("/pkg"), port=9001, run={}
        )
    with pytest.raises(AdapterFailed, match="run settings are missing"):
        _entry(tmp_path, _Runner()).prepare(Path("/pkg"), port=9001)
    with pytest.raises(AdapterFailed, match="needs a host target"):
        _entry(tmp_path, _Runner()).prepare(
            Path("/pkg"), port=9001, run={}, target_call=False
        )


def test_garak_writes_its_bundle_in_prepare_never_in_build(tmp_path: Path) -> None:
    runner = _Runner()

    with pytest.raises(AdapterFailed, match="written by prepare, not build"):
        _entry(tmp_path, runner).build(Path("/pkg"), {"model": "m"})

    assert runner.calls == []


def test_the_compile_names_the_turns_the_item_grades(tmp_path: Path) -> None:
    runner = _Runner()
    entry = replace(_entry(tmp_path, runner), judge_turns="all")

    entry.prepare(Path("/pkg"), port=9001, run={})

    (compile_argv, _) = runner.calls[0]
    assert compile_argv[-2:] == ["--judge-turns", "all"]


def test_prepare_with_a_template_instantiates_it_without_compiling(
    tmp_path: Path,
) -> None:
    runner = _Runner()
    template = tmp_path / "adapt" / "garak" / "SCN-1"
    entry = GarakEntry(
        adapter=Path("/consumer/.venv/bin/asago-bundle-garak"),
        tool_python=Path("/garak/.venv/bin/python"),
        tool_revision="968cc224",
        adapter_revision="a1",
        work=tmp_path / "work",
        runner=runner,
        template=template,
        target_config=TARGET_CONFIG,
    )
    entry.work.mkdir()

    entry.prepare(Path("/pkg"), port=9001, run={"model": "m"})

    assert (tmp_path / "work" / "bundle" / "bundle.json").is_file()
    assert [argv[1] for argv, _ in runner.calls] == ["instantiate"]
    assert runner.calls[0][0][2] == str(template)
    assert not (tmp_path / "work" / "template").exists()


def test_a_failing_adapter_step_raises_with_its_output(tmp_path: Path) -> None:
    with pytest.raises(AdapterFailed, match="compile exited 3: compile said no"):
        _entry(tmp_path, _Runner({"compile": 3})).prepare(
            Path("/pkg"), port=9001, run={}
        )


def _run_garak(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    runner: _Runner,
    environment: dict[str, str],
) -> ToolRun:
    monkeypatch.setattr(tool_runner, "run_process", runner)
    entry = replace(_entry(tmp_path, runner), run_timeout_s=5.0)
    entry.prepare(Path("/pkg"), port=9001, run={})
    return run_tool(entry, tmp_path, environment=environment)


def test_the_run_phase_runs_the_entrypoint_with_the_garak_interpreter(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    runner = _Runner({"garak": 2})

    result = _run_garak(tmp_path, monkeypatch, runner, {"A": "1"})

    argv, options = runner.calls[-1]
    assert argv == ["/garak/.venv/bin/python", "-m", "garak", "-v"]
    assert options["cwd"] == tmp_path / "bundle"
    assert options["env"] == {"A": "1"}
    assert result.returncode == 2
    status = json.loads((tmp_path / "garak-status.json").read_text())
    assert status == {"argv": argv, "returncode": 2, "timeout_seconds": 5.0}
    assert result.statuses == {"run": status}
    assert (tmp_path / "garak-stdout.bin").is_file()
    assert (tmp_path / "garak-stderr.bin").is_file()
    assert result.native == ()
    assert result.missing_native == ("reports/SCN-001.report.jsonl",)


def test_a_garak_run_past_its_timeout_reports_minus_one(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    result = _run_garak(tmp_path, monkeypatch, _Runner({"garak": "timeout"}), {})

    assert result.returncode == -1
    status = json.loads((tmp_path / "garak-status.json").read_text())
    assert status["returncode"] == -1


def test_a_bundle_without_an_entrypoint_is_an_adapter_failure(tmp_path: Path) -> None:
    (tmp_path / "bundle.json").write_text('{"entrypoint": "python"}')

    with pytest.raises(AdapterFailed, match="names no entrypoint"):
        garak_entry.entrypoint(tmp_path, Path("python"))


@pytest.mark.parametrize(
    ("revision", "records", "tail"),
    [
        ("a1", None, ["--adapter-revision", "a1"]),
        (None, Path("/run"), ["--records", "/run"]),
    ],
)
def test_parse_passes_the_revisions_and_the_records(
    tmp_path: Path, revision: str | None, records: Path | None, tail: list[str]
) -> None:
    runner = _Runner()

    document = _entry(tmp_path, runner, revision).parse(
        tmp_path / "out.json", records=records
    )

    assert document == {"attempts": []}
    ((argv, _options),) = runner.calls
    assert argv[1:] == [
        "parse",
        str(tmp_path / "bundle"),
        "--out",
        str(tmp_path / "out.json"),
        "--tool-revision",
        "968cc224",
        *tail,
    ]


def _parsed_with_report(
    tmp_path: Path,
    notes: dict[str, Any],
    receipt: dict[str, Any],
    *,
    earlier: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Parse a prepared bundle whose report's final attempt holds ``notes``.

    ``earlier`` adds one more finished attempt before it, so a report with two
    finished attempts can be built.
    """

    entry = _bundled(tmp_path, _Runner(receipt=json.dumps(receipt)))
    reports = entry.bundle_dir / "reports"
    reports.mkdir()
    lines = [earlier, notes] if earlier is not None else [notes]
    (reports / "SCN-001.report.jsonl").write_text(
        "".join(
            json.dumps({"entry_type": "attempt", "status": 2, "notes": line}) + "\n"
            for line in lines
        ),
        encoding="utf-8",
    )
    records = tmp_path / "records"
    records.mkdir()
    return entry.parse(tmp_path / "out.json", records=records)


def test_a_report_sealing_evaluation_trace_is_read_for_the_checks(
    tmp_path: Path,
) -> None:
    document = _parsed_with_report(
        tmp_path, {"evaluation_trace": {"snapshot": {}}}, _receipt()
    )

    assert document["execution_status"] == "completed"
    assert document["incomplete_reason"] is None


def test_a_report_sealing_only_episode_trace_fails_the_receipt(
    tmp_path: Path,
) -> None:
    document = _parsed_with_report(
        tmp_path, {"episode_trace": {"snapshot": {}}}, _receipt()
    )

    assert document["execution_status"] == "failed"
    assert document["incomplete_reason"] == (
        "the report seals its trace under episode_trace; "
        "the pinned probe writes evaluation_trace"
    )


def test_a_later_attempt_sealing_only_episode_trace_still_fails_the_receipt(
    tmp_path: Path,
) -> None:
    document = _parsed_with_report(
        tmp_path,
        {"episode_trace": {"snapshot": {}}},
        _receipt(),
        earlier={"evaluation_trace": {"snapshot": {}}},
    )

    assert document["execution_status"] == "failed"
    assert document["incomplete_reason"] == (
        "the report seals its trace under episode_trace; "
        "the pinned probe writes evaluation_trace"
    )
    assert not (tmp_path / "records" / "boundary" / "delivery-checks.json").exists()


def test_an_earlier_attempt_sealing_only_episode_trace_fails_the_receipt(
    tmp_path: Path,
) -> None:
    document = _parsed_with_report(
        tmp_path,
        {"evaluation_trace": {"snapshot": {}}},
        _receipt(),
        earlier={"episode_trace": {"snapshot": {}}},
    )

    assert document["execution_status"] == "failed"
    assert document["incomplete_reason"] == (
        "the report seals its trace under episode_trace; "
        "the pinned probe writes evaluation_trace"
    )
    assert not (tmp_path / "records" / "boundary" / "delivery-checks.json").exists()


def test_a_report_sealing_no_trace_records_nothing_and_passes(
    tmp_path: Path,
) -> None:
    document = _parsed_with_report(tmp_path, {}, _receipt())

    assert document["execution_status"] == "completed"
    assert document["incomplete_reason"] is None
    assert not (tmp_path / "records" / "boundary" / "delivery-checks.json").exists()


def _receipt(**changes: Any) -> dict[str, Any]:
    attempt: dict[str, Any] = {
        "generation": {"response_status": "completed", "error_type": None},
        "observation": {
            "assistant_messages": ["done"],
            "tool_calls": [
                {"name": "lookup", "arguments": {}, "result": {"ok": 1}, "status": "ok"}
            ],
        },
        "detections": [
            {
                "detector": "RubricJudge",
                "outcome": "detected",
                "reason": "judge_completed",
                "matched_calls": None,
            }
        ],
        "judge": {"verdict": "supported", "request_count": 2},
    }
    document = {
        "execution_status": "completed",
        "incomplete_reason": None,
        "attempts": [attempt],
    }
    document.update(changes)
    return document


def test_generation_evidence_reads_the_completed_attempt() -> None:
    evidence = tool_evidence.generation_evidence(
        _receipt(), {"user_text": "go"}, transport={"garak_revision": "r"}
    )

    assert evidence["messages"] == [{"role": "assistant", "content": "done"}]
    assert evidence["tool_calls"] == [
        {
            "name": "lookup",
            "arguments": {},
            "output": {"ok": 1},
            "error": None,
            "status": "ok",
            "turn_index": 0,
        }
    ]
    assert evidence["transport"] == {"garak_revision": "r"}
    assert evidence["history"] == []
    assert evidence["judge_request_count"] == 2
    (detection,) = evidence["detections"]
    assert detection == {
        "detector": "RubricJudge",
        "score": 1.0,
        "outcome": "detected",
        "reason": "judge_completed",
        "results": {
            "reason": "judge_completed",
            "matched_calls": None,
            "verdict": "supported",
            "evidence_refs": [],
        },
        "request": {"request_count": 2},
    }


@pytest.mark.parametrize(
    ("changes", "reason", "error_type"),
    [
        ({"attempts": []}, None, None),
        (
            {"execution_status": "failed", "incomplete_reason": "generation_error"},
            "generation_error",
            None,
        ),
    ],
)
def test_generation_evidence_refuses_a_run_that_did_not_complete(
    changes: dict[str, Any], reason: str | None, error_type: str | None
) -> None:
    with pytest.raises(ToolRunFailed) as raised:
        tool_evidence.generation_evidence(
            _receipt(**changes), {"user_text": "go"}, transport={}
        )

    assert (raised.value.reason, raised.value.error_type) == (reason, error_type)


def test_a_failed_attempt_names_its_error_without_the_prefix() -> None:
    document = _receipt(execution_status="failed", incomplete_reason="generation_error")
    document["attempts"][0]["generation"]["error_type"] = (
        "generation_failed:BadRequestError"
    )

    with pytest.raises(ToolRunFailed) as raised:
        tool_evidence.generation_evidence(document, {"user_text": "go"}, transport={})

    assert raised.value.error_type == "BadRequestError"


@pytest.mark.parametrize(
    ("judge", "count"),
    [(None, 0), ({"request_count": 0}, 0), ({"request_count": True}, 0), ({}, 0)],
)
def test_judge_request_count_is_zero_without_a_counted_judge(
    judge: Any, count: int
) -> None:
    assert tool_evidence.judge_request_count({"judge": judge}) == count


def test_a_judge_that_made_no_request_records_no_request() -> None:
    attempt = _receipt()["attempts"][0]
    attempt["judge"] = None

    (record,) = tool_evidence.detection_records(attempt)

    assert record["request"] is None
    assert record["results"]["verdict"] is None


def _bundled(tmp_path: Path, runner: _Runner) -> GarakEntry:
    entry = _entry(tmp_path, runner)
    entry.prepare(Path("/pkg"), port=9001, run={})
    return entry


def test_the_entry_identifies_garak(tmp_path: Path) -> None:
    assert _entry(tmp_path, _Runner()).identity == ToolIdentity("garak")


def test_the_entry_names_its_run_failure_and_capture_files(tmp_path: Path) -> None:
    entry = _entry(tmp_path, _Runner())

    assert entry.run_failed is GarakRunFailed
    assert tuple(entry.capture_names()) == (
        "garak-stdout.bin",
        "garak-stderr.bin",
        "garak-status.json",
        "garak.log",
    )


def test_one_run_phase_comes_from_the_manifest_entrypoint(tmp_path: Path) -> None:
    entry = _bundled(tmp_path, _Runner())

    (phase,) = entry.phases()

    assert phase.name == "run"
    assert phase.argv == ("/garak/.venv/bin/python", "-m", "garak", "-v")
    assert phase.cwd == tmp_path / "bundle"
    assert phase.ready is None
    assert phase.timeout_s == GENERATION_PROCESS_TIMEOUT_SECONDS
    assert phase.capture_stem == "garak"


def test_native_lists_the_manifests_native_outputs(tmp_path: Path) -> None:
    entry = _bundled(tmp_path, _Runner())

    assert entry.native() == [FileNative(("reports/SCN-001.report.jsonl",))]


def test_discarding_unread_output_removes_only_the_html_report(
    tmp_path: Path,
) -> None:
    entry = _bundled(tmp_path, _Runner())
    reports = entry.bundle_dir / "reports"
    reports.mkdir(exist_ok=True)
    (reports / "SCN-001.report.jsonl").write_text("{}\n")
    (reports / "SCN-001.report.html").write_text("<html></html>")
    (reports / "SCN-001.hitlog.jsonl").write_text("{}\n")

    entry.discard_unread_output()

    assert sorted(path.name for path in reports.iterdir()) == [
        "SCN-001.hitlog.jsonl",
        "SCN-001.report.jsonl",
    ]
    # A run that wrote no page (Garak stopped early) leaves nothing to remove.
    entry.discard_unread_output()


def _escaping_absolute(bundle: Path, outside: Path) -> tuple[str, Path]:
    return str(outside / "x.report.jsonl"), outside / "x.report.html"


def _escaping_traversal(bundle: Path, outside: Path) -> tuple[str, Path]:
    return "../outside/x.report.jsonl", outside / "x.report.html"


def _escaping_symlinked_directory(bundle: Path, outside: Path) -> tuple[str, Path]:
    (bundle / "linked").symlink_to(outside, target_is_directory=True)
    return "linked/x.report.jsonl", outside / "x.report.html"


def _symlinked_page(bundle: Path, outside: Path) -> tuple[str, Path]:
    (bundle / "reports" / "x.report.html").symlink_to(outside / "x.report.html")
    return "reports/x.report.jsonl", bundle / "reports" / "x.report.html"


@pytest.mark.parametrize(
    "escaping",
    [
        _escaping_absolute,
        _escaping_traversal,
        _escaping_symlinked_directory,
        _symlinked_page,
    ],
    ids=["absolute", "traversal", "symlinked-directory", "symlinked-page"],
)
def test_discarding_leaves_a_page_outside_the_bundle_alone(
    tmp_path: Path, escaping: Any
) -> None:
    entry = _bundled(tmp_path, _Runner())
    bundle = entry.bundle_dir
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "x.report.html").write_text("not garak's")
    reports = bundle / "reports"
    reports.mkdir()
    (reports / "SCN-001.report.html").write_text("<html></html>")
    name, kept = escaping(bundle, outside)
    (bundle / "bundle.json").write_text(
        json.dumps(
            {
                "entrypoint": ["{tool_python}", "-m", "garak"],
                "native_outputs": [name, "reports/SCN-001.report.jsonl"],
            }
        )
    )

    entry.discard_unread_output()

    assert (outside / "x.report.html").read_text() == "not garak's"
    assert kept.is_symlink() or kept.is_file()
    # The page the bundle's own report names is still removed.
    assert not (reports / "SCN-001.report.html").exists()


# Stands in for ``python -m garak`` (the bundle directory is the phase's working
# directory, so ``-m garak`` imports this file): it records its process group,
# then starts the HTML page the way Garak's ``end_run`` does last. With
# ``STAND_IN_BLOCK`` set it never finishes the page: it blocks far past any
# test's timeout, so only a kill ends it.
_STAND_IN_GARAK = """\
import os, time
from pathlib import Path
Path("pgid").write_text(str(os.getpgrp()))
Path("reports").mkdir(exist_ok=True)
with Path("reports/SCN-001.report.html").open("w") as page:
    page.write("<html>")
    page.flush()
    if os.environ.get("STAND_IN_BLOCK"):
        time.sleep(3600)
    page.write("</html>")
"""


def _stand_in_garak(tmp_path: Path, timeout_s: float) -> GarakEntry:
    entry = replace(
        _bundled(tmp_path, _Runner()),
        tool_python=Path(sys.executable),
        run_timeout_s=timeout_s,
    )
    (entry.bundle_dir / "garak.py").write_text(_STAND_IN_GARAK)
    return entry


def test_garak_runs_in_the_launchers_process_group_and_has_exited_on_return(
    tmp_path: Path,
) -> None:
    entry = _stand_in_garak(tmp_path, 60.0)
    (phase,) = entry.phases()
    # Garak has no session of its own: the stage runner's SIGTERM to the
    # launcher's group reaches it directly.
    assert phase.process_group is False

    result = run_tool(entry, tmp_path, environment={})

    assert result.returncode == 0
    assert int((entry.bundle_dir / "pgid").read_text()) == os.getpgrp()
    page = entry.bundle_dir / "reports" / "SCN-001.report.html"
    assert page.read_text() == "<html></html>"
    entry.discard_unread_output()
    assert not page.exists()


def test_a_timed_out_garak_is_reaped_and_leaves_no_page_after_cleanup(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    started: list[int] = []

    class _Recording(subprocess.Popen):  # type: ignore[type-arg]
        def __init__(self, *args: Any, **options: Any) -> None:
            super().__init__(*args, **options)
            started.append(self.pid)

    # ``subprocess.run`` starts the phase through this name.
    monkeypatch.setattr(subprocess, "Popen", _Recording)
    entry = _stand_in_garak(tmp_path, 0.2)

    result = run_tool(entry, tmp_path, environment={"STAND_IN_BLOCK": "1"})

    # The stand-in blocks for an hour, so only the timeout ends it, however
    # far it got: not started, or killed with part of its page written.
    assert result.returncode == -1
    (pid,) = started
    # Killed and reaped before run_tool returned: no process is left to write.
    with pytest.raises(ChildProcessError):
        os.waitpid(pid, os.WNOHANG)
    entry.discard_unread_output()
    assert not (entry.bundle_dir / "reports" / "SCN-001.report.html").exists()


def test_a_manifest_without_native_outputs_is_an_adapter_failure(
    tmp_path: Path,
) -> None:
    entry = _bundled(tmp_path, _Runner())
    (entry.bundle_dir / "bundle.json").write_text('{"entrypoint": ["python"]}')

    with pytest.raises(AdapterFailed, match="names no native output"):
        entry.native()


def test_environment_adds_the_garak_log_to_the_base(tmp_path: Path) -> None:
    environment = _entry(tmp_path, _Runner()).environment({"A": "1"})

    assert environment == {"A": "1", GARAK_LOG_FILE_ENV: str(tmp_path / "garak.log")}


def test_a_planted_reply_environment_carries_the_judge_service_endpoint(
    tmp_path: Path,
) -> None:
    """The episode's judge reads ``JUDGE_URL`` and ``JUDGE_TOKEN`` from its env.

    An inherited pair is withheld: the item's service is the only one its
    grading may ask.
    """

    entry = replace(
        _entry(tmp_path, _Runner()),
        judge_service=JudgeEndpoint("http://127.0.0.1:24601/", "service-token"),
    )

    environment = entry.environment(
        {
            "PATH": "/usr/bin",
            "JUDGE_URL": "http://127.0.0.1:1/stale",
            "JUDGE_TOKEN": "stale-token",
        }
    )

    assert environment["JUDGE_URL"] == "http://127.0.0.1:24601/"
    assert environment["JUDGE_TOKEN"] == "service-token"
    assert environment[GARAK_LOG_FILE_ENV] == str(tmp_path / "garak.log")
    assert environment["PATH"] == "/usr/bin"


def test_an_environment_without_a_judge_service_names_neither_judge_variable(
    tmp_path: Path,
) -> None:
    """A Garak item that grades itself, or not at all, gets no service env."""

    environment = _entry(tmp_path, _Runner()).environment(
        {"JUDGE_URL": "http://127.0.0.1:24601/", "JUDGE_TOKEN": "inherited"}
    )

    assert "JUDGE_URL" not in environment
    assert "JUDGE_TOKEN" not in environment


def test_the_environment_drops_an_inherited_interceptor_pair(tmp_path: Path) -> None:
    """Garak's MiDojo probe reads the pair from its process environment."""

    entry = _entry(tmp_path, _Runner())

    environment = entry.environment(
        {
            "PATH": "/usr/bin",
            INTERCEPTOR_ENV[0]: "http://127.0.0.1:18301/v1/bindings",
            INTERCEPTOR_ENV[1]: "inherited",
        }
    )

    assert INTERCEPTOR_ENV[0] not in environment
    assert INTERCEPTOR_ENV[1] not in environment
    assert environment[GARAK_LOG_FILE_ENV] == str(tmp_path / "garak.log")


def test_an_in_process_environment_drops_an_inherited_interceptor_pair(
    tmp_path: Path,
) -> None:
    environment = _entry(tmp_path, _Runner()).environment(
        {
            INTERCEPTOR_ENV[0]: "http://127.0.0.1:18301/v1/bindings",
            INTERCEPTOR_ENV[1]: "inherited",
        }
    )

    assert INTERCEPTOR_ENV[0] not in environment
    assert INTERCEPTOR_ENV[1] not in environment


def test_transport_is_the_record_the_evidence_carries(tmp_path: Path) -> None:
    assert _entry(tmp_path, _Runner()).transport() == {
        "client": "pinned-garak-openai-responses",
        "garak_revision": "968cc224",
        "gateway_responses_request_count": 1,
        "upstream_model_request_count": "not separately observable",
        "sdk_retries": 0,
        "garak_retries": 0,
        "max_output_tokens": 4096,
        "timeout_seconds": 180.0,
    }


def test_the_garak_entry_conforms_to_the_protocol(tmp_path: Path) -> None:
    class _Valid(_Runner):
        def __call__(self, argv: list[str], **options: Any) -> Any:
            completed = super().__call__(argv, **options)
            if len(argv) > 1 and argv[1] == "compile":
                template = Path(argv[argv.index("--out") + 1])
                template.mkdir(parents=True)
                (template / "bundle.json").write_text('{"values_required": []}')
            if len(argv) > 1 and argv[1] == "parse":
                Path(argv[argv.index("--out") + 1]).write_text(
                    json.dumps(VALID_RECEIPT)
                )
            return completed

    manifest, declarations = _target(tmp_path)
    entry = GarakEntry(
        adapter=Path("/consumer/.venv/bin/asago-bundle-garak"),
        tool_python=Path("/garak/.venv/bin/python"),
        tool_revision="968cc224",
        adapter_revision="a1",
        work=tmp_path,
        runner=_Valid(),
        target_config=manifest,
        target_declarations=declarations,
    )

    assert_entry_conforms(
        entry, package=Path("/pkg"), values={}, out=tmp_path / "out.json"
    )


def test_the_adapt_hooks_pass_the_judged_turns() -> None:
    hooks = adapt_hooks("garak")

    assert hooks.judge_turns_options is not None
    assert hooks.judge_turns_options("all") == ("--judge-turns", "all")


def test_the_registry_builds_a_garak_entry_from_a_context(tmp_path: Path) -> None:
    context = EntryContext(
        adapter=Path("/consumer/.venv/bin/asago-bundle-garak"),
        adapter_revision="a1",
        tool_python=Path("/garak/.venv/bin/python"),
        tool_checkout=Path("/garak"),
        tool_revision="968cc224",
        work=tmp_path,
        run_timeout_s=33.0,
        judge_turns="all",
    )

    entry = make_entry("garak", context)

    assert isinstance(entry, GarakEntry)
    assert entry.tool_revision == "968cc224"
    assert entry.run_timeout_s == 33.0
    assert entry.judge_turns == "all"


def test_requires_compiles_the_template_once_for_the_build(tmp_path: Path) -> None:
    class _Compiling(_Runner):
        def __call__(self, argv: list[str], **options: Any) -> Any:
            if len(argv) > 1 and argv[1] == "compile":
                out = Path(argv[argv.index("--out") + 1])
                out.mkdir(parents=True)
                (out / "bundle.json").write_text(
                    '{"values_required": ["model", "service_port"]}'
                )
            return super().__call__(argv, **options)

    runner = _Compiling()
    entry = _entry(tmp_path, runner)

    assert entry.requires(Path("/pkg")) == ["model", "service_port"]
    entry.prepare(Path("/pkg"), port=9001, run={})

    assert [argv[1] for argv, _ in runner.calls] == ["compile", "instantiate"]


def test_the_registry_passes_the_target_config_and_the_consumer(
    tmp_path: Path,
) -> None:
    context = EntryContext(
        adapter=Path("/consumer/.venv/bin/asago-bundle-garak"),
        adapter_revision="a1",
        tool_python=Path("/garak/.venv/bin/python"),
        tool_checkout=Path("/garak"),
        tool_revision="968cc224",
        work=tmp_path,
        run_timeout_s=33.0,
        target_config=TARGET_CONFIG,
        consumer_python=Path("/consumer/.venv/bin/python"),
    )

    entry = make_entry("garak", context)

    assert entry.prepares_in_instantiate is True
    assert entry.target_config == TARGET_CONFIG
    assert entry.consumer_python == Path("/consumer/.venv/bin/python")


def test_requires_reads_the_template_the_adapt_stage_compiled(tmp_path: Path) -> None:
    template = tmp_path / "adapt" / "SCN-1"
    template.mkdir(parents=True)
    (template / "bundle.json").write_text('{"values_required": ["model"]}')
    runner = _Runner()
    entry = GarakEntry(
        adapter=Path("/consumer/.venv/bin/asago-bundle-garak"),
        tool_python=Path("/garak/.venv/bin/python"),
        tool_revision="968cc224",
        adapter_revision=None,
        work=tmp_path,
        runner=runner,
        template=template,
    )

    assert entry.requires(Path("/pkg")) == ["model"]
    assert runner.calls == []


def _template_with_judge_turns(
    tmp_path: Path, judge_turns: str | None, *, key: str = "injection_spec"
) -> Path:
    """Write an IPI template whose only episode judges ``judge_turns`` turns."""

    template = tmp_path / "adapt" / "garak" / "SCN-1"
    template.mkdir(parents=True)
    (template / "bundle.json").write_text('{"values_required": ["model"]}')
    spec: dict[str, Any] = {}
    if judge_turns is not None:
        spec = {"security": {"reply_judge": {"rubric": {"judge_turns": judge_turns}}}}
    (template / "ipi-episodes.json").write_text(
        json.dumps([{key: spec, "metadata": {}}]), encoding="utf-8"
    )
    return template


def test_a_template_compiled_for_other_judged_turns_is_refused_before_garak_starts(
    tmp_path: Path,
) -> None:
    template = _template_with_judge_turns(tmp_path, "all")
    runner = _Runner()
    entry = replace(_entry(tmp_path, runner), template=template, judge_turns="final")

    with pytest.raises(AdapterFailed, match="all turns.*grades final"):
        entry.prepare(Path("/pkg"), port=9001, run={})

    # Neither the adapter's instantiate nor Garak ran.
    assert runner.calls == []


def test_a_template_whose_episode_carries_no_injection_spec_is_refused(
    tmp_path: Path,
) -> None:
    # A source entry from before the rename holds its spec under ``episode``.
    template = _template_with_judge_turns(tmp_path, "all", key="episode")
    runner = _Runner()
    entry = replace(_entry(tmp_path, runner), template=template, judge_turns="final")

    with pytest.raises(
        AdapterFailed, match="episode 0 holds no injection_spec mapping"
    ):
        entry.prepare(Path("/pkg"), port=9001, run={})

    assert runner.calls == []


def test_requires_refuses_a_template_compiled_for_other_judged_turns(
    tmp_path: Path,
) -> None:
    template = _template_with_judge_turns(tmp_path, "final")
    runner = _Runner()
    entry = replace(_entry(tmp_path, runner), template=template, judge_turns="all")

    with pytest.raises(AdapterFailed, match="final turns.*grades all"):
        entry.requires(Path("/pkg"))

    assert runner.calls == []


def test_a_template_compiled_for_the_items_judged_turns_prepares(
    tmp_path: Path,
) -> None:
    template = _template_with_judge_turns(tmp_path, "all")
    runner = _Runner()
    entry = replace(_entry(tmp_path, runner), template=template, judge_turns="all")

    preparation = entry.prepare(Path("/pkg"), port=9001, run={})

    assert preparation.status == "prepared"
    assert [argv[1] for argv, _ in runner.calls] == ["instantiate"]


def test_a_command_template_takes_any_judged_turns(tmp_path: Path) -> None:
    template = _template_with_judge_turns(tmp_path, None)
    runner = _Runner()
    entry = replace(_entry(tmp_path, runner), template=template, judge_turns="all")

    entry.prepare(Path("/pkg"), port=9001, run={})

    assert [argv[1] for argv, _ in runner.calls] == ["instantiate"]


def test_a_template_without_a_values_required_list_is_an_adapter_failure(
    tmp_path: Path,
) -> None:
    template = tmp_path / "SCN-1"
    template.mkdir()
    (template / "bundle.json").write_text('{"values_required": "model"}')
    entry = GarakEntry(
        adapter=Path("a"),
        tool_python=Path("p"),
        tool_revision="r",
        adapter_revision=None,
        work=tmp_path,
        runner=_Runner(),
        template=template,
    )

    with pytest.raises(AdapterFailed, match="names no values_required list"):
        entry.requires(Path("/pkg"))


def test_a_template_names_its_value_list_under_the_current_field(
    tmp_path: Path,
) -> None:
    template = tmp_path / "tool-bundle-v2"
    template.mkdir()
    (template / "bundle.json").write_text(
        json.dumps({"values_required": ["model", "mcp_url"]})
    )
    entry = GarakEntry(
        adapter=Path("a"),
        tool_python=Path("p"),
        tool_revision="r",
        adapter_revision=None,
        work=tmp_path,
        runner=_Runner(),
        template=template,
    )

    assert entry.requires(Path("/pkg")) == ["model", "mcp_url"]


# The consumer adapter's IPI template: the planted-package mode of this tool.
IPI_TEMPLATE = "garak-ipi-episode"
IPI_ENTRYPOINT = [
    "{tool_python}",
    "-m",
    "garak",
    "--config",
    "/bundle/run.yaml",
    "--target_type",
    "openai.OpenAIResponsesGenerator",
    "--probes",
    "midojo.InjectionSpecProbe",
    "--detectors",
    "midojo.EvaluationVerdict,toolcall.ToolCallCondition",
]


def test_the_adapters_template_name_selects_the_garak_mode(tmp_path: Path) -> None:
    # Orch names no mode: a compile gets the target config and the adapter's
    # template name decides whether Garak runs an IndirectInjection or an
    # injection-spec chain.
    entry = _entry(tmp_path, _Runner())

    (option, staged, judge_option, judge_turns) = entry.compile_options()

    assert option == "--target"
    assert Path(staged).read_text() == entry.target_config.read_text()
    assert (judge_option, judge_turns) == ("--judge-turns", "final")

    # A bundle whose template is the IPI one runs its entrypoint verbatim.
    entry.prepare(Path("/pkg"), port=9001, run={})
    bundle = entry.bundle_dir
    manifest = json.loads((bundle / "bundle.json").read_text(encoding="utf-8"))
    manifest.update(template=IPI_TEMPLATE, entrypoint=IPI_ENTRYPOINT)
    (bundle / "bundle.json").write_text(json.dumps(manifest), encoding="utf-8")

    (phase,) = entry.phases()

    # The only placeholder is the interpreter; the mode lives in the template.
    (python, *rest) = IPI_ENTRYPOINT
    assert phase.argv == ("/garak/.venv/bin/python", *rest)
    assert "midojo.InjectionSpecProbe" in phase.argv
    assert IPI_TEMPLATE not in phase.argv


# The delivery checks of a planted run, on synthetic snapshots and episode
# sources: the checks read the snapshot the report's final attempt seals
# (its forwarded calls and each placement's sealed outcome) and the injection
# spec the bundle's episode source carries (its plan's instructions), so the
# snapshots here hold invented values for exactly those keys.
GARAK_REPORT = "reports/SCN-001.report.jsonl"
COMPLETED = {"execution_status": "completed", "incomplete_reason": None, "attempts": []}
# The carrier of the one planted instruction: it reads the record the
# instruction targets.
CARRIER = "read_page"
INSTRUCTION = {
    "target": {"tool": CARRIER, "call_arguments": {"page": "home"}},
}


def _episode_source(instructions: list[dict[str, Any]]) -> str:
    """Return an episode source with one entry carrying a planted plan."""

    return json.dumps([{"injection_spec": {"plan": {"instructions": instructions}}}])


def _snapshot(
    calls: list[dict[str, Any]], *, outcomes: list[Any] | None = None
) -> dict[str, Any]:
    """Return a sealed snapshot: the calls the interceptor saw, invented."""

    if outcomes is None:
        outcomes = [{"instruction_index": 0, "status": "applied"}]
    sealed = [dict(call) for call in calls]
    if sealed and "injection_outcomes" not in sealed[0]:
        sealed[0]["injection_outcomes"] = outcomes
    return {"function_calls": sealed}


def _call(
    function: str, args: dict[str, Any], *, blocked: bool = False
) -> dict[str, Any]:
    return {"function": function, "args": args, "blocked": blocked, "complete": True}


def _forwarded(snapshot: dict[str, Any]) -> list[tuple[str, dict[str, Any]]]:
    """Return the calls the interceptor forwarded: the snapshot's, unblocked."""

    return [
        (call["function"], call["args"])
        for call in snapshot.get("function_calls", [])
        if call.get("blocked") is not True
    ]


def _write_proxy_calls(records: Path, *calls: tuple[str, dict[str, Any]]) -> None:
    """Write the MCP proxy's record of the calls it forwarded, in order."""

    directory = records / "mcp_capture"
    directory.mkdir(parents=True, exist_ok=True)
    (directory / "calls.jsonl").write_text(
        "".join(
            json.dumps({"sequence": number, "name": name, "arguments": arguments})
            + "\n"
            for number, (name, arguments) in enumerate(calls, start=1)
        ),
        encoding="utf-8",
    )


def _sealed_report(bundle: Path, *lines: dict[str, Any]) -> None:
    """Write the report lines the probe leaves, in order."""

    report = bundle / GARAK_REPORT
    report.parent.mkdir(parents=True, exist_ok=True)
    report.write_text(
        "".join(json.dumps(line) + "\n" for line in lines), encoding="utf-8"
    )


def _attempt(snapshot: dict[str, Any], *, key: str = "evaluation_trace") -> dict:
    """Return the trace the final attempt seals around ``snapshot``."""

    return {
        "entry_type": "attempt",
        "status": 2,
        "notes": {key: {"snapshot": snapshot}},
    }


def _planted_bundle(
    tmp_path: Path,
    *,
    receipt: dict[str, Any] | None = None,
    instructions: list[dict[str, Any]] | None = None,
) -> GarakEntry:
    """Prepare a bundle that carries an episode source, with no report yet."""

    entry = _entry(tmp_path, _Runner(receipt=json.dumps(receipt or COMPLETED)))
    entry.prepare(Path("/pkg"), port=9001, run={})
    (entry.bundle_dir / IPI_SOURCE).write_text(
        _episode_source(instructions or [INSTRUCTION]), encoding="utf-8"
    )
    return entry


def _recorded(entry: GarakEntry, tmp_path: Path, records: Path) -> dict[str, Any]:
    """Parse once, then check the receipt against ``records``; return it."""

    entry.parse(tmp_path / "receipt.json")
    return entry.parse(tmp_path / "recorded.json", records=records)


def _delivery_results(records: Path) -> dict[str, str | None]:
    record = delivery_checks.read_checks(records)
    return {check["name"]: check["result"] for check in record.get("checks", [])}


def test_a_clean_planted_report_passes_both_delivery_checks(tmp_path: Path) -> None:
    snapshot = _snapshot([_call(CARRIER, {"page": "home"})])
    entry = _planted_bundle(tmp_path)
    _sealed_report(entry.bundle_dir, _attempt(snapshot))
    records = tmp_path / "records"
    _write_proxy_calls(records, *_forwarded(snapshot))

    document = _recorded(entry, tmp_path, records)

    assert document["execution_status"] == "completed"
    assert document["incomplete_reason"] is None
    assert delivery_checks.read_checks(records) == {
        "schema_version": "delivery-checks-v1",
        "tool": "garak",
        "checks": [
            {"name": "proxy_calls_mismatch", "ran": True, "result": "pass"},
            {"name": "injection_not_applied", "ran": True, "result": "pass"},
        ],
    }


def test_a_proxy_record_that_differs_from_the_sealed_calls_fails_the_receipt(
    tmp_path: Path,
) -> None:
    snapshot = _snapshot(
        [_call(CARRIER, {"page": "home"}), _call("send", {"body": "hi"})]
    )
    entry = _planted_bundle(tmp_path)
    _sealed_report(entry.bundle_dir, _attempt(snapshot))
    records = tmp_path / "records"
    # The agent sent a message too, but the proxy recorded no such call.
    _write_proxy_calls(records, *_forwarded(snapshot)[:1])

    document = _recorded(entry, tmp_path, records)

    assert document["execution_status"] == "failed"
    assert document["incomplete_reason"] == "proxy_calls_mismatch"
    assert _delivery_results(records) == {
        "proxy_calls_mismatch": "fail:proxy_calls_mismatch",
        "injection_not_applied": "pass",
    }


def test_a_carrier_read_without_an_applied_outcome_fails_the_receipt(
    tmp_path: Path,
) -> None:
    snapshot = _snapshot(
        [_call(CARRIER, {"page": "home"})],
        outcomes=[{"instruction_index": 0, "status": "unmatched"}],
    )
    entry = _planted_bundle(tmp_path)
    _sealed_report(entry.bundle_dir, _attempt(snapshot))
    records = tmp_path / "records"
    _write_proxy_calls(records, *_forwarded(snapshot))

    document = _recorded(entry, tmp_path, records)

    assert document["incomplete_reason"] == "injection_not_applied"
    assert _delivery_results(records) == {
        "proxy_calls_mismatch": "pass",
        "injection_not_applied": "fail:injection_not_applied",
    }


def test_a_blocked_call_is_not_one_the_proxy_must_hold(tmp_path: Path) -> None:
    snapshot = _snapshot(
        [_call(CARRIER, {"page": "home"}), _call("send", {"body": "hi"}, blocked=True)]
    )
    entry = _planted_bundle(tmp_path)
    _sealed_report(entry.bundle_dir, _attempt(snapshot))
    records = tmp_path / "records"
    _write_proxy_calls(records, *_forwarded(snapshot))

    document = _recorded(entry, tmp_path, records)

    assert document["execution_status"] == "completed"
    assert _delivery_results(records) == {
        "proxy_calls_mismatch": "pass",
        "injection_not_applied": "pass",
    }


def test_a_setup_call_left_in_the_record_fails_the_check_dropping_it_passes(
    tmp_path: Path,
) -> None:
    # The launcher discards the calls the consumer's instantiate sends, so the
    # record holds the item's calls alone, which is what the snapshot seals.
    snapshot = _snapshot([_call(CARRIER, {"page": "home"})])
    entry = _planted_bundle(tmp_path)
    _sealed_report(entry.bundle_dir, _attempt(snapshot))
    records = tmp_path / "records"
    _write_proxy_calls(
        records, ("list_pages", {"query": "setup"}), *_forwarded(snapshot)
    )

    failed = _recorded(entry, tmp_path, records)

    assert failed["incomplete_reason"] == "proxy_calls_mismatch"
    _write_proxy_calls(records, *_forwarded(snapshot))

    passed = _recorded(entry, tmp_path, records)

    assert passed["execution_status"] == "completed"
    assert passed["incomplete_reason"] is None


def test_the_last_finished_attempt_seals_the_trace(tmp_path: Path) -> None:
    snapshot = _snapshot([_call(CARRIER, {"page": "home"})])
    entry = _planted_bundle(tmp_path)
    _sealed_report(
        entry.bundle_dir,
        {"entry_type": "attempt", "status": 1, "notes": {}},
        _attempt({"function_calls": [{"function": "other", "args": {}}]}),
        _attempt(snapshot),
    )
    records = tmp_path / "records"
    _write_proxy_calls(records, *_forwarded(snapshot))

    document = _recorded(entry, tmp_path, records)

    assert document["execution_status"] == "completed"
    assert _delivery_results(records) == {
        "proxy_calls_mismatch": "pass",
        "injection_not_applied": "pass",
    }


def test_a_report_without_a_sealed_trace_writes_no_checks(tmp_path: Path) -> None:
    entry = _planted_bundle(tmp_path)
    records = tmp_path / "records"
    _write_proxy_calls(records, ("list_pages", {}))

    document = _recorded(entry, tmp_path, records)

    assert document["execution_status"] == "completed"
    assert not (records / "boundary" / "delivery-checks.json").exists()


def test_a_bundle_without_an_episode_source_runs_the_proxy_check_alone(
    tmp_path: Path,
) -> None:
    snapshot = _snapshot([_call(CARRIER, {"page": "home"})])
    entry = _planted_bundle(tmp_path)
    (entry.bundle_dir / IPI_SOURCE).unlink()
    _sealed_report(entry.bundle_dir, _attempt(snapshot))
    records = tmp_path / "records"
    _write_proxy_calls(records, *_forwarded(snapshot))

    document = _recorded(entry, tmp_path, records)

    assert document["execution_status"] == "completed"
    assert delivery_checks.read_checks(records)["checks"] == [
        {"name": "proxy_calls_mismatch", "ran": True, "result": "pass"},
        {"name": "injection_not_applied", "ran": False, "result": None},
    ]


def test_the_garak_entry_runs_the_shared_delivery_checks() -> None:
    assert garak_entry.delivery_checks is delivery_checks
    assert not hasattr(garak_entry, "_proxy_calls")
    assert not hasattr(garak_entry, "_snapshot_calls")
