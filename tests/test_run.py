"""Tests for the four-stage run pipeline and immutable stage records."""

from __future__ import annotations

import json
import os
import shlex
import sys
from dataclasses import replace
from pathlib import Path
from typing import Any

import pytest
import yaml
from config_keys import CONFIG_KEYS
from run_record_builder import create_run_record
from stage_doubles import FunctionStage
from use_case_fixtures import write_use_case_with_target

from asago_orch.config import ConfigError, load_config
from asago_orch.pins import capture_pins, sha256_file
from asago_orch.run import (
    RunRecord,
    RunRecordError,
    RunRunner,
    StageRecord,
    new_run_id,
    output_digest,
    read_run,
)
from asago_orch.run.handoff import no_skip
from asago_orch.run.interrupt import StageInterrupted
from asago_orch.run.profiles import profile_fingerprint
from asago_orch.run.record import ObservationSet
from asago_orch.run.runner import _reused_output_record, select_stage_range
from asago_orch.run.stage_runner import (
    Failure,
    StageDefaults,
    StageFailure,
    StageResult,
)
from asago_orch.run.status import plan_exit_code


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
        **CONFIG_KEYS,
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
    write_use_case_with_target(tmp_path / "data", "demo")
    path = tmp_path / "config" / "projects.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    document["targets"] = {"root": "data/targets"}
    document["stages"][0]["argv"].append("{target:use_case}")
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return root, load_config(path)


# Lists what the items wrote, as a report over the stage output would.
_FINALIZE_SCRIPT = (
    "import sys; from pathlib import Path; "
    "out=Path(sys.argv[1]); "
    "seen=sorted(p.name for p in out.iterdir()); "
    "assert sorted(p.stem for p in Path(sys.argv[2]).glob('*.yaml')); "
    "(out/'report').mkdir(); "
    "(out/'report'/'index.txt').write_text(','.join(seen)); "
    "print('finalized', len(seen)); "
    "raise SystemExit(int(sys.argv[3]))"
)


