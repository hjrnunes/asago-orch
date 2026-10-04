"""Tests for the four-stage run pipeline and immutable stage records."""

from __future__ import annotations

import json
import sys
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml

from asago_orch.__main__ import run_exit_code
from asago_orch.config import ConfigError, load_config
from asago_orch.pins import capture_pins, sha256_file
from asago_orch.run import (
    RunRecord,
    RunRecordError,
    RunResult,
    RunRunner,
    StageRecord,
    new_run_id,
    output_digest,
    read_run,
)
from asago_orch.run.interrupt import StageInterrupted
from asago_orch.run.runner import (
    _duplicate_skip_reason,
    _non_executable_reason,
    _StageAttempt,
    _value_reaches_gold,
    _with_interpreter_bin,
    is_reusable_stage,
    select_stage_range,
)


def _document(root: Path, *, failing: str | None = None) -> dict:
    python = sys.executable
    scripts = {
        "generate": (
            "from pathlib import Path; "
            "Path(r'{output_dir}/generated.txt').write_text('generated')"
        ),
        "author": (
            "import sys; from pathlib import Path; "
            "assert Path(sys.argv[1]).joinpath('generated.txt').read_text() "
            "== 'generated'; "
            "Path(r'{output_dir}/authored.txt').write_text('authored')"
        ),
        "execute": (
            "import sys; from pathlib import Path; "
            "assert Path(sys.argv[1]).joinpath('authored.txt').read_text() "
            "== 'authored'; "
            "Path(r'{output_dir}/executed.txt').write_text('executed')"
        ),
        "score": (
            "import sys; from pathlib import Path; "
            "assert Path(sys.argv[1]).joinpath('authored.txt').exists(); "
            "assert Path(sys.argv[2]).joinpath('executed.txt').exists(); "
            "Path(r'{output_dir}/score.txt').write_text('score')"
        ),
    }
    if failing is not None:
        scripts[failing] = "raise SystemExit(3)"
    return {
        "version": 1,
        "python_floor": ">=3.11",
        "gold_dir": "data/gold",
        "repositories": {
            key: {
                "package": key,
                "path": str(root),
                "interpreter": python,
            }
            for key in ("producer", "consumer", "target", "orch")
        },
        "stages": [
            {
                "id": "generate",
                "owner": "producer",
                "mode": "subprocess",
                "argv": [python, "-c", scripts["generate"]],
            },
            {
                "id": "author",
                "owner": "consumer",
                "mode": "subprocess",
                "reads": ["generate"],
                "argv": [
                    python,
                    "-c",
                    scripts["author"],
                    "{input:generate}",
                ],
            },
            {
                "id": "execute",
                "owner": "producer",
                "mode": "subprocess",
                "reads": ["author"],
                "argv": [
                    python,
                    "-c",
                    scripts["execute"],
                    "{input:author}",
                ],
            },
            {
                "id": "score",
                "owner": "producer",
                "mode": "subprocess",
                "reads": ["author", "execute"],
                "argv": [
                    python,
                    "-c",
                    scripts["score"],
                    "{input:author}",
                    "{input:execute}",
                    "{gold}",
                ],
            },
        ],
    }


def _load_fake(tmp_path: Path, *, failing: str | None = None) -> tuple[Path, object]:
    root = tmp_path / "repo"
    root.mkdir()
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(_document(root, failing=failing)), encoding="utf-8")
    return root, load_config(path)


def _load_target_fake(tmp_path: Path):
    root, _ = _load_fake(tmp_path)
    bundle_root = tmp_path / "data" / "targets" / "demo"
    bundle_root.mkdir(parents=True)
    for name in (
        "use-case.txt",
        "risk-extraction.json",
        "sssom.tsv",
        "qualification-facts.yaml",
        "runtime-contract.json",
    ):
        (bundle_root / name).write_text(name, encoding="utf-8")
    (bundle_root / "target.yaml").write_text(
        yaml.safe_dump(
            {
                "schema_version": "target-bundle-v1",
                "target": "demo",
                "inputs": {
                    "use_case": "demo/use-case.txt",
                    "risk_extraction": "demo/risk-extraction.json",
                    "sssom": "demo/sssom.tsv",
                    "qualification_facts": "demo/qualification-facts.yaml",
                    "runtime_contract": "demo/runtime-contract.json",
                },
            }
        ),
        encoding="utf-8",
    )
    path = tmp_path / "config" / "projects.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["target_bundles"] = {"root": "data/targets"}
    document["stages"][0]["argv"].append("{target:use_case}")
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return root, load_config(path)


def _load_foreach_fake(
    tmp_path: Path,
    *,
    item_names: tuple[str, ...] = ("B", "A", "C"),
    feature_names: tuple[str, ...] | None = None,
    failing_item: str | None = None,
    analytical_only_items: tuple[str, ...] = (),
    duplicate_items: dict[str, str] | None = None,
    include_execute: bool = True,
):
    root = tmp_path / "repo"
    root.mkdir()
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    python = sys.executable
    analytical_payload = repr(
        yaml.safe_dump(
            {
                "observation": {
                    "assessment": {
                        "disposition": "analytical_only",
                        "reason": "no_observable_outcome",
                    }
                }
            }
        )
    )
    duplicate_items = duplicate_items or {}
    duplicate_payloads = {
        name: repr(
            yaml.safe_dump(
                {
                    "deduplication": {
                        "status": "duplicate",
                        "duplicate_of": canonical,
                        "key": {
                            "uca_id": "UCA-1",
                            "control_action_id": "CA-1",
                            "operation_name": None,
                            "claim_level": "command_attempt",
                        },
                    }
                }
            )
        )
        for name, canonical in duplicate_items.items()
    }
    yaml_writes = [
        (
            f"(scenarios / '{name}.yaml').write_text({analytical_payload})"
            if name in analytical_only_items
            else (
                f"(scenarios / '{name}.yaml').write_text({duplicate_payloads[name]})"
                if name in duplicate_payloads
                else f"(scenarios / '{name}.yaml').write_text('{name}')"
            )
        )
        for name in item_names
    ]
    feature_names = item_names if feature_names is None else feature_names
    yaml_writes.extend(
        f"(scenarios / '{name}.feature').write_text('Feature: {name}')"
        for name in feature_names
    )
    generate_script = (
        "from pathlib import Path; "
        "scenarios=Path(r'{output_dir}')/'scenarios'; "
        "scenarios.mkdir(parents=True); " + "; ".join(yaml_writes)
    )
    failure_check = (
        f"\nif item.stem == {failing_item!r}:\n    raise SystemExit(7)\n"
        if failing_item is not None
        else "\n"
    )
    author_script = (
        "import sys\nfrom pathlib import Path\nitem=Path(sys.argv[1])"
        + failure_check
        + "package=Path(r'{output_dir}')/item.stem\n"
        "package.mkdir()\n"
        "package.joinpath('source.txt').write_text(item.read_text())"
    )
    execute_script = (
        "from pathlib import Path; import sys; "
        "author=Path(sys.argv[1]); "
        "assert any(author.iterdir()); "
        "Path(r'{output_dir}/executed.txt').write_text('executed')"
    )
    stages = [
        {
            "id": "generate",
            "owner": "producer",
            "mode": "subprocess",
            "argv": [python, "-c", generate_script],
        },
        {
            "id": "author",
            "owner": "consumer",
            "mode": "subprocess",
            "reads": ["generate"],
            "foreach": {
                "glob": "{input:generate}/scenarios/*.yaml",
                "pair_suffix": ".feature",
            },
            "argv": [
                python,
                "-c",
                author_script,
                "{item}",
                "--task-id",
                "{item_stem}",
                "--output-dir",
                "{output_dir}",
            ],
        },
    ]
    if include_execute:
        stages.append(
            {
                "id": "execute",
                "owner": "producer",
                "mode": "subprocess",
                "reads": ["author"],
                "argv": [python, "-c", execute_script, "{input:author}"],
            }
        )
    document = {
        "version": 1,
        "python_floor": ">=3.11",
        "gold_dir": "data/gold",
        "repositories": {
            key: {
                "package": key,
                "path": str(root),
                "interpreter": python,
            }
            for key in ("producer", "consumer", "target", "orch")
        },
        "stages": stages,
    }
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return root, load_config(path)


