"""Tests for the run's pinned inputs: the files stage commands name by placeholder.

The stages are fake commands that record their command line and the bytes of
the files it names. An author item can edit the checkout after it read its
inputs, as a merge would while the stage runs, so the items after it show
whether the change reached them.
"""

from __future__ import annotations

import json
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from config_keys import CONFIG_KEYS
from run_record_builder import create_run_record
from use_case_fixtures import RUNTIME_CONTRACT_FILE, write_use_case_with_target

from asago_orch.__main__ import _target_document, _use_case_document
from asago_orch.config import file_reference, load_config
from asago_orch.pins import sha256_file
from asago_orch.run import RunRecordError, RunRunner, read_run
from asago_orch.run import runner as runner_module
from asago_orch.run.inputs import (
    CHECK,
    COPY,
    INPUT_CHANGED,
    PROFILES_DIGEST,
    TREE_DIGEST,
    stage_references,
)

PYTHON = sys.executable
USE_CASE = "demo"
CONTRACT = "{target:runtime_contract}"
PROFILES = "{repo:producer}/config/model-profiles.yaml"
OBSERVATION = "{repo:producer}/data/contracts/observation-contract-v1.yaml"
TARGET_INPUTS = (
    "{target:use_case}",
    "{target:risk_extraction}",
    "{target:sssom}",
    "{target:qualification_facts}",
)

# Records every argument and the text of each one that names a file
# (an ``@`` prefix included), then writes three scenario pairs.
_GENERATE = (
    "import json, sys; from pathlib import Path\n"
    "out = Path(sys.argv[1])\n"
    "def text(value):\n"
    "    path = Path(value.removeprefix('@'))\n"
    "    return path.read_text() if path.is_file() else None\n"
    "(out / 'argv.json').write_text(json.dumps("
    "{'argv': sys.argv[1:], 'read': {a: text(a) for a in sys.argv[2:]}}))\n"
    "scenarios = out / 'scenarios'\n"
    "scenarios.mkdir()\n"
    "for name in ('A', 'B', 'C'):\n"
    "    (scenarios / (name + '.yaml')).write_text(name)\n"
    "    (scenarios / (name + '.feature')).write_text('Feature: ' + name)\n"
)

# Records the item's arguments and the contract it read; then applies the
# edits ``edits.json`` lists for the item, as a checkout change would.
_AUTHOR = (
    "import json, sys; from pathlib import Path\n"
    "item, out, contract = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[4])\n"
    "(out / (item.stem + '.json')).write_text(json.dumps("
    "{'argv': sys.argv[1:], 'contract': contract.read_text()}))\n"
    "edits = Path(EDITS)\n"
    "plan = json.loads(edits.read_text()) if edits.is_file() else dict()\n"
    "for path, text in plan.get(item.stem, []):\n"
    "    Path(path).write_text(text)\n"
)

_FINALIZE = (
    "import json, sys; from pathlib import Path\n"
    "out, contract = Path(sys.argv[1]), Path(sys.argv[2])\n"
    "(out / 'finalize.json').write_text(json.dumps("
    "{'argv': sys.argv[1:], 'contract': contract.read_text()}))\n"
)


def _write_producer(root: Path) -> Path:
    producer = root / "producer"
    profiles = producer / "config" / "model-profiles.yaml"
    profiles.parent.mkdir(parents=True)
    profiles.write_text(
        yaml.safe_dump(
            {
                "gemma4-oc": {
                    "base_url": "http://m.invalid",
                    "model": "m",
                    "api_key": "k1",
                }
            }
        ),
        encoding="utf-8",
    )
    observation = producer / "data" / "contracts" / "observation-contract-v1.yaml"
    observation.parent.mkdir(parents=True)
    observation.write_text("observation: v1\n", encoding="utf-8")
    return producer


