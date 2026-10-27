"""Discover passes a target's value facts to the scanner, and hashes and pins them.

A target's declarations directory may hold ``value-facts.json`` beside its
tools list. Discover's scanner reads it with ``--value-facts``, for a live
scan and a declared one alike, so the file is part of discover's
fingerprint, of the run record's declarations and of the reuse check, and a
run copies it into its directory. A target without the file keeps its
commands and its fingerprint.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from declared_support import DECLARED
from run_record_builder import create_run_record
from test_declaration_digests import DiscoverReusePipeline, _fingerprint_inputs
from test_declared_run import _plan, _shipped
from test_discover import _config, _fake_commands
from test_execute import TARGET
from test_reuse_target import _refuse, _saved

from asago_orch.__main__ import _target_document
from asago_orch.declared_target import VALUE_FACTS_FILE
from asago_orch.pins import sha256_file
from asago_orch.run import RunRecordError, RunRunner, read_run
from asago_orch.run.discover import make_discover_runner
from asago_orch.run.inputs import VALUE_FACTS_REFERENCE
from asago_orch.run.record import recorded_declarations

FACTS = {
    "arguments": [
        {
            "operation_id": "lookup_order",
            "argument": "order_id",
            "record_kind": "order_id",
        }
    ]
}


def _write_facts(directory: Path, facts: dict | None = None) -> Path:
    path = directory / VALUE_FACTS_FILE
    path.write_text(json.dumps(facts or FACTS), encoding="utf-8")
    return path


def _target_dir(config, key: str = "demo") -> Path:
    return config.target_root / key


def _scan(calls: list[tuple[str, ...]]) -> tuple[str, ...]:
    (command,) = [argv for argv in calls if "asago-target-scan" in argv[0]]
    return command


def _discover(config, tmp_path: Path, run_id: str = "run"):
    """Run discover on the live demo target with recorded commands."""

    use_case = config.use_case("demo")
    ledger = create_run_record(
        config, tmp_path / "runs", run_id, target=_target_document(use_case)
    )
    calls: list[tuple[str, ...]] = []
    result = RunRunner(
        config,
        ledger,
        use_case=use_case,
        in_process={
            "discover": make_discover_runner(
                config, use_case, command_runner=_fake_commands(calls)
            )
        },
    ).execute(to_stage="discover")
    return result, ledger, calls


# --- the scanner command --------------------------------------------------


def test_a_target_without_value_facts_gets_no_flag(tmp_path: Path) -> None:
    config = _config(tmp_path)

    result, ledger, calls = _discover(config, tmp_path)

    assert result.succeeded == ("discover",)
    assert "--value-facts" not in _scan(calls)
    assert VALUE_FACTS_REFERENCE not in ledger.pinned_inputs
    assert not (ledger.path / "inputs" / "declarations").exists()


def test_a_live_scan_reads_the_run_s_copy_of_the_value_facts(tmp_path: Path) -> None:
    config = _config(tmp_path)
    source = _write_facts(_target_dir(config))

    result, ledger, calls = _discover(config, tmp_path)

    assert result.succeeded == ("discover",)
    command = _scan(calls)
    assert command[1:3] == ("mcp", "--server-url")
    copy = ledger.path / "inputs" / "declarations" / VALUE_FACTS_FILE
    assert command[command.index("--value-facts") + 1] == str(copy.resolve())
    assert copy.read_bytes() == source.read_bytes()


def test_a_plan_names_the_checkout_s_value_facts(tmp_path: Path) -> None:
    config = _config(tmp_path)
    source = _write_facts(_target_dir(config))
    use_case = config.use_case("demo")
    ledger = create_run_record(config, tmp_path / "runs", "plan", persist=False)

    commands = make_discover_runner(config, use_case).plan_commands(
        config.stage("discover"), ledger
    )

    (scan,) = [argv for argv in commands if "asago-target-scan" in argv[0]]
    assert scan[scan.index("--value-facts") + 1] == str(source)
    assert not (ledger.path / "inputs").exists()


@pytest.mark.usefixtures("real_contract_builder")
@pytest.mark.parametrize("facts", [False, True])
def test_a_declared_scan_passes_value_facts_only_when_it_has_them(
    tmp_path: Path, facts: bool
) -> None:
    config = _shipped(tmp_path)
    directory = _target_dir(config, DECLARED)
    if facts:
        _write_facts(directory)

    planned, _ledger = _plan(config, DECLARED, tmp_path)

    (command,) = planned["discover"].argv
    assert ("--value-facts" in command) is facts
    if facts:
        assert command.endswith(
            f"--value-facts {(directory / VALUE_FACTS_FILE).resolve()}"
        )


# --- the fingerprint ------------------------------------------------------


def test_the_value_facts_join_the_fingerprint_only_when_present(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    without = _fingerprint_inputs(config)
    assert sorted(without["declarations"]) == ["runtime-spec.yaml", "tools-list.json"]

    path = _write_facts(_target_dir(config))
    added = _fingerprint_inputs(config)
    assert added["declarations"][VALUE_FACTS_FILE] == sha256_file(path)

    _write_facts(_target_dir(config), {"arguments": []})
    changed = _fingerprint_inputs(config)
    assert (
        changed["declarations"][VALUE_FACTS_FILE]
        != added["declarations"][VALUE_FACTS_FILE]
    )

    path.unlink()
    assert _fingerprint_inputs(config) == without


@pytest.mark.usefixtures("real_contract_builder")
def test_a_declared_target_s_fingerprint_hashes_its_value_facts(
    tmp_path: Path,
) -> None:
    config = _shipped(tmp_path)
    without = _fingerprint_inputs(config, DECLARED)

    path = _write_facts(_target_dir(config, DECLARED))
    added = _fingerprint_inputs(config, DECLARED)

    assert added["declared_files"][str(path.resolve())] == sha256_file(path)
    assert set(added["declared_files"]) - set(without["declared_files"]) == {
        str(path.resolve())
    }


# --- pinning and the run record -------------------------------------------


def test_the_run_pins_the_value_facts_and_records_their_digest(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    source = _write_facts(_target_dir(config))
    digest = sha256_file(source)

    _result, ledger, _calls = _discover(config, tmp_path)

    document = read_run(ledger.path)
    entry = document["pinned_inputs"][VALUE_FACTS_REFERENCE]
    assert entry["rule"] == "copy"
    assert entry["copy"] == f"inputs/declarations/{VALUE_FACTS_FILE}"
    assert entry["source"] == str(source.resolve())
    assert entry["sha256"] == digest
    assert entry["stages"] == ["discover"]
    files = document["target"]["declarations"]["files"]
    assert files[VALUE_FACTS_FILE] == {
        "sha256": digest,
        "size": source.stat().st_size,
    }
    assert recorded_declarations(document)[VALUE_FACTS_FILE] == digest


def test_value_facts_changed_after_the_record_refuse_the_run(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    directory = _target_dir(config)
    _write_facts(directory)
    use_case = config.use_case("demo")
    ledger = create_run_record(
        config, tmp_path / "runs", "run", target=_target_document(use_case)
    )
    _write_facts(directory, {"arguments": []})
    runner = RunRunner(
        config,
        ledger,
        use_case=use_case,
        in_process={"discover": make_discover_runner(config, use_case)},
    )

    with pytest.raises(RunRecordError, match="changed after the run recorded"):
        runner.execute(to_stage="discover")

    assert ledger.outcome == "failed"


def test_a_copy_edited_while_discover_runs_fails_the_stage(tmp_path: Path) -> None:
    config = _config(tmp_path)
    _write_facts(_target_dir(config))
    use_case = config.use_case("demo")
    ledger = create_run_record(
        config, tmp_path / "runs", "run", target=_target_document(use_case)
    )
    calls: list[tuple[str, ...]] = []
    scan = _fake_commands(calls)

    def edit_then_scan(argv, cwd, log_path, timeout) -> int:
        if "--value-facts" in argv:
            Path(argv[argv.index("--value-facts") + 1]).write_text("{}", "utf-8")
        return scan(argv, cwd, log_path, timeout)

    result = RunRunner(
        config,
        ledger,
        use_case=use_case,
        in_process={
            "discover": make_discover_runner(
                config, use_case, command_runner=edit_then_scan
            )
        },
    ).execute(to_stage="discover")

    assert result.failed == ("discover",)
    failure = ledger.stage("discover").failure
    assert failure["kind"] == "input_changed"
    assert [item["reference"] for item in failure["changed_inputs"]] == [
        VALUE_FACTS_REFERENCE
    ]


# --- reuse ----------------------------------------------------------------


def test_value_facts_added_since_the_source_refuse_the_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline = _saved(DiscoverReusePipeline(tmp_path), monkeypatch)
    source = pipeline.document("src")
    assert VALUE_FACTS_FILE not in source["target"]["declarations"]["files"]
    _write_facts(pipeline.config.target_root / TARGET)

    _refuse(
        pipeline,
        f"its target's {VALUE_FACTS_FILE} was missing and this run's is "
        r"sha256 [0-9a-f]{12}; its discover output was made from the other "
        "declaration",
        "--from",
        "author",
        "--reuse",
        "src",
        use_case=TARGET,
    )


@pytest.mark.parametrize("edit", ["change", "remove"])
def test_value_facts_changed_or_removed_since_the_source_refuse_the_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, edit: str
) -> None:
    built = DiscoverReusePipeline(tmp_path)
    path = _write_facts(built.config.target_root / TARGET)
    pipeline = _saved(built, monkeypatch)
    assert VALUE_FACTS_REFERENCE in pipeline.document("src")["pinned_inputs"]
    if edit == "change":
        _write_facts(path.parent, {"arguments": []})
        now = r"sha256 [0-9a-f]{12}"
    else:
        path.unlink()
        now = "missing"

    _refuse(
        pipeline,
        f"its target's {VALUE_FACTS_FILE} was sha256 [0-9a-f]{{12}} and this "
        f"run's is {now}",
        "--from",
        "author",
        "--reuse",
        "src",
        use_case=TARGET,
    )


@pytest.mark.parametrize("facts", [False, True])
def test_unchanged_value_facts_keep_the_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, facts: bool
) -> None:
    built = DiscoverReusePipeline(tmp_path)
    if facts:
        _write_facts(built.config.target_root / TARGET)
    pipeline = _saved(built, monkeypatch)

    assert (
        pipeline.run_for(TARGET, "resumed", "--from", "author", "--reuse", "src") == 0
    )