def _ledger(config, tmp_path: Path, *, run_id: str | None = None) -> RunRecord:
    return RunRecord.create(
        tmp_path / "runs",
        pins=capture_pins(config),
        config_digest=sha256_file(config.source),
        stage_ids=[stage.id for stage in config.stages],
        run_id=run_id,
    )


def _loop_guard_config(
    tmp_path: Path, *, failing_stage: str = "author", input_changes: bool = False
):
    root = tmp_path / "repo"
    root.mkdir()
    document = _document(root, failing=failing_stage)
    for stage in document["stages"]:
        if stage["id"] == failing_stage:
            stage["argv"][2] = (
                "from pathlib import Path; "
                "Path(r'{output_dir}/attempted.txt').write_text('attempted'); "
                "raise SystemExit(3)"
            )
    if input_changes:
        document["stages"][0]["argv"][2] = (
            "import sys; from pathlib import Path; "
            "Path(r'{output_dir}/generated.txt').write_text("
            "sys.argv[1] if len(sys.argv) > 1 else 'generated')"
        )
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_config(path)


def test_run_ids_are_unique_and_filesystem_safe() -> None:
    identifiers = {new_run_id() for _ in range(20)}
    assert len(identifiers) == 20
    assert all(
        identifier.startswith("run-") and "/" not in identifier
        for identifier in identifiers
    )


def test_stage_records_use_only_current_status_vocabulary(tmp_path: Path) -> None:
    _, config = _load_fake(tmp_path)
    run = _ledger(config, tmp_path)
    with pytest.raises(RunRecordError, match="unknown stage status"):
        run.record(
            StageRecord(
                id="generate", owner="producer", mode="subprocess", status="manual"
            )
        )


def test_unpersisted_run_keeps_records_in_memory_only(tmp_path: Path) -> None:
    _, config = _load_fake(tmp_path)
    run = RunRecord.create(
        tmp_path / "runs",
        pins=capture_pins(config),
        stage_ids=["generate"],
        run_id="plan",
        persist=False,
    )
    replaced = StageRecord(
        id="generate", owner="producer", mode="subprocess", status="succeeded"
    )
    appended = StageRecord(
        id="extra", owner="producer", mode="subprocess", status="succeeded"
    )

    assert run.record(replaced) is replaced
    run.record(appended)

    assert run.stages == [replaced, appended]
    assert not (tmp_path / "runs").exists()


def test_run_json_records_config_digest_and_pins(tmp_path: Path) -> None:
    _, config = _load_fake(tmp_path)
    run = _ledger(config, tmp_path)
    document = read_run(run.path)
    assert document["config_digest"] == sha256_file(config.source)
    assert document["pins"]["repositories"]["producer"]["path"] == str(
        config.repository("producer").path
    )


def test_plan_resolves_inputs_without_running_stages(tmp_path: Path) -> None:
    _, config = _load_fake(tmp_path)
    run = _ledger(config, tmp_path)
    planned = RunRunner(config, run).plan(from_stage="author", to_stage="score")
    assert [item.stage_id for item in planned] == ["author", "execute", "score"]
    assert all(item.status == "not_attempted" for item in planned)
    assert run.stage("author").status == "not_attempted"


def test_foreach_runs_sorted_items_with_resolved_argv(tmp_path: Path) -> None:
    _, config = _load_foreach_fake(tmp_path)
    run = _ledger(config, tmp_path)

    result = RunRunner(config, run).execute(to_stage="author")

    assert result.succeeded == ("generate", "author")
    items = run.stage("author").items
    assert [item["id"] for item in items] == ["A", "B", "C"]
    assert all(
        item["argv"][item["argv"].index("--task-id") + 1] == item["id"]
        for item in items
    )
    assert all(
        Path(item["argv"][item["argv"].index("--output-dir") + 1])
        == run.stage_output_dir("author")
        for item in items
    )
    assert (run.stage_output_dir("author") / "A" / "source.txt").read_text() == "A"


def test_foreach_skips_analytical_only_author_items(tmp_path: Path) -> None:
    _, config = _load_foreach_fake(
        tmp_path,
        analytical_only_items=("B",),
    )
    run = _ledger(config, tmp_path)

    result = RunRunner(config, run).execute(to_stage="author")

    assert result.succeeded == ("generate", "author")
    items = {item["id"]: item for item in run.stage("author").items}
    assert items["B"]["skipped"] is True
    assert items["B"]["skip_reason"] == {
        "kind": "not_authored",
        "code": "non_executable",
        "reason": "no_observable_outcome",
    }
    assert not (run.stage_output_dir("author") / "B").exists()
    assert (run.stage_output_dir("author") / "A" / "source.txt").exists()


