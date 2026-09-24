"""Tests for the four-stage run pipeline and immutable stage records."""

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest
import yaml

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
from asago_orch.run.runner import _with_interpreter_bin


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


def _ledger(config, tmp_path: Path, *, run_id: str | None = None) -> RunRecord:
    return RunRecord.create(
        tmp_path / "runs",
        pins=capture_pins(config),
        config_digest=sha256_file(config.source),
        stage_ids=[stage.id for stage in config.stages],
        run_id=run_id,
    )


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
        "tree_sha256": source.stage("generate").output_digest["tree_sha256"],
    }
    assert (
        resumed.stage_output_dir("generate") / "generated.txt"
    ).read_text() == "generated"
    assert resumed.outcome == "succeeded"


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


def test_missing_hub_runner_is_recorded_as_not_implemented(tmp_path: Path) -> None:
    root = tmp_path / "repo"
    root.mkdir()
    document = _document(root)
    document["stages"] = [
        {"id": "execute", "owner": "orch", "mode": "in_process", "argv": []}
    ]
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    config = load_config(path)
    run = _ledger(config, tmp_path)

    result = RunRunner(config, run).execute()

    assert result.blocked == ("execute",)
    assert run.stage("execute").failure["kind"] == "missing_runner"
    assert run.stage("execute").failure["detail"] == (
        "hub stage 'execute' is not implemented yet"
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