def _document(root: Path, edits: Path, *, extra_author: tuple[str, ...] = ()) -> dict:
    producer = _write_producer(root)
    repositories = {"producer": producer}
    for key in ("consumer", "target", "orch"):
        repositories[key] = root / key
        repositories[key].mkdir()
    return {
        "version": 1,
        "python_floor": ">=3.11",
        **CONFIG_KEYS,
        "gold_dir": "data/gold",
        "targets": {"root": "data/targets"},
        "use_cases": {"root": "data/use-cases"},
        "repositories": {
            key: {"package": key, "path": str(path), "interpreter": PYTHON}
            for key, path in repositories.items()
        },
        "stages": [
            {
                "id": "generate",
                "owner": "producer",
                "mode": "subprocess",
                "argv": [
                    PYTHON,
                    "-c",
                    _GENERATE,
                    "{output_dir}",
                    "@{target:use_case}",
                    *TARGET_INPUTS[1:],
                    OBSERVATION,
                    "--profiles-file",
                    PROFILES,
                ],
            },
            {
                "id": "author",
                "owner": "consumer",
                "mode": "subprocess",
                "reads": ["generate"],
                "foreach": {
                    "glob": "{input:generate}/scenarios/*.yaml",
                    "pair_suffix": ".feature",
                    "finalize": [PYTHON, "-c", _FINALIZE, "{output_dir}", CONTRACT],
                },
                "argv": [
                    PYTHON,
                    "-c",
                    _AUTHOR.replace("EDITS", repr(str(edits))),
                    "{item}",
                    "{output_dir}",
                    "--runtime-contract",
                    CONTRACT,
                    "--profiles-file",
                    PROFILES,
                    *extra_author,
                ],
            },
        ],
    }


def _load(tmp_path: Path, **options: Any):
    edits = tmp_path / "edits.json"
    write_use_case_with_target(tmp_path / "data", USE_CASE)
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(
        yaml.safe_dump(_document(tmp_path, edits, **options)), encoding="utf-8"
    )
    config = load_config(path)
    return config, config.use_case(USE_CASE), edits


def _new_run(config, use_case, tmp_path: Path, run_id: str, **options: Any):
    """Create a run with the target and use-case records ``asago-orch run`` writes."""

    return create_run_record(
        config,
        tmp_path / "runs",
        run_id,
        target=_target_document(use_case),
        use_case=_use_case_document(use_case),
        **options,
    )


def _contract(use_case) -> Path:
    return use_case.target.inputs["runtime_contract"]


def _item(run, stem: str) -> dict[str, Any]:
    output = run.stage_output_dir("author") / f"{stem}.json"
    return json.loads(output.read_text(encoding="utf-8"))


def _value(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]


def test_a_reference_is_the_placeholder_and_the_rest_of_the_argument() -> None:
    assert file_reference("@{target:use_case}") == ("@", "{target:use_case}")
    assert file_reference(PROFILES) == ("", PROFILES)
    assert file_reference("--x={repo:producer}/a.yaml") == (
        "--x=",
        "{repo:producer}/a.yaml",
    )
    assert file_reference("{bin:producer}/tool") is None
    assert file_reference("{input:generate}/scenarios") is None
    # An item path names no single file.
    assert file_reference("{repo:producer}/{item_stem}.yaml") is None


def test_a_stage_names_its_references_and_its_profiles_files(tmp_path: Path) -> None:
    config, _, _ = _load(tmp_path)

    assert stage_references(config.stage("author"), ("--extra", "{target:sssom}")) == [
        (CONTRACT, False),
        (PROFILES, True),
        ("{target:sssom}", False),
        (CONTRACT, False),
    ]