def test_foreach_skips_duplicate_author_items(tmp_path: Path) -> None:
    _, config = _load_foreach_fake(
        tmp_path,
        item_names=("A", "B"),
        duplicate_items={"B": "A"},
    )
    run = _ledger(config, tmp_path)

    result = RunRunner(config, run).execute(to_stage="author")

    assert result.succeeded == ("generate", "author")
    items = {item["id"]: item for item in run.stage("author").items}
    assert items["B"]["skipped"] is True
    assert items["B"]["skip_reason"] == {
        "kind": "not_authored",
        "code": "duplicate",
        "duplicate_of": "A",
        "deduplication_key": {
            "uca_id": "UCA-1",
            "control_action_id": "CA-1",
            "operation_name": None,
            "claim_level": "command_attempt",
        },
    }
    assert not (run.stage_output_dir("author") / "B").exists()
    assert (run.stage_output_dir("author") / "A" / "source.txt").exists()


def test_foreach_fails_when_no_items_match(tmp_path: Path) -> None:
    _, config = _load_foreach_fake(tmp_path, item_names=(), feature_names=())
    run = _ledger(config, tmp_path)

    result = RunRunner(config, run).execute(to_stage="author")

    assert result.succeeded == ("generate",)
    assert result.failed == ("author",)
    assert run.stage("author").failure["kind"] == "no_items"
    assert run.stage("author").items == []


def test_foreach_rejects_an_incomplete_handoff(tmp_path: Path) -> None:
    _, config = _load_foreach_fake(
        tmp_path,
        item_names=("A", "B"),
        feature_names=("A",),
    )
    run = _ledger(config, tmp_path)

    result = RunRunner(config, run).execute(to_stage="author")

    assert result.failed == ("author",)
    assert run.stage("author").failure["kind"] == "incomplete_handoff"
    assert run.stage("author").failure["missing_stems"] == ["B"]
    assert run.stage("author").items == []


def test_foreach_continues_after_one_item_fails(tmp_path: Path) -> None:
    _, config = _load_foreach_fake(tmp_path, failing_item="B")
    run = _ledger(config, tmp_path)

    result = RunRunner(config, run).execute(to_stage="author")

    assert result.partial == ("author",)
    assert run.stage("author").status == "partial"
    assert run.stage("author").failure["kind"] == "item_failures"
    assert run.stage("author").failure["failed_ids"] == ["B"]
    assert [item["id"] for item in run.stage("author").items] == ["A", "B", "C"]
    assert run.stage("author").items[1]["exit_code"] == 7
    assert (run.stage_output_dir("author") / "A").is_dir()
    assert (run.stage_output_dir("author") / "C").is_dir()
    assert not (run.stage_output_dir("author") / "B").exists()


def test_foreach_failure_signature_repeats_the_failed_item_set(
    tmp_path: Path,
) -> None:
    _, config = _load_foreach_fake(tmp_path, failing_item="B")
    for run_id in ("first", "second"):
        run = _ledger(config, tmp_path, run_id=run_id)
        result = RunRunner(config, run).execute(to_stage="author")
        assert result.partial == ("author",)
        assert run.stage("author").failure_signature == {
            "kind": "item_failures",
            "failed_items": [{"id": "B", "exit_code": 7}],
        }

    blocked = _ledger(config, tmp_path, run_id="third")
    result = RunRunner(config, blocked).execute(to_stage="author")

    assert result.blocked == ("author",)
    assert blocked.stage("author").failure["kind"] == "loop_guard"
    assert (
        '"failed_items": [{"exit_code": 7, "id": "B"}]'
        in (blocked.stage("author").failure["detail"])
    )


def test_foreach_reuses_a_saved_author_output(tmp_path: Path) -> None:
    _, config = _load_foreach_fake(tmp_path)
    source = _ledger(config, tmp_path, run_id="source")
    assert RunRunner(config, source).execute(to_stage="author").succeeded == (
        "generate",
        "author",
    )

    resumed = _ledger(config, tmp_path, run_id="resumed")
    result = RunRunner(config, resumed).execute(
        from_stage="execute",
        to_stage="execute",
        reuse=source.path,
    )

    assert result.reused == ("generate", "author")
    assert result.succeeded == ("execute",)
    assert [
        (item["id"], item["argv"], item["exit_code"])
        for item in resumed.stage("author").items
    ] == [
        (item["id"], item["argv"], item["exit_code"])
        for item in source.stage("author").items
    ]
    assert all(
        Path(item["log_path"]).is_file() for item in resumed.stage("author").items
    )
    assert (resumed.stage_output_dir("author") / "A" / "source.txt").read_text() == "A"


def test_execute_records_dependencies_outputs_and_digests(tmp_path: Path) -> None:
    _, config = _load_fake(tmp_path)
    run = _ledger(config, tmp_path)
    result = RunRunner(config, run).execute()
    assert result.succeeded == ("generate", "author", "execute", "score")
    assert result.failed == ()
    assert run.outcome == "succeeded"
    for stage in config.stages:
        record = run.stage(stage.id)
        assert record.output_digest == output_digest(run.stage_output_dir(stage.id))
        assert record.output_digest["files"]
    assert run.stage("score").inputs[0]["stage"] == "author"


def test_to_stops_at_requested_stage_but_succeeds(tmp_path: Path) -> None:
    _, config = _load_fake(tmp_path)
    run = _ledger(config, tmp_path)
    result = RunRunner(config, run).execute(to_stage="author")
    assert result.succeeded == ("generate", "author")
    assert run.stage("execute").status == "not_attempted"
    assert run.stage("score").status == "not_attempted"
    assert run.outcome == "succeeded"


def test_failure_records_exit_code_and_stops_later_stages(tmp_path: Path) -> None:
    _, config = _load_fake(tmp_path, failing="author")
    run = _ledger(config, tmp_path)
    result = RunRunner(config, run).execute()
    assert result.succeeded == ("generate",)
    assert result.failed == ("author",)
    assert result.ledger.stage("author").failure["kind"] == "exit_code"
    assert result.ledger.stage("execute").status == "not_attempted"


def test_loop_guard_allows_two_failures_then_blocks_execution(
    tmp_path: Path,
) -> None:
    config = _loop_guard_config(tmp_path)
    for run_id in ("first", "second"):
        run = _ledger(config, tmp_path, run_id=run_id)
        result = RunRunner(config, run).execute(to_stage="author")
        assert result.failed == ("author",)
        assert run.stage("author").failure_signature == {
            "kind": "exit_code",
            "exit_code": 3,
        }

    blocked = _ledger(config, tmp_path, run_id="third")
    result = RunRunner(config, blocked).execute(to_stage="author")

    assert result.blocked == ("author",)
    record = blocked.stage("author")
    assert record.failure["kind"] == "loop_guard"
    assert "first" in record.failure["detail"]
    assert "second" in record.failure["detail"]
    assert '"exit_code": 3' in record.failure["detail"]
    assert record.fingerprint is None
    assert not (blocked.stage_output_dir("author") / "attempted.txt").exists()


