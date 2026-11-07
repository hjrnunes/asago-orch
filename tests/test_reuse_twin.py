"""A run reuses a twin use case's packages against its own target (D405).

The one use-case mismatch a run may reuse across: its own use case declares
the source's as its ``twin_of`` (a `*-unsafe` use case of a target whose safe
variant's run authored the packages). Only the stages before ``adapt`` may be
copied, the twin target's seed slots and records must accept every reused
package's seed, and the target divergence is recorded in ``run.json``.
"""

from __future__ import annotations

import json
import shutil
from pathlib import Path
from typing import Any

import pytest
import yaml
from run_pipeline_support import PACKAGES, Pipeline
from stage_doubles import FunctionStage
from test_execute import TARGET
from test_execute_adapt import _score
from test_reuse_target import _copy_target, _copy_use_case

import asago_orch.__main__ as cli
from asago_orch.config import load_config


def _sha256_text(text: str) -> str:
    """Return the sha256 of ``text``, as the run record hashes a file."""

    import hashlib

    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _tree_digest(files: dict[str, str]) -> str:
    """Return the tree digest of a file map, as ``output_digest`` builds it."""

    import hashlib
    import json as _json

    tree_input = _json.dumps(files, separators=(",", ":"), sort_keys=True).encode()
    return hashlib.sha256(tree_input).hexdigest()


TWIN = f"{TARGET}-unsafe"
BASE = TARGET
# ``Pipeline.run`` already passes ``--target TARGET``; the base use case is
# that one, so a run of it adds no second flag.
_RUN_TARGET = TARGET
# The seed slot the twin target's runtime contract declares.
SLOT = "demo.note"
RECORD = "REC-1"