def test_a_run_copies_each_file_input_and_every_command_names_the_copy(
    tmp_path: Path,
) -> None:
    config, use_case, _ = _load(tmp_path)
    run = _new_run(config, use_case, tmp_path, "pinned")

    result = RunRunner(config, run, use_case=use_case).execute()

    assert result.succeeded == ("generate", "author")
    document = read_run(run.path)
    pinned = document["pinned_inputs"]
    assert sorted(pinned) == sorted((*TARGET_INPUTS, CONTRACT, OBSERVATION, PROFILES))
    inputs = run.path / "inputs"
    assert pinned[CONTRACT] == {
        "rule": COPY,
        "source": str(_contract(use_case).resolve()),
        "copy": f"inputs/target/runtime_contract/{RUNTIME_CONTRACT_FILE}",
        "sha256": sha256_file(_contract(use_case)),
        "size": _contract(use_case).stat().st_size,
        "stages": ["author"],
    }
    assert pinned[OBSERVATION]["copy"] == (
        "inputs/repo/producer/data/contracts/observation-contract-v1.yaml"
    )
    assert pinned[PROFILES]["rule"] == CHECK
    assert pinned[PROFILES]["digest"] == PROFILES_DIGEST
    assert pinned[PROFILES]["stages"] == ["generate", "author"]
    assert "copy" not in pinned[PROFILES]
    # Credentials stay out of the run directory.
    assert not (inputs / "repo" / "producer" / "config").exists()

    # Every copy has the digest run.json records, there and for the file.
    recorded = {
        Path(record["root"], name).resolve(): entry["sha256"]
        for record in (document["target"], document["use_case"])
        for name, entry in record["files"].items()
    }
    copied = {
        reference: entry for reference, entry in pinned.items() if entry["rule"] == COPY
    }
    for reference, entry in copied.items():
        assert sha256_file(run.path / entry["copy"]) == entry["sha256"], reference
        # The observation contract lies in a checkout, outside both records.
        if reference != OBSERVATION:
            assert recorded[Path(entry["source"])] == entry["sha256"], reference
    assert sorted(copied) == sorted((*TARGET_INPUTS, CONTRACT, OBSERVATION))

    generated = json.loads(
        (run.stage_output_dir("generate") / "argv.json").read_text(encoding="utf-8")
    )
    argv = generated["argv"]
    assert f"@{inputs / 'target' / 'use_case' / 'use-case.txt'}" in argv
    assert str(inputs / "target" / "sssom" / "sssom.tsv") in argv
    assert str(inputs / "repo" / "producer" / OBSERVATION.split("}/")[1]) in argv
    assert _value(argv, "--profiles-file") == str(
        tmp_path / "producer" / "config" / "model-profiles.yaml"
    )
    assert generated["read"][f"@{inputs / 'target' / 'use_case' / 'use-case.txt'}"] == (
        use_case.file("use_case").read_text(encoding="utf-8")
    )

    copy = str(inputs / "target" / "runtime_contract" / RUNTIME_CONTRACT_FILE)
    for stem in ("A", "B", "C"):
        assert _value(_item(run, stem)["argv"], "--runtime-contract") == copy
    for item in run.stage("author").items:
        assert _value(item["argv"], "--runtime-contract") == copy
    finalize = run.stage("author").subprocesses[0]
    assert finalize["argv"][-1] == copy

    bundle = {
        entry["path"]: entry
        for entry in run.stage("author").inputs
        if entry.get("kind") == "target_bundle"
    }
    contract = bundle[str(_contract(use_case).resolve())]
    assert contract["copy"] == copy
    assert contract["sha256"] == pinned[CONTRACT]["sha256"]