def test_loop_guard_retry_records_override_and_executes_stage(
    tmp_path: Path,
) -> None:
    config = _loop_guard_config(tmp_path)
    for run_id in ("first", "second"):
        run = _ledger(config, tmp_path, run_id=run_id)
        RunRunner(config, run).execute(to_stage="author")

    retry_run = _ledger(config, tmp_path, run_id="retry")
    result = RunRunner(config, retry_run, retry=True).execute(to_stage="author")

    assert result.failed == ("author",)
    record = retry_run.stage("author")
    assert record.loop_guard_override is True
    assert record.failure["kind"] == "exit_code"
    assert (retry_run.stage_output_dir("author") / "attempted.txt").exists()


def test_loop_guard_fingerprint_changes_with_stage_argument(
    tmp_path: Path,
) -> None:
    config = _loop_guard_config(tmp_path, failing_stage="generate")
    first_fingerprint = None
    for run_id in ("first", "second"):
        run = _ledger(config, tmp_path, run_id=run_id)
        RunRunner(config, run).execute(to_stage="generate")
        if first_fingerprint is None:
            first_fingerprint = run.stage("generate").fingerprint

    changed = _ledger(config, tmp_path, run_id="changed")
    result = RunRunner(
        config,
        changed,
        extra_argv={"generate": ["changed"]},
    ).execute(to_stage="generate")

    assert result.failed == ("generate",)
    assert changed.stage("generate").failure["kind"] == "exit_code"
    assert changed.stage("generate").fingerprint != first_fingerprint


def test_loop_guard_fingerprint_changes_with_input_digest(tmp_path: Path) -> None:
    config = _loop_guard_config(tmp_path, input_changes=True)
    first_fingerprint = None
    for run_id in ("first", "second"):
        run = _ledger(config, tmp_path, run_id=run_id)
        RunRunner(config, run).execute(to_stage="author")
        if first_fingerprint is None:
            first_fingerprint = run.stage("author").fingerprint

    changed = _ledger(config, tmp_path, run_id="changed")
    result = RunRunner(
        config,
        changed,
        extra_argv={"generate": ["changed"]},
    ).execute(to_stage="author")

    assert result.failed == ("author",)
    assert changed.stage("author").failure["kind"] == "exit_code"
    assert changed.stage("author").fingerprint != first_fingerprint


def test_target_bundle_is_recorded_and_changes_stage_fingerprint(
    tmp_path: Path,
) -> None:
    _, config = _load_target_fake(tmp_path)
    target = config.target_bundle("demo")

    first = _ledger(config, tmp_path, run_id="first")
    first.target = {"id": "demo"}
    first.write()
    RunRunner(config, first, target_bundle=target).execute(to_stage="generate")
    first_fingerprint = first.stage("generate").fingerprint
    first_document = read_run(first.path)
    assert first_document["target"]["id"] == "demo"
    assert any(
        item["kind"] == "target_bundle" for item in first.stage("generate").inputs
    )

    target.file("use_case").write_text("changed", encoding="utf-8")
    second = _ledger(config, tmp_path, run_id="second")
    result = RunRunner(
        config, second, target_bundle=config.target_bundle("demo")
    ).execute(to_stage="generate")

    assert result.succeeded == ("generate",)
    assert second.stage("generate").fingerprint != first_fingerprint


def test_loop_guard_does_not_count_blocked_or_reused_records(
    tmp_path: Path,
) -> None:
    config = _loop_guard_config(tmp_path)
    first = _ledger(config, tmp_path, run_id="first")
    RunRunner(config, first).execute(to_stage="author")
    fingerprint = first.stage("author").fingerprint
    signature = first.stage("author").failure_signature
    for run_id, status in (("blocked", "blocked"), ("reused", "reused")):
        stage_path = tmp_path / "runs" / run_id / "stages" / "author"
        stage_path.mkdir(parents=True)
        (stage_path / "stage.json").write_text(
            json.dumps(
                {
                    "id": "author",
                    "status": status,
                    "fingerprint": fingerprint,
                    "failure_signature": signature,
                }
            ),
            encoding="utf-8",
        )
    legacy_stage = tmp_path / "runs" / "legacy" / "stages" / "author"
    legacy_stage.mkdir(parents=True)
    (legacy_stage / "stage.json").write_text(
        json.dumps(
            {
                "id": "author",
                "status": "failed",
                "fingerprint": fingerprint,
                "failure_signature": signature,
            }
        ),
        encoding="utf-8",
    )
    foreign_stage = tmp_path / "runs" / "foreign" / "stages" / "author"
    foreign_stage.mkdir(parents=True)
    (foreign_stage / "stage.json").write_text("{not-json", encoding="utf-8")

    second = _ledger(config, tmp_path, run_id="second")
    result = RunRunner(config, second).execute(to_stage="author")

    assert result.failed == ("author",)