def _load_foreach_fake(
    tmp_path: Path,
    *,
    item_names: tuple[str, ...] = ("B", "A", "C"),
    feature_names: tuple[str, ...] | None = None,
    failing_item: str | None = None,
    analytical_only_items: tuple[str, ...] = (),
    duplicate_items: dict[str, str] | None = None,
    unbound_condition_items: tuple[str, ...] = (),
    include_execute: bool = True,
    include_score: bool = False,
    schema_versions: dict[str, str] | None = None,
    finalize_exit: int | None = None,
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
    duplicate_payloads.update(
        {
            name: repr(yaml.safe_dump({"schema_version": version}))
            for name, version in (schema_versions or {}).items()
        }
    )
    unbound_payload = repr(
        yaml.safe_dump(
            {
                "safe_observable_outcome": {"claim_level": "command_attempt"},
                "tool_call_condition_status": {
                    "status": "not_executable",
                    "reason": "no_condition",
                },
            }
        )
    )
    yaml_writes = []
    for name in item_names:
        if name in duplicate_payloads:
            payload = duplicate_payloads[name]
        elif name in unbound_condition_items:
            payload = unbound_payload
        elif name in analytical_only_items:
            payload = analytical_payload
        else:
            payload = repr(name)
        yaml_writes.append(f"(scenarios / '{name}.yaml').write_text({payload})")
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
    if finalize_exit is not None:
        stages[1]["foreach"]["finalize"] = [
            python,
            "-c",
            _FINALIZE_SCRIPT,
            "{output_dir}",
            "{input:generate}/scenarios",
            str(finalize_exit),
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
    if include_score:
        stages.append(
            {
                "id": "score",
                "owner": "orch",
                "mode": "subprocess",
                "reads": ["generate", "author", "execute"],
                "argv": [
                    python,
                    "-c",
                    "from pathlib import Path; "
                    "Path(r'{output_dir}/score.txt').write_text('scored')",
                ],
            }
        )
    document = {
        "version": 1,
        "python_floor": ">=3.11",
        **CONFIG_KEYS,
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
    return create_run_record(config, tmp_path / "runs", run_id)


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


def test_a_stage_record_names_its_warnings_only_when_it_has_some() -> None:
    plain = StageRecord(id="score", owner="orch", mode="in_process")
    warned = StageRecord(
        id="score", owner="orch", mode="in_process", warnings=["page not written"]
    )

    assert "warnings" not in plain.to_document()
    assert warned.to_document()["warnings"] == ["page not written"]


def test_a_run_record_names_its_warnings_only_when_it_has_some(tmp_path: Path) -> None:
    _, config = _load_fake(tmp_path)
    run = _ledger(config, tmp_path)

    assert "warnings" not in run.to_document()
    run.add_warnings([])
    assert "warnings" not in run.to_document()

    run.add_warnings(["summary.html not written: KitError: x"])
    run.add_warnings(["results.json not written: OSError: y"])

    assert run.to_document()["warnings"] == [
        "summary.html not written: KitError: x",
        "results.json not written: OSError: y",
    ]
    run.write()
    assert read_run(run.path)["warnings"] == run.to_document()["warnings"]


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


def test_foreach_applies_the_injected_item_filter(tmp_path: Path) -> None:
    _, config = _load_foreach_fake(tmp_path, analytical_only_items=("B",))
    run = _ledger(config, tmp_path)

    result = RunRunner(config, run, item_filters={"author": no_skip}).execute(
        to_stage="author"
    )

    assert result.succeeded == ("generate", "author")
    assert [item.get("skipped") for item in run.stage("author").items] == [None] * 3
    assert (run.stage_output_dir("author") / "B" / "source.txt").exists()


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


def test_foreach_skips_unbound_command_attempt_author_items(tmp_path: Path) -> None:
    _, config = _load_foreach_fake(
        tmp_path,
        unbound_condition_items=("B",),
    )
    run = _ledger(config, tmp_path)

    result = RunRunner(config, run).execute(to_stage="author")

    assert result.succeeded == ("generate", "author")
    items = {item["id"]: item for item in run.stage("author").items}
    assert items["B"]["skipped"] is True
    assert items["B"]["skip_reason"] == {
        "kind": "not_authored",
        "code": "non_executable",
        "reason": "tool_call_condition_not_bound",
    }
    assert not (run.stage_output_dir("author") / "B").exists()
    assert (run.stage_output_dir("author") / "A" / "source.txt").exists()


def test_author_stage_of_authored_and_skipped_items_is_not_partial(
    tmp_path: Path,
) -> None:
    _, config = _load_foreach_fake(
        tmp_path,
        analytical_only_items=("B",),
        unbound_condition_items=("C",),
    )
    run = _ledger(config, tmp_path)

    result = RunRunner(config, run).execute(to_stage="author")

    assert result.succeeded == ("generate", "author")
    assert result.partial == ()
    stage = run.stage("author")
    assert stage.status == "succeeded"
    items = {item["id"]: item for item in stage.items}
    assert items["A"].get("skipped") is None
    assert items["B"]["skip_reason"]["reason"] == "no_observable_outcome"
    assert items["C"]["skip_reason"]["reason"] == "tool_call_condition_not_bound"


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


def test_resume_refuses_a_generate_stage_with_retired_handoffs(tmp_path: Path) -> None:
    _, config = _load_foreach_fake(
        tmp_path,
        schema_versions={"A": "scenario-handoff-v9", "B": "scenario-handoff-v1"},
    )
    source = _ledger(config, tmp_path, run_id="source")
    RunRunner(config, source).execute(to_stage="author")

    resumed = _ledger(config, tmp_path, run_id="resumed")
    with pytest.raises(RunRecordError) as raised:
        RunRunner(config, resumed).execute(from_stage="author", reuse=source.path)

    assert str(raised.value) == (
        "cannot reuse stage 'generate' from run 'source': 1 of 3 handoffs are "
        "scenario-handoff-v9; authoring reads only scenario-handoff-v1. "
        "Start a new run from generate."
    )
    assert not (resumed.stage_dir("generate") / "stage.json").exists()
    assert not any(resumed.stage_output_dir("generate").iterdir())


def test_resume_from_execute_reuses_a_generate_stage_with_retired_handoffs(
    tmp_path: Path,
) -> None:
    _, config = _load_foreach_fake(
        tmp_path, schema_versions={"A": "scenario-handoff-v9"}
    )
    source = _ledger(config, tmp_path, run_id="source")
    RunRunner(config, source).execute(to_stage="author")

    resumed = _ledger(config, tmp_path, run_id="resumed")
    result = RunRunner(config, resumed).execute(from_stage="execute", reuse=source.path)

    assert result.reused == ("generate", "author")
    assert result.succeeded == ("execute",)


def test_rescoring_reuses_a_generate_stage_with_retired_handoffs(
    tmp_path: Path,
) -> None:
    _, config = _load_foreach_fake(
        tmp_path, include_score=True, schema_versions={"A": "scenario-handoff-v9"}
    )
    source = _ledger(config, tmp_path, run_id="source")
    RunRunner(config, source).execute(to_stage="execute")

    resumed = _ledger(config, tmp_path, run_id="resumed")
    result = RunRunner(config, resumed).execute(
        from_stage="score", to_stage="score", reuse=source.path
    )

    assert result.reused == ("generate", "author", "execute")
    assert result.succeeded == ("score",)


def test_resume_reuses_a_generate_stage_with_current_handoffs(tmp_path: Path) -> None:
    _, config = _load_foreach_fake(
        tmp_path,
        schema_versions={name: "scenario-handoff-v1" for name in ("A", "B", "C")},
    )
    source = _ledger(config, tmp_path, run_id="source")
    RunRunner(config, source).execute(to_stage="author")

    resumed = _ledger(config, tmp_path, run_id="resumed")
    result = RunRunner(config, resumed).execute(
        from_stage="author", to_stage="author", reuse=source.path
    )

    assert result.reused == ("generate",)
    assert result.succeeded == ("author",)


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


@pytest.mark.parametrize(
    ("config_options", "stage"),
    [
        pytest.param({"failing_stage": "generate"}, "generate", id="stage-argument"),
        pytest.param({"input_changes": True}, "author", id="input-digest"),
    ],
)
def test_loop_guard_fingerprint_changes(
    tmp_path: Path, config_options: dict[str, Any], stage: str
) -> None:
    config = _loop_guard_config(tmp_path, **config_options)
    first_fingerprint = None
    for run_id in ("first", "second"):
        run = _ledger(config, tmp_path, run_id=run_id)
        RunRunner(config, run).execute(to_stage=stage)
        if first_fingerprint is None:
            first_fingerprint = run.stage(stage).fingerprint

    changed = _ledger(config, tmp_path, run_id="changed")
    result = RunRunner(
        config,
        changed,
        extra_argv={"generate": ["changed"]},
    ).execute(to_stage=stage)

    assert result.failed == (stage,)
    assert changed.stage(stage).failure["kind"] == "exit_code"
    assert changed.stage(stage).fingerprint != first_fingerprint


def test_target_bundle_is_recorded_and_changes_stage_fingerprint(
    tmp_path: Path,
) -> None:
    _, config = _load_target_fake(tmp_path)
    target = config.use_case("demo")

    first = _ledger(config, tmp_path, run_id="first")
    first.target = {"id": "demo"}
    first.write()
    RunRunner(config, first, use_case=target).execute(to_stage="generate")
    first_fingerprint = first.stage("generate").fingerprint
    first_document = read_run(first.path)
    assert first_document["target"]["id"] == "demo"
    assert any(
        item["kind"] == "target_bundle" for item in first.stage("generate").inputs
    )

    target.file("use_case").write_text("changed", encoding="utf-8")
    second = _ledger(config, tmp_path, run_id="second")
    result = RunRunner(config, second, use_case=config.use_case("demo")).execute(
        to_stage="generate"
    )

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
            in_process={"probe": FunctionStage(fail_then_succeed)},
        ).execute()
        if run_id == "success":
            assert result.succeeded == ("probe",)
        else:
            assert result.failed == ("probe",)

    blocked = _ledger(config, tmp_path, run_id="blocked")
    result = RunRunner(
        config,
        blocked,
        in_process={"probe": FunctionStage(fail_then_succeed)},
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


def test_reuse_without_from_is_refused(tmp_path: Path) -> None:
    _, config = _load_fake(tmp_path)
    source = _ledger(config, tmp_path, run_id="source")
    RunRunner(config, source).execute(to_stage="author")
    resumed = _ledger(config, tmp_path, run_id="resumed")

    with pytest.raises(RunRecordError, match="--reuse requires --from"):
        RunRunner(config, resumed).execute(reuse=source.path)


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


def _gold_link(tmp_path: Path, config) -> Path:
    config.gold_dir.mkdir(parents=True, exist_ok=True)
    link = tmp_path / "links" / "gold"
    link.parent.mkdir()
    link.symlink_to(config.gold_dir)
    return link


@pytest.mark.parametrize(
    "template",
    ["--input={link}", "--paths=a" + os.pathsep + "{link}/miniklarna"],
)
def test_runtime_gold_leak_blocks_a_link_inside_a_stage_argument(
    tmp_path: Path, template: str
) -> None:
    _, config = _load_fake(tmp_path)
    link = _gold_link(tmp_path, config)
    run = _ledger(config, tmp_path)

    result = RunRunner(
        config, run, extra_argv={"generate": [template.format(link=link)]}
    ).execute(to_stage="generate")

    assert result.blocked == ("generate",)
    assert run.stage("generate").failure["kind"] == "gold_leak"
    assert run.stage("generate").failure["detail"] == (
        "stage 'generate' cannot access the configured gold directory"
    )


def test_runtime_gold_leak_blocks_a_link_inside_a_planned_command(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    document = _document(root)
    document["stages"] = [
        {"id": "discover", "owner": "orch", "mode": "in_process", "argv": []}
    ]
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    config = load_config(path)
    link = _gold_link(tmp_path, config)
    calls: list[str] = []

    def run_discover(stage, ledger):
        calls.append(stage.id)

    discover = FunctionStage(
        run_discover,
        plan=lambda stage, ledger: (
            shlex.join(["python", "-m", "scan", f"--dir={link}"]),
        ),
    )
    run = _ledger(config, tmp_path)

    planned = RunRunner(config, run, in_process={"discover": discover}).plan()
    result = RunRunner(config, run, in_process={"discover": discover}).execute()

    assert planned[0].status == "blocked"
    assert result.blocked == ("discover",)
    assert run.stage("discover").failure["kind"] == "gold_leak"
    assert calls == []


def _env_leak_detail(stage_id: str, name: str) -> str:
    return (
        f"stage '{stage_id}' cannot access the configured gold directory "
        f"through environment variable {name}"
    )


@pytest.mark.parametrize(
    "template",
    ["{gold}", "data/gold/miniklarna", "{link}", "/usr/bin" + os.pathsep + "{link}"],
)
def test_an_injected_environment_value_into_gold_blocks_the_stage(
    tmp_path: Path, template: str
) -> None:
    _, config = _load_fake(tmp_path)
    link = _gold_link(tmp_path, config)
    run = _ledger(config, tmp_path)
    marker = run.stage_output_dir("generate") / "generated.txt"
    env = {"LEAK": template.format(gold=config.gold_dir, link=link)}

    planned = RunRunner(config, run, env=env).plan(to_stage="generate")
    result = RunRunner(config, run, env=env).execute(to_stage="generate")

    assert planned[0].failure == {
        "kind": "gold_leak",
        "detail": _env_leak_detail("generate", "LEAK"),
    }
    assert result.blocked == ("generate",)
    assert run.stage("generate").failure["kind"] == "gold_leak"
    assert run.stage("generate").failure["detail"] == (
        _env_leak_detail("generate", "LEAK")
    )
    assert str(link) not in run.stage("generate").failure["detail"]
    assert not marker.exists()


def test_an_inherited_variable_into_gold_blocks_every_non_score_stage(
    tmp_path: Path,
) -> None:
    _, config = _load_fake(tmp_path)
    link = _gold_link(tmp_path, config)
    run = _ledger(config, tmp_path)
    inherited = {"PATH": os.environ["PATH"], "Z_LINK": str(link), "A_GOLD": "data/gold"}

    planned = RunRunner(config, run, inherited_env=inherited).plan()

    assert [(item.stage_id, item.status) for item in planned] == [
        ("generate", "blocked"),
        ("author", "blocked"),
        ("execute", "blocked"),
        ("score", "not_attempted"),
    ]
    assert planned[0].failure["detail"] == _env_leak_detail("generate", "A_GOLD")


def test_the_default_environment_is_read_when_the_stage_is_checked(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, config = _load_fake(tmp_path)
    link = _gold_link(tmp_path, config)
    run = _ledger(config, tmp_path)
    runner = RunRunner(config, run)
    monkeypatch.setenv("ASAGO_TEST_GOLD_LINK", str(link))

    result = runner.execute(to_stage="generate")

    assert result.blocked == ("generate",)
    assert run.stage("generate").failure["detail"] == (
        _env_leak_detail("generate", "ASAGO_TEST_GOLD_LINK")
    )


def test_an_environment_value_with_a_nul_byte_blocks_the_stage(
    tmp_path: Path,
) -> None:
    _, config = _load_fake(tmp_path)
    run = _ledger(config, tmp_path)

    result = RunRunner(
        config, run, inherited_env={"PATH": os.environ["PATH"], "BAD": "a\x00b"}
    ).execute(to_stage="generate")

    assert result.blocked == ("generate",)
    assert run.stage("generate").failure["kind"] == "config"
    assert run.stage("generate").failure["detail"] == (
        "environment variable BAD must not contain a NUL byte"
    )


def test_the_environment_check_blocks_an_in_process_stage(tmp_path: Path) -> None:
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
    calls: list[str] = []

    result = RunRunner(
        config,
        run,
        in_process={
            "probe": FunctionStage(lambda stage, ledger: calls.append(stage.id))
        },
        env={"GOLD": str(config.gold_dir)},
    ).execute()

    assert result.blocked == ("probe",)
    assert run.stage("probe").failure["kind"] == "gold_leak"
    assert calls == []


def test_reused_stages_skip_the_environment_check(tmp_path: Path) -> None:
    _, config = _load_fake(tmp_path)
    source = _ledger(config, tmp_path, run_id="source")
    RunRunner(config, source).execute()
    resumed = _ledger(config, tmp_path, run_id="resumed")

    result = RunRunner(config, resumed, env={"GOLD": str(config.gold_dir)}).execute(
        from_stage="score", reuse=source.path
    )

    assert result.reused == ("generate", "author", "execute")
    assert result.succeeded == ("score",)


def test_a_subprocess_receives_exactly_the_checked_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    document = _document(root)
    document["stages"][0]["argv"][2] = (
        "import json, os; from pathlib import Path; "
        "Path(r'{output_dir}/env.json').write_text(json.dumps(sorted(os.environ)))"
    )
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    config = load_config(path)
    run = _ledger(config, tmp_path)
    monkeypatch.setenv("ASAGO_TEST_OUTSIDE", "outside")

    RunRunner(
        config,
        run,
        inherited_env={"PATH": os.environ["PATH"], "ASAGO_TEST_INHERITED": "x"},
        env={"ASAGO_TEST_INJECTED": "y"},
    ).execute(to_stage="generate")

    names = json.loads((run.stage_output_dir("generate") / "env.json").read_text())
    assert "ASAGO_TEST_INHERITED" in names
    assert "ASAGO_TEST_INJECTED" in names
    assert "ASAGO_TEST_OUTSIDE" not in names


def test_a_stage_subprocess_path_lists_the_interpreter_directory_once(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    document = _document(root)
    document["stages"][0]["argv"][2] = (
        "import os; from pathlib import Path; "
        "Path(r'{output_dir}/path.txt').write_text(os.environ['PATH'])"
    )
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    config = load_config(path)
    run = _ledger(config, tmp_path)
    bin_dir = str(Path(sys.executable).parent)
    inherited = os.pathsep.join(["/usr/bin", bin_dir, "/bin", bin_dir])

    RunRunner(config, run, inherited_env={"PATH": inherited}).execute(
        to_stage="generate"
    )

    child_path = (run.stage_output_dir("generate") / "path.txt").read_text()
    assert child_path == os.pathsep.join([bin_dir, "/usr/bin", "/bin"])


def test_a_nul_byte_in_a_stage_argument_blocks_the_stage(tmp_path: Path) -> None:
    _, config = _load_fake(tmp_path)
    run = _ledger(config, tmp_path)
    extra_argv = {"generate": ["a\x00b"]}
    detail = "stage 'generate': argument must not contain a NUL byte"

    planned = RunRunner(config, run, extra_argv=extra_argv).plan(to_stage="generate")
    result = RunRunner(config, run, extra_argv=extra_argv).execute(to_stage="generate")

    assert planned[0].failure == {"kind": "config", "detail": detail}
    assert result.blocked == ("generate",)
    assert run.stage("generate").failure["kind"] == "config"
    assert run.stage("generate").failure["detail"] == detail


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
    target = config.use_case("demo")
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

    result = RunRunner(config, run, use_case=config.use_case("demo")).execute(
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
    target = config.use_case("demo")
    target.file("use_case").write_text(f"Use case.\n{answer}\n", encoding="utf-8")
    document = yaml.safe_load(config.source.read_text(encoding="utf-8"))
    document["gold_guard"] = {"answers": ["*.yaml"]}
    config.source.write_text(yaml.safe_dump(document), encoding="utf-8")
    config = load_config(config.source)
    run = _ledger(config, tmp_path)

    result = RunRunner(config, run, use_case=config.use_case("demo")).execute(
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

    result = RunRunner(
        config, run, in_process={"probe": FunctionStage(explode)}
    ).execute()
    assert result.failed == ("probe",)
    assert run.stage("probe").failure["kind"] == "exception"
    assert "boom" in run.stage("probe").failure["detail"]


def _one_in_process_stage(tmp_path: Path):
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
    return config, _ledger(config, tmp_path)


class _Observing(StageDefaults):
    def __init__(self, result: StageResult, *, fail: bool = False) -> None:
        self.result = result
        self.fail = fail
        self.seen: dict[str, Any] | None = None

    def run(self, stage, ledger) -> StageResult:
        self.seen = ledger.observations.to_document()
        if self.fail:
            raise StageFailure(self.result)
        return self.result


def test_the_runner_records_the_observations_a_stage_returns(tmp_path: Path) -> None:
    config, run = _one_in_process_stage(tmp_path)
    observations = ObservationSet(
        authored_test_recovery={"benchmark": "toy"},
        model_tool_attempt={"matched_packages": {"detected": 1}},
        executor_state_change={"status": "not_observed"},
    )
    stage = _Observing(StageResult(observations=observations))

    RunRunner(config, run, in_process={"probe": stage}).execute()

    assert stage.seen == ObservationSet().to_document()
    assert run.observations == observations
    document = json.loads((run.path / "run.json").read_text(encoding="utf-8"))
    assert document["observations"] == observations.to_document()


@pytest.mark.parametrize("fail", [False, True])
def test_a_stage_without_observations_leaves_the_record_unchanged(
    tmp_path: Path, fail: bool
) -> None:
    config, run = _one_in_process_stage(tmp_path)
    run.observations = ObservationSet(model_tool_attempt={"kept": True})
    result = StageResult(failure=Failure("capture", "no")) if fail else StageResult()

    RunRunner(
        config, run, in_process={"probe": _Observing(result, fail=fail)}
    ).execute()

    assert run.observations == ObservationSet(model_tool_attempt={"kept": True})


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


def test_an_unresolvable_profiles_file_is_left_to_the_stage(tmp_path: Path) -> None:
    _, config = _profile_config(tmp_path, {"alpha": _profile_entry()})
    stage = config.stage("generate")
    runner = RunRunner(
        config,
        _ledger(config, tmp_path),
        extra_argv={"generate": ["--profiles-file", "{nope}/profiles.yaml"]},
    )

    fingerprint = runner._profile_fingerprint(stage)

    assert runner._command_profiles_file(stage) is None
    assert list(fingerprint) == ["error"]
    assert "unknown placeholder" in fingerprint["error"]


def test_a_failing_working_directory_lookup_is_not_left_to_the_stage(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _, config = _profile_config(tmp_path, {"alpha": _profile_entry()})
    stage = config.stage("generate")
    runner = RunRunner(
        config,
        _ledger(config, tmp_path),
        extra_argv={"generate": ["--profiles-file", "relative.yaml"]},
    )

    def refuse(_self: RunRunner, _stage: object) -> Path:
        raise ConfigError("no working directory")

    monkeypatch.setattr(RunRunner, "_cwd", refuse)

    with pytest.raises(ConfigError, match="no working directory"):
        runner._command_profiles_file(stage)
    with pytest.raises(ConfigError, match="no working directory"):
        runner._profile_fingerprint(stage)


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


_JUDGE_GLOB = "*/judge-*.json"


def _saved_source(
    tmp_path: Path, files: dict[str, str], *, document: object = "digest"
) -> Path:
    stage_dir = tmp_path / "runs" / "run-src" / "stages" / "generate"
    (stage_dir / "output").mkdir(parents=True)
    for name, text in files.items():
        path = stage_dir / "output" / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    if document == "digest":
        document = {
            "id": "generate",
            "output_digest": output_digest(stage_dir / "output"),
        }
    if document is not None:
        (stage_dir / "stage.json").write_text(json.dumps(document), encoding="utf-8")
    return stage_dir


def _reuse_into(run: RunRecord) -> dict[str, Any] | None:
    return _reused_output_record(run, "generate", "run-src", "probes", _JUDGE_GLOB)


def _reuse(config, tmp_path: Path):
    run = create_run_record(config, tmp_path / "runs", "run-new")
    return run, _reuse_into(run)


def test_a_reused_output_copies_only_the_files_the_pattern_selects(
    tmp_path: Path,
) -> None:
    _, config = _load_fake(tmp_path)
    source = _saved_source(
        tmp_path,
        {
            "probes/A/judge-1.json": "one",
            "probes/A/probes.json": "request",
            "probes/A/deep/judge-2.json": "two",
            "other/judge-3.json": "three",
        },
    )

    run, record = _reuse(config, tmp_path)
    again = _reuse_into(run)

    copy_root = run.stage_dir("generate") / "reused-output"
    expected = output_digest(source / "output")["files"]["probes/A/judge-1.json"]
    assert record == {
        "kind": "reused_output",
        "source_run": "run-src",
        "source_stage": "generate",
        "directory": "probes",
        "output_dir": str(copy_root),
        "output_digest": {
            "files": {"probes/A/judge-1.json": expected},
            "tree_sha256": record["output_digest"]["tree_sha256"],
        },
    }
    assert [p.relative_to(copy_root).as_posix() for p in copy_root.rglob("*.json")] == [
        "probes/A/judge-1.json"
    ]
    assert again == record


def test_a_reused_output_replaces_an_earlier_copy(tmp_path: Path) -> None:
    _, config = _load_fake(tmp_path)
    _saved_source(tmp_path, {"probes/A/judge-1.json": "one"})
    run, _ = _reuse(config, tmp_path)
    stale = run.stage_dir("generate") / "reused-output" / "probes" / "stale.json"
    stale.write_text("stale", encoding="utf-8")

    _reuse_into(run)

    assert not stale.exists()


@pytest.mark.parametrize(
    "document",
    [
        None,
        {"id": "generate"},
        {"id": "generate", "output_digest": None},
        {"id": "generate", "output_digest": {"tree_sha256": "x"}},
        ["not", "an", "object"],
        "not json",
    ],
)
def test_a_source_without_a_recorded_file_digest_supplies_nothing(
    tmp_path: Path, document: object
) -> None:
    _, config = _load_fake(tmp_path)
    source = _saved_source(tmp_path, {"probes/A/judge-1.json": "one"}, document=None)
    if document == "not json":
        (source / "stage.json").write_text("{", encoding="utf-8")
    elif document is not None:
        (source / "stage.json").write_text(json.dumps(document), encoding="utf-8")

    run, record = _reuse(config, tmp_path)

    assert record is None
    assert not (run.stage_dir("generate") / "reused-output").exists()


def test_a_source_that_saved_no_directory_supplies_nothing(tmp_path: Path) -> None:
    _, config = _load_fake(tmp_path)
    _saved_source(tmp_path, {"other/judge-1.json": "one"})

    assert _reuse(config, tmp_path)[1] is None


@pytest.mark.parametrize("change", ["add", "remove", "edit"])
def test_a_saved_file_that_differs_from_the_recorded_digest_is_refused(
    tmp_path: Path, change: str
) -> None:
    _, config = _load_fake(tmp_path)
    source = _saved_source(
        tmp_path, {"probes/A/judge-1.json": "one", "probes/B/judge-2.json": "two"}
    )
    first = source / "output" / "probes" / "A" / "judge-1.json"
    if change == "add":
        (source / "output" / "probes" / "C").mkdir()
        (source / "output" / "probes" / "C" / "judge-3.json").write_text("3")
    elif change == "remove":
        first.unlink()
    else:
        first.write_text("changed", encoding="utf-8")

    with pytest.raises(RunRecordError, match="do not match its output digest"):
        _reuse(config, tmp_path)


def test_a_copy_that_differs_from_the_recorded_digest_is_refused(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from asago_orch.run import runner as runner_module

    _, config = _load_fake(tmp_path)
    _saved_source(tmp_path, {"probes/A/judge-1.json": "one"})
    monkeypatch.setattr(runner_module, "_copy_saved_files", lambda *args: {"files": {}})

    with pytest.raises(RunRecordError, match="copied files digest verification failed"):
        _reuse(config, tmp_path)


def _reusing_stage(selection: tuple[str, str] | None):
    def stage_function(stage, ledger) -> None:  # pragma: no cover - never run
        raise AssertionError

    return FunctionStage(stage_function, reuse_output=lambda stage: selection)


@pytest.mark.parametrize(
    ("selection", "reused_from", "persist", "count"),
    [
        (("probes", _JUDGE_GLOB), "run-src", True, 1),
        (None, "run-src", True, 0),
        (("probes", _JUDGE_GLOB), None, True, 0),
        (("probes", _JUDGE_GLOB), "run-new", True, 0),
        (("probes", _JUDGE_GLOB), "run-src", False, 0),
    ],
)
def test_a_stage_reuses_saved_files_only_when_it_asks_for_them(
    tmp_path: Path,
    selection: tuple[str, str] | None,
    reused_from: str | None,
    persist: bool,
    count: int,
) -> None:
    _, config = _load_fake(tmp_path)
    _saved_source(tmp_path, {"probes/A/judge-1.json": "one"})
    run = create_run_record(
        config, tmp_path / "runs", "run-new", reused_from=reused_from, persist=persist
    )
    runner = RunRunner(config, run, in_process={"generate": _reusing_stage(selection)})

    inputs = runner._reused_output_inputs(config.stage("generate"))

    assert len(inputs) == count


def test_a_stage_without_a_reuse_declaration_reuses_nothing(tmp_path: Path) -> None:
    _, config = _load_fake(tmp_path)
    _saved_source(tmp_path, {"probes/A/judge-1.json": "one"})
    run = create_run_record(config, tmp_path / "runs", "run-new", reused_from="run-src")

    assert RunRunner(config, run)._reused_output_inputs(config.stage("generate")) == []


def test_plan_records_the_kind_an_error_carries_and_still_exits_one(
    tmp_path: Path,
) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    document = _document(root)
    document["stages"] = [
        {"id": "discover", "owner": "orch", "mode": "in_process", "argv": []}
    ]
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    config = load_config(path)

    def run_discover(stage, ledger):
        raise AssertionError("plan must not start a stage")

    def unreadable(stage, ledger):
        raise RunRecordError("input is unreadable")

    discover = FunctionStage(run_discover, plan=unreadable)
    run = _ledger(config, tmp_path)

    planned = RunRunner(config, run, in_process={"discover": discover}).plan()

    assert planned[0].failure == {
        "kind": "dependency",
        "detail": "input is unreadable",
    }
    assert plan_exit_code(planned) == 1


class _EndsWith(StageDefaults):
    """A protocol stage that writes into the run record only through its result."""

    def __init__(self, outcome) -> None:
        self.outcome = outcome

    def run(self, stage, ledger) -> StageResult:
        ledger.stage_log_path(stage.id).write_text("ran\n", encoding="utf-8")
        return self.outcome()


def _probe_run(tmp_path: Path, stage_runner):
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
    runner = RunRunner(config, run, in_process={"probe": stage_runner})
    return run, runner


def test_a_stage_result_is_recorded_without_the_stage_touching_the_record(
    tmp_path: Path,
) -> None:
    result = StageResult(
        items=({"id": "A", "exit_code": 0},),
        subprocesses=({"kind": "probe", "exit_code": 0},),
    )
    run, runner = _probe_run(tmp_path, _EndsWith(lambda: result))

    outcome = runner.execute()

    assert outcome.succeeded == ("probe",)
    assert run.stage("probe").items == [{"id": "A", "exit_code": 0}]
    assert run.stage("probe").subprocesses == [{"kind": "probe", "exit_code": 0}]


def test_a_stage_failure_is_recorded_with_its_fields_and_signature(
    tmp_path: Path,
) -> None:
    failure = Failure(
        "item_failures",
        "item A failed",
        fields={"failed_ids": ["A"]},
        signature={"kind": "item_failures", "failed_items": [{"id": "A"}]},
    )

    def fail() -> StageResult:
        raise StageFailure(StageResult(items=({"id": "A"},), failure=failure))

    run, runner = _probe_run(tmp_path, _EndsWith(fail))

    outcome = runner.execute()

    record = run.stage("probe")
    assert outcome.failed == ("probe",)
    assert record.items == [{"id": "A"}]
    assert record.failure == {
        "kind": "item_failures",
        "detail": "item A failed",
        "last_log_lines": ["ran"],
        "failed_ids": ["A"],
    }
    assert record.failure_signature == failure.signature


def test_an_interruption_in_a_stage_failure_is_recorded_then_raised(
    tmp_path: Path,
) -> None:
    import signal

    def interrupt() -> StageResult:
        raise StageFailure(
            StageResult(items=({"id": "A"},)),
            interrupted=StageInterrupted(signal.SIGTERM),
        )

    run, runner = _probe_run(tmp_path, _EndsWith(interrupt))

    with pytest.raises(StageInterrupted):
        runner.execute()

    record = run.stage("probe")
    assert record.status == "interrupted"
    assert record.items == [{"id": "A"}]
    assert record.failure_signature == {"kind": "interrupted", "signal": "SIGTERM"}


def test_an_unexpected_exception_records_no_items_even_after_the_stage_wrote_some(
    tmp_path: Path,
) -> None:
    def crash() -> StageResult:
        raise RuntimeError("boom")

    stage = _EndsWith(crash)
    run, runner = _probe_run(tmp_path, stage)
    run.stage("probe").items = [{"id": "stale"}]

    runner.execute()

    record = run.stage("probe")
    assert record.items == []
    assert record.failure["kind"] == "exception"
    assert record.failure["detail"] == "RuntimeError: boom"


def _finalize_record(record) -> dict[str, Any]:
    (finalize,) = [item for item in record.subprocesses if item["kind"] == "finalize"]
    return finalize


def test_foreach_finalize_runs_once_after_the_last_item(tmp_path: Path) -> None:
    _, config = _load_foreach_fake(tmp_path, finalize_exit=0)
    run = _ledger(config, tmp_path)

    result = RunRunner(config, run).execute(to_stage="author")

    assert result.succeeded == ("generate", "author")
    author = run.stage("author")
    output = run.stage_output_dir("author")
    assert (output / "report" / "index.txt").read_text() == "A,B,C"
    finalize = _finalize_record(author)
    assert finalize["exit_code"] == 0
    assert finalize["argv"][-3:] == [
        str(output),
        str(run.stage_output_dir("generate") / "scenarios"),
        "0",
    ]
    log = Path(finalize["log_path"])
    assert log == run.stage_dir("author") / "finalize.log"
    assert log.read_text().strip() == "finalized 3"
    assert [item["id"] for item in author.items] == ["A", "B", "C"]
    assert author.output_digest == output_digest(output)


def test_foreach_finalize_runs_after_a_failed_item_and_keeps_its_failure(
    tmp_path: Path,
) -> None:
    _, config = _load_foreach_fake(tmp_path, failing_item="B", finalize_exit=0)
    run = _ledger(config, tmp_path)

    result = RunRunner(config, run).execute(to_stage="author")

    assert result.partial == ("author",)
    author = run.stage("author")
    assert (
        run.stage_output_dir("author") / "report" / "index.txt"
    ).read_text() == "A,C"
    assert _finalize_record(author)["exit_code"] == 0
    assert author.failure["kind"] == "item_failures"
    assert "finalize" not in author.failure
    assert author.failure_signature == {
        "kind": "item_failures",
        "failed_items": [{"id": "B", "exit_code": 7}],
    }


def test_a_finalize_command_that_names_gold_never_runs(
    tmp_path: Path,
) -> None:
    _, config = _load_foreach_fake(tmp_path, finalize_exit=0)
    path = tmp_path / "config" / "projects.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    author_stage = next(s for s in document["stages"] if s["id"] == "author")
    author_stage["foreach"]["finalize"].append(str(config.gold_dir))
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    config = load_config(path)
    run = _ledger(config, tmp_path)

    RunRunner(config, run).execute(to_stage="author")

    author = run.stage("author")
    assert author.status == "blocked"
    assert "gold" in author.failure["detail"]
    assert not (run.stage_output_dir("author") / "report").exists()
    assert not (run.stage_dir("author") / "finalize.log").exists()


def test_a_finalize_command_that_reaches_gold_blocks_before_the_first_item(
    tmp_path: Path,
) -> None:
    _, config = _load_foreach_fake(tmp_path, finalize_exit=0)
    path = tmp_path / "config" / "projects.yaml"
    document = yaml.safe_load(path.read_text(encoding="utf-8"))
    author_stage = next(s for s in document["stages"] if s["id"] == "author")
    author_stage["foreach"]["finalize"].append(str(config.gold_dir))
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    config = load_config(path)
    run = _ledger(config, tmp_path)

    planned = RunRunner(config, run).plan(to_stage="author")
    result = RunRunner(config, run).execute(to_stage="author")

    assert planned[-1].status == "blocked"
    assert planned[-1].failure["kind"] == "gold_leak"
    assert result.blocked == ("author",)
    author = run.stage("author")
    assert author.status == "blocked"
    assert author.failure["kind"] == "gold_leak"
    assert author.failure["detail"] == (
        "stage 'author' cannot access the configured gold directory"
    )
    assert not (run.stage_dir("author") / "items").exists()


def test_a_failed_finalize_leaves_the_stage_partial_with_its_items(
    tmp_path: Path,
) -> None:
    _, config = _load_foreach_fake(tmp_path, finalize_exit=5)
    run = _ledger(config, tmp_path)

    result = RunRunner(config, run).execute(to_stage="execute")

    assert result.partial == ("author",)
    assert result.succeeded == ("generate", "execute")
    author = run.stage("author")
    assert author.status == "partial"
    assert [item["exit_code"] for item in author.items] == [0, 0, 0]
    assert author.failure["kind"] == "finalize_failed"
    assert author.failure["exit_code"] == 5
    assert author.failure["log_path"] == str(run.stage_dir("author") / "finalize.log")
    assert author.failure_signature == {"kind": "finalize_failed", "exit_code": 5}
    assert _finalize_record(author)["exit_code"] == 5


def test_a_failed_finalize_after_failed_items_keeps_the_item_signature(
    tmp_path: Path,
) -> None:
    _, config = _load_foreach_fake(tmp_path, failing_item="B", finalize_exit=5)
    run = _ledger(config, tmp_path)

    RunRunner(config, run).execute(to_stage="author")

    author = run.stage("author")
    assert author.status == "partial"
    assert author.failure["kind"] == "item_failures"
    assert author.failure["failed_ids"] == ["B"]
    assert author.failure["finalize"] == {
        "exit_code": 5,
        "log_path": str(run.stage_dir("author") / "finalize.log"),
    }
    assert author.failure_signature == {
        "kind": "item_failures",
        "failed_items": [{"id": "B", "exit_code": 7}],
    }


def test_foreach_finalize_does_not_run_without_items(tmp_path: Path) -> None:
    _, config = _load_foreach_fake(
        tmp_path, item_names=(), feature_names=(), finalize_exit=0
    )
    run = _ledger(config, tmp_path)

    RunRunner(config, run).execute(to_stage="author")

    assert run.stage("author").failure["kind"] == "no_items"
    assert run.stage("author").subprocesses == []
    assert not (run.stage_output_dir("author") / "report").exists()


def test_an_interrupted_finalize_records_the_items_and_the_command(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    import signal

    from asago_orch.run import runner as runner_module

    _, config = _load_foreach_fake(tmp_path, finalize_exit=0)
    run = _ledger(config, tmp_path)
    real = runner_module.launch
    calls = {"count": 0}

    def faulty(*args: Any, **kwargs: Any) -> int:
        calls["count"] += 1
        if calls["count"] == 5:
            raise StageInterrupted(signal.SIGTERM)
        return real(*args, **kwargs)

    monkeypatch.setattr(runner_module, "launch", faulty)

    with pytest.raises(StageInterrupted):
        RunRunner(config, run).execute(to_stage="author")

    author = run.stage("author")
    assert author.status == "interrupted"
    assert [item["exit_code"] for item in author.items] == [0, 0, 0]
    finalize = _finalize_record(author)
    assert finalize["exit_code"] is None
    assert finalize["interrupted"] is True


def test_the_finalize_command_enters_the_stage_fingerprint(tmp_path: Path) -> None:
    _, config = _load_foreach_fake(tmp_path, finalize_exit=0)
    runner = RunRunner(config, _ledger(config, tmp_path))
    finalized = config.stage("author")
    assert finalized.foreach is not None
    plain = replace(finalized, foreach=replace(finalized.foreach, finalize=()))
    other = replace(
        finalized,
        foreach=replace(finalized.foreach, finalize=(*finalized.foreach.finalize, "x")),
    )

    fingerprints = {
        runner._stage_fingerprint(stage, []) for stage in (plain, finalized, other)
    }

    assert len(fingerprints) == 3