def test_a_checkout_change_between_items_does_not_reach_later_items(
    tmp_path: Path,
) -> None:
    config, use_case, edits = _load(tmp_path)
    original = _contract(use_case).read_text(encoding="utf-8")
    edits.write_text(
        json.dumps({"A": [[str(_contract(use_case)), '{"merged": true}\n']]}),
        encoding="utf-8",
    )
    run = _new_run(config, use_case, tmp_path, "moved")

    result = RunRunner(config, run, use_case=use_case).execute()

    assert _contract(use_case).read_text(encoding="utf-8") == '{"merged": true}\n'
    assert result.succeeded == ("generate", "author")
    assert [_item(run, stem)["contract"] for stem in ("A", "B", "C")] == [original] * 3
    finalize = run.stage_output_dir("author") / "finalize.json"
    assert json.loads(finalize.read_text(encoding="utf-8"))["contract"] == original
    pinned = read_run(run.path)["pinned_inputs"][CONTRACT]
    assert sha256_file(run.path / pinned["copy"]) == pinned["sha256"]
    recorded = read_run(run.path)["target"]["files"]
    assert (
        recorded[f"{USE_CASE}/{RUNTIME_CONTRACT_FILE}"]["sha256"] == (pinned["sha256"])
    )


def test_a_profiles_change_while_a_stage_runs_fails_the_stage(tmp_path: Path) -> None:
    config, use_case, edits = _load(tmp_path)
    profiles = tmp_path / "producer" / "config" / "model-profiles.yaml"
    changed = yaml.safe_dump(
        {"gemma4-oc": {"base_url": "http://m.invalid", "model": "m2", "api_key": "k1"}}
    )
    edits.write_text(json.dumps({"A": [[str(profiles), changed]]}), encoding="utf-8")
    run = _new_run(config, use_case, tmp_path, "profiles")

    result = RunRunner(config, run, use_case=use_case).execute()

    assert result.failed == ("author",)
    failure = run.stage("author").failure
    assert failure["kind"] == INPUT_CHANGED
    assert PROFILES in failure["detail"]
    assert [item["reference"] for item in failure["changed_inputs"]] == [PROFILES]
    assert failure["changed_inputs"][0]["rule"] == CHECK
    assert run.stage("author").failure_signature["kind"] == INPUT_CHANGED
    assert PROFILES in run.stage_log_path("author").read_text(encoding="utf-8")


def test_a_rotated_key_is_not_a_profiles_change(tmp_path: Path) -> None:
    config, use_case, edits = _load(tmp_path)
    profiles = tmp_path / "producer" / "config" / "model-profiles.yaml"
    rotated = yaml.safe_dump(
        {"gemma4-oc": {"base_url": "http://m.invalid", "model": "m", "api_key": "k2"}}
    )
    edits.write_text(json.dumps({"A": [[str(profiles), rotated]]}), encoding="utf-8")
    run = _new_run(config, use_case, tmp_path, "rotated")

    result = RunRunner(config, run, use_case=use_case).execute()

    assert result.succeeded == ("generate", "author")


def test_a_directory_input_is_checked_when_the_stage_ends(tmp_path: Path) -> None:
    directory = "{repo:producer}/data/contracts"
    config, use_case, edits = _load(tmp_path, extra_author=("--contracts", directory))
    edited = tmp_path / "producer" / OBSERVATION.split("}/")[1]
    edits.write_text(json.dumps({"B": [[str(edited), "observation: v2\n"]]}))
    run = _new_run(config, use_case, tmp_path, "tree")

    result = RunRunner(config, run, use_case=use_case).execute()

    pinned = read_run(run.path)["pinned_inputs"]
    assert pinned[directory]["rule"] == CHECK
    assert pinned[directory]["digest"] == TREE_DIGEST
    assert result.failed == ("author",)
    changed = run.stage("author").failure["changed_inputs"]
    assert [item["reference"] for item in changed] == [directory]
    # Generate read its copy of the edited file before the change, so the
    # copy is unchanged and generate did not name the directory.
    assert run.stage("generate").status == "succeeded"


def test_a_copy_edited_while_a_stage_runs_fails_the_stage(tmp_path: Path) -> None:
    config, use_case, edits = _load(tmp_path)
    run = _new_run(config, use_case, tmp_path, "copy-edited")
    copy = run.path / "inputs" / "target" / "runtime_contract" / RUNTIME_CONTRACT_FILE
    edits.write_text(json.dumps({"A": [[str(copy), "edited copy\n"]]}))

    result = RunRunner(config, run, use_case=use_case).execute()

    assert result.failed == ("author",)
    changed = run.stage("author").failure["changed_inputs"]
    assert [(item["reference"], item["rule"]) for item in changed] == [(CONTRACT, COPY)]