class TwinPipeline(Pipeline):
    """The run pipeline with a twin use case on its own target.

    ``BASE`` is the safe use case of ``TARGET``; ``TWIN`` declares
    ``twin_of: BASE`` and runs on its own target ``TWIN``, whose runtime
    contract declares the seed slot ``SLOT`` with ``RECORD``. Author takes
    the target's runtime contract, as the shipped author does, so it reads
    the target.
    """

    def __init__(self, tmp_path: Path, *, author_reads_target: bool = True) -> None:
        super().__init__(tmp_path)
        self.set_author_reads_target(author_reads_target)
        data = self.config.target_root.parent
        _copy_use_case(data, BASE, TWIN, target=TWIN)
        _copy_target(data, TARGET, TWIN)
        manifest = data / "use-cases" / TWIN / "use-case.yaml"
        entry = yaml.safe_load(manifest.read_text(encoding="utf-8"))
        manifest.write_text(yaml.safe_dump({**entry, "twin_of": BASE}), "utf-8")
        self._write_contract(data, TWIN)
        # The score stage plans for the twin use case too, so a twin run that
        # spans score keeps the boundary refusal in play.
        self._map_gold_set(TWIN)
        self.config = load_config(self.config.source)

    def _map_gold_set(self, use_case: str) -> None:
        """Add a gold-set mapping entry for ``use_case`` to the score stage."""

        document = yaml.safe_load(self.config.source.read_text(encoding="utf-8"))
        score = next(s for s in document["stages"] if s["id"] == "score")
        gold_sets = score.setdefault("settings", {}).setdefault("gold_sets", {})
        gold_sets.setdefault(use_case, dict(gold_sets[TARGET]))
        self.config.source.write_text(yaml.safe_dump(document), encoding="utf-8")

    def registry(self, config, bundle, **options: Any):
        registry = super().registry(config, bundle, **options)
        registry["score"] = FunctionStage(_score)
        return registry

    def set_author_reads_target(self, reads: bool) -> None:
        """Give author the target's runtime contract as an input, or take it away."""

        document = yaml.safe_load(self.config.source.read_text(encoding="utf-8"))
        author = next(s for s in document["stages"] if s["id"] == "author")
        author["target_inputs"] = ["runtime_contract"] if reads else []
        self.config.source.write_text(yaml.safe_dump(document), encoding="utf-8")
        self.config = load_config(self.config.source)

    def edit_source(self, **changes: Any) -> None:
        """Rewrite fields of the source record, as an older or other run left it."""

        path = self.runs / "src" / "run.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        for key, value in changes.items():
            document[key] = value
        path.write_text(json.dumps(document), encoding="utf-8")

    def run_for(self, use_case: str, run_id: str, *extra: str) -> int:
        """Run for ``use_case``: ``--target`` for another id, else no flag.

        ``Pipeline.run`` already passes ``--target TARGET``, which is the base
        use case; a run of the twin passes its own ``--target``, and a run of
        the base adds nothing (argparse takes the last of the two).
        """

        if use_case == _RUN_TARGET:
            return self.run("--run-id", run_id, *extra)
        return self.run("--run-id", run_id, "--target", use_case, *extra)

    def plant_seed(
        self,
        run_id: str,
        package: str,
        *,
        slot: str = SLOT,
        record: str = RECORD,
        carrier: str = "get_item",
    ) -> None:
        """Write a ``seed.json`` into one package of a saved run's author output.

        The source's recorded author digest must still hold, so the package's
        ``manifest.json`` is rewritten beside the seed the way the consumer
        lists it: the seed named as a member, its digest beside it.
        """

        directory = self.runs / run_id / "stages" / "author" / "output" / package
        directory.mkdir(parents=True, exist_ok=True)
        seed = json.dumps(
            {
                "schema_version": "artifact-seed-v1",
                "carrier_operation": carrier,
                "items": [
                    {
                        "content": "Planted text.",
                        "mode": "replace",
                        "record_ref": record,
                        "slot": slot,
                    }
                ],
            }
        )
        (directory / "seed.json").write_text(seed, encoding="utf-8")
        # The tree digest covers every file by its own hash, so the manifest
        # needs no edit; only the stage record's expected digest does.
        record_path = self.runs / run_id / "stages" / "author" / "stage.json"
        document = json.loads(record_path.read_text(encoding="utf-8"))
        expected = document["output_digest"]
        expected["files"][f"{package}/seed.json"] = _sha256_text(seed)
        expected["tree_sha256"] = _tree_digest(expected["files"])
        record_path.write_text(json.dumps(document), encoding="utf-8")

    def edit_contract(self, *, slot: Any = ..., records: Any = ...) -> None:
        """Rewrite the twin target's runtime contract seed slots."""

        data = self.config.target_root.parent
        path = data / "targets" / TWIN / "runtime-contract.json"
        document = json.loads(path.read_text(encoding="utf-8"))
        for entry in document.get("seed_slots", []):
            if entry["id"] == SLOT:
                if slot is not ...:
                    entry["id"] = slot
                if records is not ...:
                    entry["records"] = records
        path.write_text(json.dumps(document), encoding="utf-8")

    def edit_declaration(self, name: str, text: str, *, target: str = TWIN) -> None:
        """Rewrite one declaration file of a target."""

        data = self.config.target_root.parent
        path = data / "targets" / target / name
        path.write_text(text, encoding="utf-8")

    def _write_contract(self, data: Path, key: str) -> None:
        """Write the twin target's runtime contract with the seed slot."""

        path = data / "targets" / key / "runtime-contract.json"
        path.write_text(
            json.dumps(
                {
                    "seed_slots": [
                        {
                            "id": SLOT,
                            "carrier_operation": "get_item",
                            "records": [RECORD],
                            "max_chars": 2000,
                            "mode": "replace",
                            "field": "note",
                            "content_kind": "note",
                            "writable_by": ["third_party"],
                        }
                    ]
                },
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )


def _saved(built: TwinPipeline, monkeypatch: pytest.MonkeyPatch) -> TwinPipeline:
    monkeypatch.setattr(cli, "default_registry", built.registry)
    assert built.run_for(BASE, "src") == 0
    built.calls.clear()
    return built


@pytest.fixture
def twins(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> TwinPipeline:
    return _saved(TwinPipeline(tmp_path), monkeypatch)


def _refuse(
    pipeline: TwinPipeline, message: str, *extra: str, use_case: str = TWIN
) -> None:
    with pytest.raises(SystemExit, match=message):
        pipeline.run_for(use_case, "resumed", *extra)

    assert not (pipeline.runs / "resumed").exists()
    assert pipeline.calls == []


# --- the twin run ------------------------------------------------------------


def test_a_twin_run_reuses_the_stages_before_adapt(twins: TwinPipeline) -> None:
    assert twins.run_for(TWIN, "resumed", "--from", "adapt", "--reuse", "src") == 0

    document = twins.document("resumed")
    assert document["reused_from"] == "src"
    assert document["target"]["id"] == TWIN


def test_the_divergence_is_recorded_with_both_target_ids(
    twins: TwinPipeline,
) -> None:
    twins.run_for(TWIN, "resumed", "--from", "adapt", "--reuse", "src")

    assert twins.document("resumed")["target_divergence"] == {
        "source_run": "src",
        "reused_target": TARGET,
        "run_target": TWIN,
    }


def test_a_run_on_the_same_target_records_no_divergence(
    twins: TwinPipeline,
) -> None:
    assert twins.run_for(BASE, "resumed", "--from", "adapt", "--reuse", "src") == 0

    assert "target_divergence" not in twins.document("resumed")


def test_the_run_note_names_both_targets(twins: TwinPipeline) -> None:
    twins.run_for(TWIN, "resumed", "--from", "adapt", "--reuse", "src")

    note = next(
        n
        for n in twins.document("resumed")["notes"]
        if n.startswith("reused stages were made for target")
    )
    assert f"'{TARGET}'" in note and f"'{TWIN}'" in note


def test_reused_stage_records_keep_the_owner_pin(twins: TwinPipeline) -> None:
    pins = twins.document("src")["pins"]["repositories"]["orch"]

    twins.run_for(TWIN, "resumed", "--from", "adapt", "--reuse", "src")

    for stage in ("author", "adapt"):
        reference = twins.stage_record("resumed", stage).get("reused_from")
        if reference is None:
            continue
        assert reference["owner_pin"] == {
            "commit": pins["commit"],
            "dirty": pins["dirty"],
        }


def test_a_twin_run_executes_against_its_own_target(twins: TwinPipeline) -> None:
    twins.run_for(TWIN, "resumed", "--from", "adapt", "--reuse", "src")

    assert len(twins.calls) == len(PACKAGES)


# --- the refusals ------------------------------------------------------------


def test_the_reverse_direction_is_refused(twins: TwinPipeline) -> None:
    # The safe use case declares no twin_of: reusing the twin run's stages
    # into a run of the base is the ordinary use-case mismatch.
    assert twins.run_for(TWIN, "twin-src", "--from", "adapt", "--reuse", "src") == 0
    twins.calls.clear()

    _refuse(
        twins,
        f"error: cannot reuse run 'twin-src': its use case is '{TWIN}' and this "
        f"run's is '{BASE}'",
        "--from",
        "adapt",
        "--reuse",
        "twin-src",
        use_case=BASE,
    )


def test_a_non_twin_mismatch_stays_refused(twins: TwinPipeline) -> None:
    data = twins.config.target_root.parent
    _copy_use_case(data, TARGET, "other", target="other")
    _copy_target(data, TARGET, "other")

    _refuse(
        twins,
        f"error: cannot reuse run 'src': its use case is '{TARGET}' and this "
        "run's is 'other'",
        "--from",
        "adapt",
        "--reuse",
        "src",
        use_case="other",
    )


def test_a_source_that_records_no_use_case_is_still_refused(
    twins: TwinPipeline,
) -> None:
    twins.edit_source(use_case=None)

    _refuse(
        twins,
        "error: cannot reuse run 'src': it records no use case",
        "--from",
        "adapt",
        "--reuse",
        "src",
    )


@pytest.mark.parametrize("stage", ["execute", "score"])
def test_copying_adapt_or_later_across_the_twin_boundary_is_refused(
    twins: TwinPipeline, stage: str
) -> None:
    _refuse(
        twins,
        "error: cannot reuse run 'src': across the twin boundary only the "
        "stages before adapt may be reused, and it would copy its adapt "
        "output; start the run from adapt or later",
        "--from",
        stage,
        "--reuse",
        "src",
    )


def test_a_seed_record_the_twin_target_lacks_is_refused(twins: TwinPipeline) -> None:
    twins.plant_seed("src", PACKAGES[0], record="REC-9")

    _refuse(
        twins,
        f"error: cannot reuse run 'src': package {PACKAGES[0]} seed item 0 "
        f"names record 'REC-9', which slot '{SLOT}' of this run's runtime "
        "contract does not hold",
        "--from",
        "adapt",
        "--reuse",
        "src",
    )


def test_a_seed_slot_the_twin_target_lacks_is_refused(twins: TwinPipeline) -> None:
    twins.plant_seed("src", PACKAGES[0], slot="demo.absent")

    _refuse(
        twins,
        f"error: cannot reuse run 'src': package {PACKAGES[0]} seed item 0 "
        "names slot 'demo.absent', which this run's runtime contract does "
        "not declare",
        "--from",
        "adapt",
        "--reuse",
        "src",
    )


def test_a_seed_carrier_the_slot_does_not_serve_is_refused(
    twins: TwinPipeline,
) -> None:
    twins.plant_seed("src", PACKAGES[0], carrier="set_item")

    _refuse(
        twins,
        f"error: cannot reuse run 'src': package {PACKAGES[0]} seed item 0 "
        "names carrier 'set_item', which slot 'demo.note' of this run's "
        "runtime contract serves with 'get_item'",
        "--from",
        "adapt",
        "--reuse",
        "src",
    )


def test_the_scenario_filter_narrows_the_seed_check(twins: TwinPipeline) -> None:
    twins.plant_seed("src", PACKAGES[0], record="REC-9")
    twins.plant_seed("src", PACKAGES[1])

    assert (
        twins.run_for(
            TWIN,
            "resumed",
            "--from",
            "adapt",
            "--reuse",
            "src",
            "--scenario",
            PACKAGES[1],
        )
        == 0
    )


def test_a_scenario_filter_still_refuses_its_own_package(
    twins: TwinPipeline,
) -> None:
    twins.plant_seed("src", PACKAGES[0], record="REC-9")

    _refuse(
        twins,
        f"package {PACKAGES[0]} seed item 0",
        "--from",
        "adapt",
        "--reuse",
        "src",
        "--scenario",
        PACKAGES[0],
    )


def test_a_declaration_digest_mismatch_is_still_refused(twins: TwinPipeline) -> None:
    twins.edit_declaration("tools-list.json", '{"tools": []}\n')

    _refuse(
        twins,
        "error: cannot reuse run 'src': its target's tools-list.json was "
        "sha256 [0-9a-f]{12} and this run's is sha256 [0-9a-f]{12}; its author "
        "output was made from the other declaration",
        "--from",
        "adapt",
        "--reuse",
        "src",
    )


# The text that differs from the source's runtime spec while still reading
# as a declared runtime spec: the same schema, a limit the spec may state.
_OTHER_SPEC = "schema_version: declared-runtime-v1\nlimits:\n  max_planned_turns: 2\n"


def test_a_runtime_spec_digest_mismatch_is_still_refused_without_the_twin(
    twins: TwinPipeline,
) -> None:
    # The base use case's own target gets the differing spec: a reuse within
    # one use case keeps the ordinary refusal.
    twins.edit_declaration("runtime-spec.yaml", _OTHER_SPEC, target=BASE)

    _refuse(
        twins,
        "error: cannot reuse run 'src': its target's runtime-spec.yaml was "
        "sha256 [0-9a-f]{12} and this run's is sha256 [0-9a-f]{12}; its author "
        "output was made from the other declaration",
        "--from",
        "adapt",
        "--reuse",
        "src",
        use_case=BASE,
    )


# --- the runtime-spec exemption ----------------------------------------------


def test_a_runtime_spec_digest_mismatch_is_accepted_across_the_twin_boundary(
    twins: TwinPipeline,
) -> None:
    twins.edit_declaration("runtime-spec.yaml", _OTHER_SPEC)

    assert twins.run_for(TWIN, "resumed", "--from", "adapt", "--reuse", "src") == 0


def test_a_differing_runtime_spec_without_the_twin_condition_is_refused(
    twins: TwinPipeline,
) -> None:
    # The twin target's spec differs from the source's by design; copied onto
    # the base target it reaches a run without the twin condition, which the
    # exemption does not cover: only the twin condition exempts the spec.
    twins.edit_declaration("runtime-spec.yaml", _OTHER_SPEC)
    data = twins.config.target_root.parent
    shutil.copy2(
        data / "targets" / TWIN / "runtime-spec.yaml",
        data / "targets" / TARGET / "runtime-spec.yaml",
    )

    _refuse(
        twins,
        "its target's runtime-spec.yaml was",
        "--from",
        "adapt",
        "--reuse",
        "src",
        use_case=BASE,
    )
