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
from profiles_fixture import with_profiles, write_profiles
from stage_doubles import FunctionStage
from test_discover import _config
from test_execute import TARGET
from test_reuse_target import ScoredPipeline, _refuse, _saved

from asago_orch.config import ConfigError, load_config
from asago_orch.run.discover import make_discover_runner
from asago_orch.run.record import recorded_declarations
from asago_orch.run.reuse_policy import (
    check_reuse_carrier_marking,
    check_reuse_declarations,
)

APPLIED_MARKING = {"source": "runtime_spec", "status": "applied"}


def _fingerprint_inputs(config, key: str = "demo") -> dict:
    runner = make_discover_runner(config, config.use_case(key))
    return runner.fingerprint_inputs(config.stage("discover"))


def _edit(path: Path, text: str) -> None:
    path.write_text(path.read_text(encoding="utf-8") + text, encoding="utf-8")


class DiscoverReusePipeline(ScoredPipeline):
    """The scored pipeline with a stand-in discover stage before author.

    The stand-in writes ``marking`` as its ``carrier-marking.json``, the
    evidence real discover leaves of an applied marking, or nothing when it is
    None, as discover did before it marked carriers.
    """

    def __init__(
        self, tmp_path: Path, *, marking: dict | None = APPLIED_MARKING
    ) -> None:
        super().__init__(tmp_path)
        self.marking = marking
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
        registry["discover"] = FunctionStage(
            self._discover, plan=lambda _stage, _ledger: ()
        )
        return registry

    def _discover(self, stage, ledger) -> None:
        if self.marking is not None:
            path = ledger.stage_output_dir(stage.id) / "carrier-marking.json"
            path.write_text(json.dumps(self.marking), encoding="utf-8")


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


def test_the_shipped_targets_fingerprint_the_target_checkout_s_files(
    tmp_path: Path,
) -> None:
    config = with_profiles(load_config(), write_profiles(tmp_path / "producer"))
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
    for source_digests in ({"tools-list.json": "b"}, None):
        check_reuse_declarations(
            run_digests={"tools-list.json": "a"},
            source_digests=source_digests,
            source_id="src",
            reused=["generate"],
            readers=frozenset({"discover"}),
        )


def test_a_source_that_recorded_no_declarations_is_refused_for_a_reader() -> None:
    with pytest.raises(
        ConfigError,
        match=(
            "cannot reuse run 'src': it records no declaration digests, so its "
            "discover output may predate carrier marking; run discover again"
        ),
    ):
        check_reuse_declarations(
            run_digests={"tools-list.json": "a"},
            source_digests=None,
            source_id="src",
            reused=["discover"],
            readers=frozenset({"discover"}),
        )


def test_a_run_without_a_use_case_does_not_check_declarations() -> None:
    check_reuse_declarations(
        run_digests=None,
        source_digests=None,
        source_id="src",
        reused=["discover"],
        readers=frozenset({"discover"}),
    )


def test_a_reuse_refuses_a_source_that_recorded_no_declarations(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline = _saved(DiscoverReusePipeline(tmp_path), monkeypatch)
    document = pipeline.document("src")
    # A record from before the key, whose target kept no declaration copies.
    target = document["target"]
    del target["declarations"]
    target["files"] = {
        name: entry
        for name, entry in target["files"].items()
        if Path(name).name not in {"tools-list.json", "runtime-spec.yaml"}
    }
    (pipeline.runs / "src" / "run.json").write_text(json.dumps(document), "utf-8")
    assert recorded_declarations(document) is None

    _refuse(
        pipeline,
        "cannot reuse run 'src': it records no declaration digests, so its "
        r"discover output may predate carrier marking; run discover again: start "
        r"the run from discover \(--from discover\) or without --reuse",
        "--from",
        "author",
        "--reuse",
        "src",
        use_case=TARGET,
    )


@pytest.mark.parametrize(
    ("marking", "reason"),
    [
        (None, "its discover output has no carrier-marking.json"),
        (
            {"status": "no_manifest_entry"},
            "its carrier-marking.json status is 'no_manifest_entry', not 'applied'",
        ),
        ([], "its carrier-marking.json status is None, not 'applied'"),
    ],
    ids=["before-marking", "unmarked", "malformed"],
)
def test_a_reuse_refuses_a_discover_output_published_without_marking(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    marking: dict | list | None,
    reason: str,
) -> None:
    # The source records this run's declaration digests, as a run that copied
    # its discover output from one made before carrier marking does.
    pipeline = _saved(DiscoverReusePipeline(tmp_path, marking=marking), monkeypatch)

    _refuse(
        pipeline,
        f"cannot reuse run 'src': {reason}, so its target profile was published "
        "without carrier marking; run discover again",
        "--from",
        "author",
        "--reuse",
        "src",
        use_case=TARGET,
    )


def test_a_reuse_of_a_marked_discover_output_is_allowed(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    pipeline = _saved(DiscoverReusePipeline(tmp_path), monkeypatch)

    assert (
        pipeline.run_for(TARGET, "resumed", "--from", "author", "--reuse", "src") == 0
    )
    copied = pipeline.runs / "resumed" / "stages" / "discover" / "output"
    assert json.loads((copied / "carrier-marking.json").read_text("utf-8")) == (
        APPLIED_MARKING
    )


def _check_marking(root: Path, **changes) -> None:
    arguments = {
        "source_root": root,
        "source": {"stages": {"discover": {}}},
        "source_id": "src",
        "reused": ["discover"],
        "readers": frozenset({"discover"}),
        "run_use_case": TARGET,
        **changes,
    }
    check_reuse_carrier_marking(**arguments)


def test_only_a_copied_discover_output_is_checked_for_marking(tmp_path: Path) -> None:
    # No evidence lies under tmp_path, so each call passes only by its skip.
    _check_marking(tmp_path, reused=["generate"])
    _check_marking(tmp_path, readers=frozenset({"generate"}))
    _check_marking(tmp_path, source={"stages": {}})
    _check_marking(tmp_path, source_id=None)
    _check_marking(tmp_path, run_use_case=None)
    with pytest.raises(ConfigError, match="has no carrier-marking.json"):
        _check_marking(tmp_path)


def test_an_unreadable_marking_record_is_refused(tmp_path: Path) -> None:
    output = tmp_path / "stages" / "discover" / "output"
    output.mkdir(parents=True)
    (output / "carrier-marking.json").write_text("{", encoding="utf-8")

    with pytest.raises(
        ConfigError, match=r"its carrier-marking.json is unreadable \(JSONDecodeError\)"
    ):
        _check_marking(tmp_path)