def test_a_file_changed_after_the_run_recorded_it_refuses_the_run(
    tmp_path: Path,
) -> None:
    config, use_case, _ = _load(tmp_path)
    run = _new_run(config, use_case, tmp_path, "raced")
    _contract(use_case).write_text('{"merged": true}\n', encoding="utf-8")

    with pytest.raises(RunRecordError, match=r"\{target:runtime_contract\}.*changed"):
        RunRunner(config, run, use_case=use_case).execute()

    assert run.stage("generate").status == "not_attempted"
    document = read_run(run.path)
    assert document["outcome"] == "failed"
    assert document["notes"][-1].startswith("inputs not pinned: input {target:")


def test_a_plan_and_a_dry_run_pin_nothing(tmp_path: Path) -> None:
    config, use_case, _ = _load(tmp_path)
    planned_run = _new_run(config, use_case, tmp_path, "plan", persist=False)
    planned = RunRunner(config, planned_run, use_case=use_case).plan()
    assert str(_contract(use_case).resolve()) in planned[1].argv

    dry = _new_run(config, use_case, tmp_path, "dry")
    RunRunner(config, dry, use_case=use_case, dry_run=True).execute()

    assert "pinned_inputs" not in read_run(dry.path)
    assert not (dry.path / "inputs").exists()


def test_a_reused_run_pins_the_inputs_of_the_stages_it_runs(tmp_path: Path) -> None:
    config, use_case, _ = _load(tmp_path)
    source = _new_run(config, use_case, tmp_path, "source")
    RunRunner(config, source, use_case=use_case).execute()
    _contract(use_case).write_text('{"fixed": true}\n', encoding="utf-8")

    resumed = _new_run(config, use_case, tmp_path, "resumed", reused_from="source")
    result = RunRunner(config, resumed, use_case=use_case).execute(
        from_stage="author", reuse=source.path
    )

    assert result.reused == ("generate",)
    assert result.succeeded == ("author",)
    pinned = read_run(resumed.path)["pinned_inputs"]
    # Only the stages the run runs; the checkout as the run found it.
    assert sorted(pinned) == sorted((CONTRACT, PROFILES))
    assert pinned[CONTRACT]["stages"] == ["author"]
    assert _item(resumed, "A")["contract"] == '{"fixed": true}\n'
    assert _value(_item(resumed, "A")["argv"], "--runtime-contract") == str(
        resumed.path / pinned[CONTRACT]["copy"]
    )


def test_a_run_reuses_and_reevaluates_a_run_recorded_before_pinning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, use_case, _ = _load(tmp_path)
    old = _new_run(config, use_case, tmp_path, "old")
    with monkeypatch.context() as patch:
        # A run of an earlier version: no copies and no pinned_inputs key.
        patch.setattr(runner_module, "pin_run_inputs", lambda *_, **__: {})
        RunRunner(config, old, use_case=use_case).execute()
    document = read_run(old.path)
    assert "pinned_inputs" not in document
    assert not (old.path / "inputs").exists()
    contract = str(_contract(use_case).resolve())
    assert _value(_item(old, "A")["argv"], "--runtime-contract") == contract

    resumed = _new_run(config, use_case, tmp_path, "resumed", reused_from="old")
    result = RunRunner(config, resumed, use_case=use_case).execute(
        from_stage="author", reuse=old.path
    )
    assert result.reused == ("generate",)
    assert result.succeeded == ("author",)
    assert sorted(read_run(resumed.path)["pinned_inputs"]) == sorted(
        (CONTRACT, PROFILES)
    )