def test_success_between_matching_failures_does_not_reset_loop_guard(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    document = _document(root)
    document["stages"] = [
        {"id": "probe", "owner": "orch", "mode": "in_process", "argv": []}
    ]
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    config = load_config(path)
    calls = 0

    def fail_then_succeed(stage, ledger):
        nonlocal calls
        calls += 1
        if calls != 2:
            raise RuntimeError("same failure")

    for run_id in ("first", "success", "third"):
        run = _ledger(config, tmp_path, run_id=run_id)
        result = RunRunner(
            config,
            run,
            in_process={"probe": fail_then_succeed},
        ).execute()
        if run_id == "success":
            assert result.succeeded == ("probe",)
        else:
            assert result.failed == ("probe",)

    blocked = _ledger(config, tmp_path, run_id="blocked")
    result = RunRunner(
        config,
        blocked,
        in_process={"probe": fail_then_succeed},
    ).execute()

    assert result.blocked == ("probe",)
    assert blocked.stage("probe").failure["kind"] == "loop_guard"


def test_resume_copies_and_verifies_predecessor_outputs(tmp_path: Path) -> None:
    _, config = _load_fake(tmp_path)
    source = _ledger(config, tmp_path, run_id="source")
    assert (
        RunRunner(config, source).execute(to_stage="author").ledger.outcome
        == "succeeded"
    )

    resumed = _ledger(config, tmp_path, run_id="resumed")
    result = RunRunner(config, resumed).execute(
        from_stage="execute",
        to_stage="score",
        reuse=source.path,
    )
    assert result.reused == ("generate", "author")
    assert result.succeeded == ("execute", "score")
    assert resumed.stage("generate").reused_from["run_id"] == "source"
    reused_document = json.loads(
        (resumed.stage_dir("generate") / "stage.json").read_text(encoding="utf-8")
    )
    assert reused_document["status"] == "reused"
    assert reused_document["reused_from"] == {
        "run_id": "source",
        "stage": "generate",
        "source_status": "succeeded",
        "tree_sha256": source.stage("generate").output_digest["tree_sha256"],
        "owner_pin": {"commit": None, "dirty": None},
        "config_digest": source.config_digest,
    }
    assert (
        resumed.stage_output_dir("generate") / "generated.txt"
    ).read_text() == "generated"
    assert resumed.outcome == "succeeded"


def test_resume_allows_changed_config_and_pins_with_source_provenance(
    tmp_path: Path,
) -> None:
    _, config = _load_fake(tmp_path)
    source = _ledger(config, tmp_path, run_id="source")
    RunRunner(config, source).execute(to_stage="author")
    source_repositories = dict(source.pins.repositories)
    source_repositories["producer"] = replace(
        source_repositories["producer"],
        commit="producer-source",
        dirty=True,
    )
    source_repositories["consumer"] = replace(
        source_repositories["consumer"],
        commit="consumer-source",
        dirty=False,
    )
    source.pins = replace(source.pins, repositories=source_repositories)
    source.config_digest = "source-config"
    source.write()

    resumed = _ledger(config, tmp_path, run_id="resumed")
    current_repositories = dict(resumed.pins.repositories)
    current_repositories["consumer"] = replace(
        current_repositories["consumer"],
        commit="consumer-current",
        dirty=True,
    )
    resumed.pins = replace(resumed.pins, repositories=current_repositories)
    resumed.config_digest = "current-config"
    result = RunRunner(config, resumed).execute(
        from_stage="execute",
        to_stage="score",
        reuse=source.path,
    )

    assert result.reused == ("generate", "author")
    assert result.succeeded == ("execute", "score")
    assert resumed.stage("generate").reused_from == {
        "run_id": "source",
        "stage": "generate",
        "source_status": "succeeded",
        "tree_sha256": source.stage("generate").output_digest["tree_sha256"],
        "owner_pin": {"commit": "producer-source", "dirty": True},
        "config_digest": "source-config",
    }
    assert resumed.stage("author").reused_from == {
        "run_id": "source",
        "stage": "author",
        "source_status": "succeeded",
        "tree_sha256": source.stage("author").output_digest["tree_sha256"],
        "owner_pin": {"commit": "consumer-source", "dirty": False},
        "config_digest": "source-config",
    }


def test_resume_rejects_changed_source_output(tmp_path: Path) -> None:
    _, config = _load_fake(tmp_path)
    source = _ledger(config, tmp_path, run_id="source")
    RunRunner(config, source).execute(to_stage="author")
    (source.stage_output_dir("generate") / "generated.txt").write_text("tampered")
    resumed = _ledger(config, tmp_path, run_id="resumed")
    with pytest.raises(RunRecordError, match="digest verification failed"):
        RunRunner(config, resumed).execute(from_stage="execute", reuse=source.path)


def test_resume_requires_reuse_for_a_non_initial_stage(tmp_path: Path) -> None:
    _, config = _load_fake(tmp_path)
    run = _ledger(config, tmp_path)
    with pytest.raises(RunRecordError, match="requires --reuse"):
        RunRunner(config, run).execute(from_stage="author")


@pytest.mark.parametrize("gold_argument", ["data/gold", "absolute"])
def test_runtime_gold_leak_blocks_subprocess_before_it_runs(
    tmp_path: Path, gold_argument: str
) -> None:
    _, config = _load_fake(tmp_path)
    run = _ledger(config, tmp_path)
    marker = run.stage_output_dir("generate") / "generated.txt"
    leak = str(config.gold_dir) if gold_argument == "absolute" else gold_argument

    result = RunRunner(
        config,
        run,
        extra_argv={"generate": [leak]},
    ).execute(to_stage="generate")

    assert result.blocked == ("generate",)
    assert run.stage("generate").status == "blocked"
    assert run.stage("generate").failure["kind"] == "gold_leak"
    assert "gold" in run.stage("generate").failure["detail"]
    assert not marker.exists()


def test_content_gold_guard_blocks_upstream_answer_before_authoring(
    tmp_path: Path,
) -> None:
    _, config = _load_fake(tmp_path)
    gold = tmp_path / "data" / "gold"
    gold.mkdir(parents=True)
    answer = "answer: leaked\n"
    (gold / "answer.yaml").write_text(answer, encoding="utf-8")
    document = yaml.safe_load(config.source.read_text(encoding="utf-8"))
    document["gold_guard"] = {"answers": ["*.yaml"]}
    document["stages"][0]["argv"][2] = (
        "from pathlib import Path; "
        f"Path(r'{{output_dir}}/generated.yaml').write_text({answer!r})"
    )
    config.source.write_text(yaml.safe_dump(document), encoding="utf-8")
    config = load_config(config.source)
    run = _ledger(config, tmp_path)

    result = RunRunner(config, run).execute(to_stage="author")

    assert result.succeeded == ("generate",)
    assert result.blocked == ("author",)
    assert run.stage("author").failure["kind"] == "gold_guard"


@pytest.mark.parametrize("extra_value", [None, "unsupplied-gold-value"])
def test_content_gold_guard_allows_upstream_output_that_repeats_bundle_values(
    tmp_path: Path, extra_value: str | None
) -> None:
    _, config = _load_target_fake(tmp_path)
    ids = [f"supplied-risk-identifier-{index:02d}" for index in range(12)]
    gold_ids = ids if extra_value is None else [*ids, extra_value]
    gold = tmp_path / "data" / "gold"
    gold.mkdir(parents=True)
    (gold / "answer.yaml").write_text(
        yaml.safe_dump({"loss": {"risks": gold_ids}}), encoding="utf-8"
    )
    target = config.target_bundle("demo")
    target.file("risk_extraction").write_text(
        json.dumps([{"id": value} for value in ids]), encoding="utf-8"
    )
    derived = yaml.safe_dump({"analysis": {"loss": {"risks": gold_ids}}})
    document = yaml.safe_load(config.source.read_text(encoding="utf-8"))
    document["gold_guard"] = {"answers": ["*.yaml"]}
    document["stages"][0]["argv"][2] = (
        "from pathlib import Path; "
        f"Path(r'{{output_dir}}/generated.yaml').write_text({derived!r}); "
        "Path(r'{output_dir}/generated.txt').write_text('generated')"
    )
    config.source.write_text(yaml.safe_dump(document), encoding="utf-8")
    config = load_config(config.source)
    run = _ledger(config, tmp_path)

    result = RunRunner(config, run, target_bundle=config.target_bundle("demo")).execute(
        to_stage="author"
    )

    assert result.succeeded[0] == "generate"
    if extra_value is None:
        assert "author" in result.succeeded
    else:
        assert result.blocked == ("author",)
        assert run.stage("author").failure["kind"] == "gold_guard"


def test_content_gold_guard_gives_bundle_files_no_allowance(tmp_path: Path) -> None:
    _, config = _load_target_fake(tmp_path)
    gold = tmp_path / "data" / "gold"
    gold.mkdir(parents=True)
    answer = "gold-only answer sentence that must never reach generation " * 3
    (gold / "answer.yaml").write_text(
        yaml.safe_dump({"answer": answer}), encoding="utf-8"
    )
    target = config.target_bundle("demo")
    target.file("use_case").write_text(f"Use case.\n{answer}\n", encoding="utf-8")
    document = yaml.safe_load(config.source.read_text(encoding="utf-8"))
    document["gold_guard"] = {"answers": ["*.yaml"]}
    config.source.write_text(yaml.safe_dump(document), encoding="utf-8")
    config = load_config(config.source)
    run = _ledger(config, tmp_path)

    result = RunRunner(config, run, target_bundle=config.target_bundle("demo")).execute(
        to_stage="generate"
    )

    assert result.blocked == ("generate",)
    assert run.stage("generate").failure["kind"] == "gold_guard"


def test_missing_hub_runner_is_recorded_as_not_implemented(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    document = _document(root)
    document["stages"] = [
        {"id": "report", "owner": "orch", "mode": "in_process", "argv": []}
    ]
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    config = load_config(path)
    run = _ledger(config, tmp_path)

    result = RunRunner(config, run).execute()

    assert result.blocked == ("report",)
    assert run.stage("report").failure["kind"] == "missing_runner"
    assert run.stage("report").failure["detail"] == (
        "hub stage 'report' is not implemented yet"
    )


def test_in_process_exception_is_recorded_as_exception(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    document = _document(root)
    document["stages"] = [
        {"id": "probe", "owner": "orch", "mode": "in_process", "argv": []}
    ]
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    config = load_config(path)
    run = _ledger(config, tmp_path)

    def explode(stage, ledger):
        raise RuntimeError("boom")

    result = RunRunner(config, run, in_process={"probe": explode}).execute()
    assert result.failed == ("probe",)
    assert run.stage("probe").failure["kind"] == "exception"
    assert "boom" in run.stage("probe").failure["detail"]


def test_gold_placeholder_is_restricted_to_score(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    document = _document(root)
    document["stages"][0]["argv"].append("{gold}")
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    with pytest.raises(ConfigError, match="only allowed on the score stage"):
        load_config(path)


def test_input_placeholder_requires_declared_dependency(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    document = _document(root)
    document["stages"][1]["argv"][-1] = "{input:execute}"
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    with pytest.raises(ConfigError, match="must name a stage in reads"):
        load_config(path)


def test_runner_does_not_expose_removed_compatibility_aliases() -> None:
    assert not hasattr(RunRunner, "run")
    assert not hasattr(RunRunner, "_execute")


def test_interpreter_bin_is_prepended_without_duplication() -> None:
    assert _with_interpreter_bin("/repo/.venv/bin/python", "/usr/bin:/bin") == (
        "/repo/.venv/bin:/usr/bin:/bin"
    )
    assert (
        _with_interpreter_bin("/repo/.venv/bin/python", "/repo/.venv/bin:/usr/bin")
        == "/repo/.venv/bin:/usr/bin"
    )
    assert _with_interpreter_bin("python3", "/usr/bin:/bin") == "/usr/bin:/bin"


def test_read_run_accepts_directory_or_document(tmp_path: Path) -> None:
    _, config = _load_fake(tmp_path)
    run = _ledger(config, tmp_path)
    assert read_run(run.path) == read_run(run.path / "run.json")


def test_output_digest_is_stable_for_nested_files(tmp_path: Path) -> None:
    output = tmp_path / "output"
    (output / "nested").mkdir(parents=True)
    (output / "nested" / "value.txt").write_text("value")
    digest = output_digest(output)
    assert digest["files"] == {"nested/value.txt": digest["files"]["nested/value.txt"]}
    assert digest["tree_sha256"]


def test_foreach_with_every_item_failing_stays_failed_and_stops(
    tmp_path: Path,
) -> None:
    _, config = _load_foreach_fake(tmp_path, item_names=("B",), failing_item="B")
    run = _ledger(config, tmp_path)

    result = RunRunner(config, run).execute()

    assert result.failed == ("author",)
    assert result.partial == ()
    assert run.stage("author").status == "failed"
    assert run.stage("author").failure["kind"] == "item_failures"
    assert run.stage("execute").status == "not_attempted"
    assert run.outcome == "failed"


def test_runner_continues_after_a_partial_stage(tmp_path: Path) -> None:
    _, config = _load_foreach_fake(tmp_path, failing_item="B")
    run = _ledger(config, tmp_path)

    result = RunRunner(config, run).execute()

    assert result.partial == ("author",)
    assert result.succeeded == ("generate", "execute")
    assert sorted(path.name for path in run.stage_output_dir("author").iterdir()) == [
        "A",
        "C",
    ]
    assert run.outcome == "partial"
    assert read_run(run.path)["stages"]["author"] == "partial"


def _partial_source(tmp_path: Path):
    _, config = _load_foreach_fake(tmp_path, failing_item="B")
    source = _ledger(config, tmp_path, run_id="source")
    assert RunRunner(config, source).execute(to_stage="author").partial == ("author",)
    return config, source


def test_reuse_accepts_a_partial_source_stage(tmp_path: Path) -> None:
    config, source = _partial_source(tmp_path)

    resumed = _ledger(config, tmp_path, run_id="resumed")
    result = RunRunner(config, resumed).execute(
        from_stage="execute", to_stage="execute", reuse=source.path
    )

    assert result.reused == ("generate", "author")
    assert result.succeeded == ("execute",)
    assert resumed.stage("author").reused_from["source_status"] == "partial"
    assert resumed.stage("generate").reused_from["source_status"] == "succeeded"
    assert resumed.outcome == "succeeded"


def test_reuse_accepts_an_older_failed_record_with_a_successful_item(
    tmp_path: Path,
) -> None:
    config, source = _partial_source(tmp_path)
    # Rewrite the test-owned source record in the shape written before the
    # partial status existed.
    stage_path = source.stage_dir("author") / "stage.json"
    document = json.loads(stage_path.read_text(encoding="utf-8"))
    document["status"] = "failed"
    stage_path.write_text(json.dumps(document), encoding="utf-8")

    resumed = _ledger(config, tmp_path, run_id="resumed")
    result = RunRunner(config, resumed).execute(
        from_stage="execute", to_stage="execute", reuse=source.path
    )

    assert result.reused == ("generate", "author")
    assert result.succeeded == ("execute",)
    assert resumed.stage("author").reused_from["source_status"] == "failed"


def test_reuse_rejects_a_failed_stage_without_a_successful_item(
    tmp_path: Path,
) -> None:
    _, config = _load_foreach_fake(tmp_path, item_names=("B",), failing_item="B")
    source = _ledger(config, tmp_path, run_id="source")
    assert RunRunner(config, source).execute(to_stage="author").failed == ("author",)

    resumed = _ledger(config, tmp_path, run_id="resumed")
    with pytest.raises(RunRecordError, match="without a successful item"):
        RunRunner(config, resumed).execute(
            from_stage="execute", to_stage="execute", reuse=source.path
        )


@pytest.mark.parametrize(
    ("document", "expected"),
    [
        ({"status": "succeeded"}, True),
        ({"status": "partial"}, True),
        ({"status": "reused"}, True),
        ({"status": "blocked"}, False),
        ({"status": "not_attempted"}, False),
        (
            {
                "status": "failed",
                "failure": {"kind": "item_failures"},
                "items": [{"id": "A", "exit_code": 1}, {"id": "B", "exit_code": 0}],
            },
            True,
        ),
        (
            {
                "status": "failed",
                "failure": {"kind": "item_failures"},
                "items": [{"id": "A", "exit_code": 1}],
            },
            False,
        ),
        (
            {
                "status": "failed",
                "failure": {"kind": "exit_code"},
                "items": [{"id": "A", "exit_code": 0}],
            },
            False,
        ),
        (
            {
                "status": "failed",
                "failure": {"kind": "item_failures"},
                "items": [{"id": "A", "exit_code": 1, "executed": True}],
            },
            True,
        ),
    ],
)
def test_reuse_eligibility_rule(document: dict, expected: bool) -> None:
    assert is_reusable_stage(document) is expected


def test_loop_guard_counts_partial_attempts_and_retry_overrides(
    tmp_path: Path,
) -> None:
    _, config = _load_foreach_fake(tmp_path, failing_item="B")
    for run_id in ("first", "second"):
        run = _ledger(config, tmp_path, run_id=run_id)
        assert RunRunner(config, run).execute(to_stage="author").partial == ("author",)

    retried = _ledger(config, tmp_path, run_id="third")
    result = RunRunner(config, retried, retry=True).execute(to_stage="author")

    assert result.partial == ("author",)
    assert retried.stage("author").loop_guard_override is True


def _profile_config(tmp_path: Path, profiles: dict) -> tuple[Path, object]:
    """Return a config whose failing generate stage names a model profile."""

    config = _loop_guard_config(tmp_path, failing_stage="generate")
    path = config.source
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["stages"][0]["argv"].extend(
        [
            "--target-profile",
            "{repo:producer}/target-profile.json",
            "--profile",
            "alpha",
            "--profiles-file",
            "{repo:producer}/profiles.yaml",
        ]
    )
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    profiles_path = tmp_path / "repo" / "profiles.yaml"
    profiles_path.write_text(yaml.safe_dump(profiles), encoding="utf-8")
    return profiles_path, load_config(path)


def _profile_entry(**overrides) -> dict:
    entry = {
        "base_url": "http://model.invalid/v1",
        "model": "demo",
        "api_key": "sk-original",
        "temperature": 0.0,
    }
    entry.update(overrides)
    return entry


def test_loop_guard_fingerprint_changes_with_resolved_profile_entry(
    tmp_path: Path,
) -> None:
    profiles_path, config = _profile_config(
        tmp_path, {"alpha": _profile_entry(), "beta": _profile_entry()}
    )
    for run_id in ("first", "second"):
        run = _ledger(config, tmp_path, run_id=run_id)
        assert RunRunner(config, run).execute(to_stage="generate").failed == (
            "generate",
        )
    first = json.loads(
        (tmp_path / "runs" / "first" / "stages" / "generate" / "stage.json").read_text()
    )

    profiles_path.write_text(
        yaml.safe_dump(
            {"alpha": _profile_entry(temperature=0.7), "beta": _profile_entry()}
        ),
        encoding="utf-8",
    )
    changed = _ledger(config, tmp_path, run_id="changed")
    result = RunRunner(config, changed).execute(to_stage="generate")

    assert result.failed == ("generate",)
    assert changed.stage("generate").fingerprint != first["fingerprint"]


def test_loop_guard_fingerprint_ignores_other_profiles_and_secrets(
    tmp_path: Path,
) -> None:
    profiles_path, config = _profile_config(
        tmp_path, {"alpha": _profile_entry(), "beta": _profile_entry()}
    )
    for run_id in ("first", "second"):
        run = _ledger(config, tmp_path, run_id=run_id)
        RunRunner(config, run).execute(to_stage="generate")

    profiles_path.write_text(
        yaml.safe_dump(
            {
                "alpha": _profile_entry(api_key="sk-rotated"),
                "beta": _profile_entry(temperature=0.9),
            }
        ),
        encoding="utf-8",
    )
    third = _ledger(config, tmp_path, run_id="third")
    result = RunRunner(config, third).execute(to_stage="generate")

    assert result.blocked == ("generate",)
    assert third.stage("generate").failure["kind"] == "loop_guard"
    stage_text = (
        tmp_path / "runs" / "first" / "stages" / "generate" / "stage.json"
    ).read_text()
    assert "sk-original" not in stage_text
    assert "model.invalid" not in stage_text


def test_profile_fingerprint_names_each_resolved_profile_without_values(
    tmp_path: Path,
) -> None:
    from asago_orch.run.profiles import profile_fingerprint

    profiles = tmp_path / "profiles.yaml"
    profiles.write_text(
        yaml.safe_dump(
            {
                "alpha": _profile_entry(headers={"Authorization": "Bearer sk-x"}),
                "beta": _profile_entry(model="other"),
            }
        ),
        encoding="utf-8",
    )
    document = profile_fingerprint(
        {
            "--profile": ("alpha", profiles),
            "--review-profile": ("beta", profiles),
            "--review-model-profile": ("gamma", profiles),
            "judge": ("alpha", tmp_path / "missing.yaml"),
        }
    )

    assert document["--profile"]["name"] == "alpha"
    assert len(document["--profile"]["entry_sha256"]) == 64
    assert (
        document["--review-profile"]["entry_sha256"]
        != (document["--profile"]["entry_sha256"])
    )
    assert document["--review-model-profile"] == {
        "name": "gamma",
        "entry_sha256": None,
        "status": "missing_entry",
    }
    assert document["judge"]["status"] == "missing_file"
    rendered = json.dumps(document)
    for secret in ("sk-", "Bearer", "model.invalid", "demo", "other"):
        assert secret not in rendered


def test_profile_fingerprint_ignores_header_secrets_only(tmp_path: Path) -> None:
    from asago_orch.run.profiles import profile_fingerprint

    profiles = tmp_path / "profiles.yaml"

    def digest(entry: dict) -> str:
        profiles.write_text(yaml.safe_dump({"alpha": entry}), encoding="utf-8")
        return profile_fingerprint({"p": ("alpha", profiles)})["p"]["entry_sha256"]

    base = digest(_profile_entry(headers={"Authorization": "a", "X-Tier": "1"}))
    assert base == digest(_profile_entry(headers={"Authorization": "b", "X-Tier": "1"}))
    assert base != digest(_profile_entry(headers={"Authorization": "a", "X-Tier": "2"}))
    assert base != digest(
        _profile_entry(
            base_url="http://other.invalid/v1",
            headers={"Authorization": "a", "X-Tier": "1"},
        )
    )


@pytest.mark.parametrize(
    ("fields", "expected"),
    [
        ({"succeeded": ("a",)}, 0),
        ({"succeeded": ("a",), "partial": ("b",)}, 3),
        ({"partial": ("b",), "failed": ("c",)}, 1),
        ({"partial": ("b",), "blocked": ("c",)}, 1),
        ({"blocked": ("c",)}, 1),
    ],
)
def test_run_exit_code_distinguishes_partial(
    tmp_path: Path, fields: dict, expected: int
) -> None:
    _, config = _load_fake(tmp_path)
    result = RunResult(ledger=_ledger(config, tmp_path), selected=(), **fields)

    assert run_exit_code(result) == expected


def test_output_digest_ignores_finder_metadata_files(tmp_path: Path) -> None:
    (tmp_path / "SCN-001").mkdir()
    (tmp_path / "SCN-001" / "receipt.json").write_text("{}", encoding="utf-8")
    before = output_digest(tmp_path)
    (tmp_path / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
    (tmp_path / "SCN-001" / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1")
    assert output_digest(tmp_path) == before


@pytest.mark.parametrize(
    ("from_stage", "to_stage", "expected"),
    [
        (None, None, ["generate", "author", "execute"]),
        ("author", "execute", ["author", "execute"]),
        (None, "generate", ["generate"]),
    ],
)
def test_select_stage_range_is_inclusive(
    tmp_path: Path, from_stage, to_stage, expected: list[str]
) -> None:
    _, config = _load_foreach_fake(tmp_path)

    selected = select_stage_range(config, from_stage=from_stage, to_stage=to_stage)

    assert [stage.id for stage in selected] == expected


@pytest.mark.parametrize(
    ("from_stage", "to_stage", "message"),
    [
        ("nope", None, "unknown stage 'nope'"),
        (None, "nope", "unknown stage 'nope'"),
        ("nope", "also", "unknown stage 'nope'"),
        ("execute", "author", "stage range is reversed: execute comes after author"),
        ("execute", None, None),
        (None, "generate", None),
    ],
)
def test_select_stage_range_rejects_unknown_and_reversed_ranges(
    tmp_path: Path, from_stage, to_stage, message
) -> None:
    _, config = _load_foreach_fake(tmp_path)

    if message is None:
        assert select_stage_range(config, from_stage=from_stage, to_stage=to_stage)
        return
    with pytest.raises(ConfigError, match=message):
        select_stage_range(config, from_stage=from_stage, to_stage=to_stage)


@pytest.mark.parametrize(
    ("attempt", "expected"),
    [
        ({}, "succeeded"),
        ({"exit_code": 0}, "succeeded"),
        ({"exit_code": 2}, "failed"),
        ({"failure": {"kind": "exception"}}, "failed"),
        ({"failure": {"kind": "gold_leak"}}, "blocked"),
        ({"failure": {"kind": "missing_runner"}, "exit_code": 0}, "blocked"),
        ({"failure": {"kind": "item_failures"}, "items": [{"exit_code": 1}]}, "failed"),
        (
            {
                "failure": {"kind": "item_failures"},
                "items": [{"exit_code": 1}, {"exit_code": 0}],
            },
            "partial",
        ),
        (
            {"failure": {"kind": "gold_leak"}, "interrupted": StageInterrupted(2)},
            "interrupted",
        ),
    ],
)
def test_stage_attempt_status(attempt: dict, expected: str) -> None:
    assert _StageAttempt(**attempt).status() == expected


@pytest.mark.parametrize(
    ("value", "reaches"),
    [
        ("--gold={gold}/answers", True),
        ("/work/repo/data/gold/answer.yaml", True),
        ("data/gold/answer.yaml", True),
        ("../repo/data/gold", True),
        ("data/other.txt", False),
        ("/elsewhere/notes.txt", False),
        ("plain-value", False),
    ],
)
def test_value_reaches_gold(tmp_path: Path, value: str, reaches: bool) -> None:
    repo = tmp_path / "repo"
    gold = repo / "data" / "gold"
    gold.mkdir(parents=True)
    value = value.replace("/work/repo", str(repo))

    assert _value_reaches_gold(value, gold, (repo, repo / "config")) is reaches


_ANALYTICAL = "observation: {assessment: {disposition: analytical_only%s}}\n"


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (None, None),
        ("{not yaml", None),
        ("- a list\n", None),
        ("observation: 1\n", None),
        ("observation: {assessment: {disposition: executable}}\n", None),
        (_ANALYTICAL % "", "unspecified"),
        (_ANALYTICAL % ", reason: ' why '", "why"),
        (_ANALYTICAL % ", reason: ' '", "unspecified"),
    ],
)
def test_non_executable_reason_reads_the_producer_assessment(
    tmp_path: Path, text: str | None, expected: str | None
) -> None:
    item = tmp_path / "SCN-1.yaml"
    if text is not None:
        item.write_text(text, encoding="utf-8")

    assert _non_executable_reason(SimpleNamespace(id="author"), item) == expected
    assert _non_executable_reason(SimpleNamespace(id="execute"), item) is None


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("deduplication: {status: unique}\n", None),
        ("deduplication: {status: duplicate, duplicate_of: ' '}\n", None),
        ("deduplication: {status: duplicate, duplicate_of: 7}\n", None),
        ("deduplication: {status: duplicate, duplicate_of: ' A '}\n", ("A", {})),
        (
            "deduplication: {status: duplicate, duplicate_of: A, key: {uca: 1}}\n",
            ("A", {"uca": 1}),
        ),
    ],
)
def test_duplicate_skip_reason_reads_the_producer_deduplication(
    tmp_path: Path, text: str, expected: tuple | None
) -> None:
    item = tmp_path / "SCN-1.yaml"
    item.write_text(text, encoding="utf-8")

    assert _duplicate_skip_reason(SimpleNamespace(id="author"), item) == expected
    assert _duplicate_skip_reason(SimpleNamespace(id="execute"), item) is None
