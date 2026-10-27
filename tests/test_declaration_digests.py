"""A target's declaration files are hashed by discover and in the run record.

The tools list and runtime spec describe what discover scans and which tools
carry seed slots. They may live in the target checkout, outside every input a
stage records, so discover's fingerprint and ``run.json`` name their digests,
and a reuse of a stage that read the target refuses a source made from other
declaration files.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
import yaml
from stage_doubles import FunctionStage
from test_discover import _config
from test_execute import TARGET
from test_reuse_target import ScoredPipeline, _refuse, _saved

from asago_orch.config import load_config
from asago_orch.run.discover import make_discover_runner
from asago_orch.run.record import recorded_declarations
from asago_orch.run.reuse_policy import check_reuse_declarations


def _fingerprint_inputs(config, key: str = "demo") -> dict:
    runner = make_discover_runner(config, config.use_case(key))
    return runner.fingerprint_inputs(config.stage("discover"))


def _edit(path: Path, text: str) -> None:
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")


class DiscoverReusePipeline(ScoredPipeline):
    """The scored pipeline with a stand-in discover stage before author."""

    def __init__(self, tmp_path: Path) -> None:
        super().__init__(tmp_path)
        document = yaml.safe_load(self.config.source.read_text(encoding="utf-8"))
        document["stages"].insert(
            0,
            {
                "id": "discover",
                "owner": "orch",
                "mode": "in_process",
                "target_inputs": ["use_case"],
            },
        )
        self.config.source.write_text(yaml.safe_dump(document), encoding="utf-8")
        self.config = load_config(self.config.source)

    def registry(self, config, bundle, **options):
        registry = super().registry(config, bundle, **options)
        registry["discover"] = FunctionStage(plan=lambda _stage, _ledger: ())
        return registry


# --- discover's fingerprint -----------------------------------------------


def test_discover_fingerprints_each_declaration_file_of_a_live_target(
    tmp_path: Path,
) -> None:
    config = _config(tmp_path)
    target = config.use_case("demo").target

    inputs = _fingerprint_inputs(config)

    assert inputs["declarations"] == target.declaration_digests()
    assert sorted(inputs["declarations"]) == ["runtime-spec.yaml", "tools-list.json"]


@pytest.mark.parametrize("name", ["tools-list.json", "runtime-spec.yaml"])
def test_a_changed_declaration_file_changes_discover_s_fingerprint(
    tmp_path: Path, name: str
) -> None:
    config = _config(tmp_path)
    before = _fingerprint_inputs(config)

    _edit(tmp_path / "data" / "targets" / "demo" / name, "\n")

    after = _fingerprint_inputs(config)
    assert after["declarations"][name] != before["declarations"][name]
    assert after != before


def test_the_shipped_targets_fingerprint_the_target_checkout_s_files() -> None:
    config = load_config()
    target = config.target("klarna")
    use_case = config.use_case("klarna")

    inputs = make_discover_runner(config, use_case).fingerprint_inputs(
        config.stage("discover")
    )

    assert target.declaration_files[0].is_relative_to(
        config.repository("target").path.resolve()
    )
    assert inputs["declarations"] == target.discover_digests()
    facts = target.declaration_files[0].with_name("value-facts.json")
    assert ("value-facts.json" in inputs["declarations"]) == facts.is_file()


# --- the run record -------------------------------------------------------


def test_the_run_record_names_the_declaration_files_and_their_digests(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline = _saved(ScoredPipeline(tmp_path), monkeypatch)
    target = pipeline.config.use_case(TARGET).target

    declarations = pipeline.document("src")["target"]["declarations"]

    assert declarations["repository"] is None
    assert {
        name: entry["sha256"] for name, entry in declarations["files"].items()
    } == target.declaration_digests()
    assert all(entry["size"] > 0 for entry in declarations["files"].values())
    assert recorded_declarations(pipeline.document("src")) == (
        target.declaration_digests()
    )


def test_a_record_from_before_the_key_reads_the_files_beside_the_target() -> None:
    document = {
        "target": {
            "id": "klarna",
            "files": {
                "klarna/target.yaml": {"sha256": "t" * 64},
                "klarna/tools-list.json": {"sha256": "a" * 64},
                "klarna/runtime-spec.yaml": {"sha256": "b" * 64},
            },
        }
    }

    assert recorded_declarations(document) == {
        "tools-list.json": "a" * 64,
        "runtime-spec.yaml": "b" * 64,
    }
    assert recorded_declarations({"target": {"id": "x", "files": {}}}) is None
    assert recorded_declarations({}) is None


# --- reuse ----------------------------------------------------------------


@pytest.mark.parametrize("name", ["tools-list.json", "runtime-spec.yaml"])
def test_a_reuse_refuses_output_made_from_another_declaration_file(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, name: str
) -> None:
    pipeline = _saved(DiscoverReusePipeline(tmp_path), monkeypatch)
    _edit(pipeline.config.target_root / TARGET / name, "\n")

    _refuse(
        pipeline,
        f"cannot reuse run 'src': its target's {name} was sha256 [0-9a-f]{{12}} "
        r"and this run's is sha256 [0-9a-f]{12}; its discover output was made from "
        "the other declaration",
        "--from",
        "author",
        "--reuse",
        "src",
        use_case=TARGET,
    )


def test_a_reuse_from_the_same_declaration_files_is_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline = _saved(ScoredPipeline(tmp_path), monkeypatch)

    assert (
        pipeline.run_for(TARGET, "resumed", "--from", "execute", "--reuse", "src") == 0
    )


def test_a_legacy_record_s_declaration_copies_are_compared_too(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline = _saved(ScoredPipeline(tmp_path), monkeypatch)
    document = pipeline.document("src")
    target = document["target"]
    files = {
        f"{TARGET}/{name}": entry
        for name, entry in target["declarations"]["files"].items()
    }
    files[f"{TARGET}/tools-list.json"] = {"sha256": "0" * 64, "size": 1}
    del target["declarations"]
    target["files"] = {**target["files"], **files}
    (pipeline.runs / "src" / "run.json").write_text(json.dumps(document), "utf-8")

    _refuse(
        pipeline,
        "its target's tools-list.json was sha256 000000000000",
        "--from",
        "execute",
        "--reuse",
        "src",
        use_case=TARGET,
    )


def test_only_a_copied_target_reader_is_checked() -> None:
    check_reuse_declarations(
        run_digests={"tools-list.json": "a"},
        source_digests={"tools-list.json": "b"},
        source_id="src",
        reused=["generate"],
        readers=frozenset({"discover"}),
    )
    check_reuse_declarations(
        run_digests={"tools-list.json": "a"},
        source_digests=None,
        source_id="src",
        reused=["discover"],
        readers=frozenset({"discover"}),
    )
