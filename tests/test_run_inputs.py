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
from profiles_fixture import assert_refused_before_any_stage, missing_profiles_message
from run_record_builder import create_run_record
from stage_doubles import FunctionStage
from use_case_fixtures import RUNTIME_CONTRACT_FILE, write_use_case_with_target

from asago_orch.__main__ import _target_document, _use_case_document, parse_stage_args
from asago_orch.config import ConfigError, file_reference, load_config
from asago_orch.pins import sha256_file
from asago_orch.run import RunRecordError, RunRunner, read_run
from asago_orch.run import runner as runner_module
from asago_orch.run.inputs import (
    CHECK,
    COPY,
    INPUT_CHANGED,
    PROFILES_DIGEST,
    TREE_DIGEST,
    profiles_values,
    stage_references,
)
from asago_orch.run.profiles import argv_profiles_file, profiles_file_digest

PYTHON = sys.executable
USE_CASE = "demo"
CONTRACT = "{target:runtime_contract}"
PROFILES = "{repo:producer}/config/model-profiles.yaml"
OBSERVATION = "{repo:producer}/data/contracts/observation-contract-v1.yaml"
GOLD_ANSWERS = "answers.yaml"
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
# edits ``edits.json`` lists for the item, as a checkout change would: new
# text, or ``symlink:<target>`` to repoint a link, or ``unreadable``.
_AUTHOR = (
    "import json, sys; from pathlib import Path\n"
    "item, out, contract = Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[4])\n"
    "(out / (item.stem + '.json')).write_text(json.dumps("
    "{'argv': sys.argv[1:], 'contract': contract.read_text()}))\n"
    "edits = Path(EDITS)\n"
    "plan = json.loads(edits.read_text()) if edits.is_file() else dict()\n"
    "for path, text in plan.get(item.stem, []):\n"
    "    edited = Path(path)\n"
    "    if text.startswith('symlink:'):\n"
    "        edited.unlink()\n"
    "        edited.symlink_to(text.removeprefix('symlink:'))\n"
    "    elif text == 'unreadable':\n"
    "        edited.chmod(0)\n"
    "    else:\n"
    "        edited.write_text(text)\n"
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


def _document(
    root: Path,
    edits: Path,
    *,
    extra_author: tuple[str, ...] = (),
    extra_finalize: tuple[str, ...] = (),
    with_evaluate: bool = False,
) -> dict:
    producer = _write_producer(root)
    repositories = {"producer": producer}
    for key in ("consumer", "target", "orch"):
        repositories[key] = root / key
        repositories[key].mkdir()
    evaluate = {"id": "evaluate", "owner": "orch", "mode": "in_process"}
    return {
        "version": 1,
        "python_floor": ">=3.11",
        **CONFIG_KEYS,
        "gold_dir": "data/gold",
        "gold_guard": {"answers": [GOLD_ANSWERS]},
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
                    "finalize": [
                        PYTHON,
                        "-c",
                        _FINALIZE,
                        "{output_dir}",
                        CONTRACT,
                        *extra_finalize,
                    ],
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
            *([{**evaluate, "reads": ["author"]}] if with_evaluate else []),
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

    stage = config.stage("author")
    extra = ("--extra", "{target:sssom}", f"--profiles={OBSERVATION}")

    assert stage_references(stage, extra) == [
        CONTRACT,
        PROFILES,
        "{target:sssom}",
        OBSERVATION,
        CONTRACT,
    ]
    assert profiles_values((*stage.argv, *extra)) == [PROFILES, OBSERVATION]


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
        "path": str(_contract(use_case).resolve()),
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


def _gold_file(tmp_path: Path, text: str = "answer: forty-two\n") -> Path:
    gold = tmp_path / "data" / "gold" / GOLD_ANSWERS
    gold.parent.mkdir(parents=True)
    gold.write_text(text, encoding="utf-8")
    return gold


def _no_gold_bytes(run, gold: Path) -> None:
    secret = gold.read_bytes()
    copies = run.path / "inputs"
    found = [
        path
        for path in (copies.rglob("*") if copies.is_dir() else ())
        if path.is_file() and path.read_bytes() == secret
    ]
    assert found == []


def test_a_repository_link_into_gold_is_never_copied(tmp_path: Path) -> None:
    link = "{repo:producer}/config/notes.yaml"
    config, use_case, _ = _load(tmp_path, extra_author=("--notes", link))
    gold = _gold_file(tmp_path)
    (tmp_path / "producer" / "config" / "notes.yaml").symlink_to(gold)
    run = _new_run(config, use_case, tmp_path, "gold-link")

    result = RunRunner(config, run, use_case=use_case).execute()

    assert link not in read_run(run.path)["pinned_inputs"]
    _no_gold_bytes(run, gold)
    # The stage still names the link, which its gold check refuses.
    assert result.blocked == ("author",)
    assert run.stage("author").failure["kind"] == "gold_leak"


def test_a_repository_copy_holding_gold_content_is_refused(tmp_path: Path) -> None:
    copied = "{repo:producer}/config/notes.yaml"
    config, use_case, _ = _load(tmp_path, extra_author=("--notes", copied))
    gold = _gold_file(tmp_path)
    notes = tmp_path / "producer" / "config" / "notes.yaml"
    notes.write_bytes(gold.read_bytes())
    run = _new_run(config, use_case, tmp_path, "gold-content")

    result = RunRunner(config, run, use_case=use_case).execute()

    assert result.blocked == ("author",)
    assert run.stage("author").failure["kind"] == "gold_guard"


def test_the_profiles_digest_keeps_every_setting_but_the_key(tmp_path: Path) -> None:
    path = tmp_path / "profiles.yaml"
    base = {
        "author": {"base_url": "http://m.invalid", "model": "m", "api_key": "k1"},
        "gemma4-oc": {"model": "g", "api_key": "k1", "max_completion_tokens": 8},
    }

    def digest(document: dict) -> str:
        path.write_text(yaml.safe_dump(document), encoding="utf-8")
        return profiles_file_digest(path)

    original = digest(base)
    tokens = {**base, "gemma4-oc": {**base["gemma4-oc"], "max_completion_tokens": 9}}
    author = {**base, "author": {**base["author"], "model": "m2"}}
    rotated = {
        "author": {**base["author"], "api_key": "k2"},
        "gemma4-oc": {**base["gemma4-oc"], "api_key": "k2"},
    }

    assert digest(tokens) != original
    assert digest(author) != original
    assert digest(rotated) == original


def test_a_repointed_profiles_link_fails_the_stage(tmp_path: Path) -> None:
    config, use_case, edits = _load(tmp_path)
    directory = tmp_path / "producer" / "config"
    profiles = directory / "model-profiles.yaml"
    first, second = directory / "profiles-a.yaml", directory / "profiles-b.yaml"
    profiles.rename(first)
    second.write_text(
        yaml.safe_dump({"gemma4-oc": {"model": "other", "api_key": "k1"}}),
        encoding="utf-8",
    )
    profiles.symlink_to(first)
    edits.write_text(json.dumps({"A": [[str(profiles), f"symlink:{second}"]]}))
    run = _new_run(config, use_case, tmp_path, "repointed")

    result = RunRunner(config, run, use_case=use_case).execute()

    assert first.read_bytes() != second.read_bytes()
    assert result.failed == ("author",)
    changed = run.stage("author").failure["changed_inputs"]
    assert [item["reference"] for item in changed] == [PROFILES]
    assert changed[0]["resolved"] == str(second.resolve())


def test_any_spelling_of_the_profiles_file_is_checked_not_copied(
    tmp_path: Path,
) -> None:
    dotted = "{repo:producer}/config/./model-profiles.yaml"
    alias = "{repo:producer}/config/profiles-alias.yaml"
    config, use_case, _ = _load(tmp_path, extra_author=("--a", dotted, "--b", alias))
    profiles = tmp_path / "producer" / "config" / "model-profiles.yaml"
    (profiles.parent / "profiles-alias.yaml").symlink_to(profiles)
    run = _new_run(config, use_case, tmp_path, "spellings")

    result = RunRunner(config, run, use_case=use_case).execute()

    assert result.succeeded == ("generate", "author")
    pinned = read_run(run.path)["pinned_inputs"]
    assert {reference: pinned[reference]["rule"] for reference in (dotted, alias)} == {
        dotted: CHECK,
        alias: CHECK,
    }
    copies = run.path / "inputs"
    assert not any(
        path.is_file() and path.read_bytes() == profiles.read_bytes()
        for path in copies.rglob("*")
    )


@pytest.mark.parametrize(
    "part",
    ["{repo:producer}/{item_stem}.yaml", "{target:sssom}{item_stem}"],
)
def test_a_file_reference_with_another_placeholder_is_refused(
    tmp_path: Path, part: str
) -> None:
    with pytest.raises(ConfigError, match="names a file and another placeholder"):
        _load(tmp_path, extra_author=("--per-item", part))


def test_a_foreach_glob_over_a_checkout_file_is_refused(tmp_path: Path) -> None:
    edits = tmp_path / "edits.json"
    write_use_case_with_target(tmp_path / "data", USE_CASE)
    document = _document(tmp_path, edits)
    document["stages"][1]["foreach"]["glob"] = "{repo:producer}/config/*.yaml"
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")

    with pytest.raises(ConfigError, match="glob cannot name a checkout"):
        load_config(path)


def test_a_stage_arg_with_a_mixed_reference_is_refused(tmp_path: Path) -> None:
    config, _, _ = _load(tmp_path)

    with pytest.raises(ConfigError, match="names a file and another placeholder"):
        parse_stage_args(["author={repo:producer}/{item_stem}.yaml"], config)


def test_a_stage_arg_reference_is_pinned_like_the_command(tmp_path: Path) -> None:
    config, use_case, _ = _load(tmp_path)
    run = _new_run(config, use_case, tmp_path, "stage-arg")

    result = RunRunner(
        config,
        run,
        use_case=use_case,
        extra_argv={"author": ["--sssom", "{target:sssom}"]},
    ).execute()

    assert result.succeeded == ("generate", "author")
    pinned = read_run(run.path)["pinned_inputs"]["{target:sssom}"]
    assert pinned["stages"] == ["generate", "author"]
    copy = str(run.path / pinned["copy"])
    for stem in ("A", "B", "C"):
        assert _value(_item(run, stem)["argv"], "--sssom") == copy


def test_an_unreadable_input_at_run_start_fails_the_run(tmp_path: Path) -> None:
    config, use_case, _ = _load(tmp_path)
    observation = tmp_path / "producer" / OBSERVATION.split("}/")[1]
    observation.chmod(0)
    run = _new_run(config, use_case, tmp_path, "unreadable-start")

    try:
        with pytest.raises(RunRecordError, match="cannot pin input"):
            RunRunner(config, run, use_case=use_case).execute()
    finally:
        observation.chmod(0o644)

    document = read_run(run.path)
    assert document["outcome"] == "failed"
    assert document["notes"][-1].startswith("inputs not pinned: cannot pin input")
    assert document["stages"]["generate"] == "not_attempted"


def test_an_unreadable_copy_when_the_stage_ends_fails_the_stage(
    tmp_path: Path,
) -> None:
    config, use_case, edits = _load(tmp_path)
    run = _new_run(config, use_case, tmp_path, "unreadable-copy")
    copy = run.path / "inputs" / "target" / "runtime_contract" / RUNTIME_CONTRACT_FILE
    # The last item makes the copy unreadable, so no later process reads it.
    edits.write_text(json.dumps({"C": [[str(copy), "unreadable"]]}))

    try:
        result = RunRunner(config, run, use_case=use_case).execute()
    finally:
        if copy.exists():
            copy.chmod(0o644)

    assert result.failed == ("author",)
    record = read_run(run.path)
    assert record["stages"]["author"] == "failed"
    assert record["outcome"] == "failed"
    changed = run.stage("author").failure["changed_inputs"]
    assert [item["reference"] for item in changed] == [CONTRACT]
    assert changed[0]["current_sha256"] is None
    assert "Permission denied" in changed[0]["error"]


def test_an_offline_reevaluation_reuses_a_run_recorded_before_pinning(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, use_case, _ = _load(tmp_path, with_evaluate=True)
    seen: list[str] = []

    def evaluate(stage, ledger) -> None:
        authored = sorted(
            path.name
            for path in ledger.stage_output_dir("author").glob("*.json")
            if path.name != "finalize.json"
        )
        seen.append(",".join(authored))
        output = ledger.stage_output_dir(stage.id) / "evaluate.json"
        output.write_text(json.dumps(authored), encoding="utf-8")

    registry = {"evaluate": FunctionStage(evaluate)}
    old = _new_run(config, use_case, tmp_path, "old")
    with monkeypatch.context() as patch:
        patch.setattr(runner_module, "pin_run_inputs", lambda *_, **__: {})
        RunRunner(config, old, use_case=use_case, in_process=registry).execute()
    assert "pinned_inputs" not in read_run(old.path)

    for source in ("old", "new"):
        if source == "new":
            fresh = _new_run(config, use_case, tmp_path, "new")
            RunRunner(config, fresh, use_case=use_case, in_process=registry).execute()
            assert "pinned_inputs" in read_run(fresh.path)
        again = _new_run(
            config, use_case, tmp_path, f"again-{source}", reused_from=source
        )
        result = RunRunner(
            config, again, use_case=use_case, in_process=registry
        ).execute(from_stage="evaluate", reuse=tmp_path / "runs" / source)

        assert result.reused == ("generate", "author")
        assert result.succeeded == ("evaluate",)
        # Re-evaluation runs no command that names a file, so it pins nothing.
        assert "pinned_inputs" not in read_run(again.path)
    assert seen[-1] == "A.json,B.json,C.json"


def _write(path: Path, text: str) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _link_up(tmp_path: Path) -> Path:
    """Return a checkout link whose ``..`` leads out of the checkout.

    ``producer/link`` points at ``elsewhere/child``, so ``link/..`` opens
    ``elsewhere/``, while normalizing the text first would give ``producer/``.
    """

    (tmp_path / "elsewhere" / "child").mkdir(parents=True)
    link = tmp_path / "producer" / "link"
    link.symlink_to(tmp_path / "elsewhere" / "child")
    return link


def test_a_copy_holds_the_file_the_command_would_open(tmp_path: Path) -> None:
    reference = "{repo:producer}/link/../contract.json"
    config, use_case, _ = _load(tmp_path, extra_author=("--extra", reference))
    _link_up(tmp_path)
    _write(tmp_path / "producer" / "contract.json", '{"wrong": true}')
    expected = _write(tmp_path / "elsewhere" / "contract.json", '{"expected": true}')
    run = _new_run(config, use_case, tmp_path, "dotdot-copy")

    result = RunRunner(config, run, use_case=use_case).execute()

    assert result.succeeded == ("generate", "author")
    entry = read_run(run.path)["pinned_inputs"][reference]
    assert entry["rule"] == COPY
    assert entry["source"] == str(expected.resolve())
    copy = run.path / entry["copy"]
    assert copy.read_bytes() == expected.read_bytes()
    assert _value(_item(run, "A")["argv"], "--extra") == str(copy.resolve())


def test_a_check_follows_the_file_the_command_would_open(tmp_path: Path) -> None:
    reference = "{repo:producer}/link/../profiles.yaml"
    config, use_case, edits = _load(
        tmp_path, extra_author=("--profiles-file", reference)
    )
    _link_up(tmp_path)
    _write(
        tmp_path / "producer" / "profiles.yaml",
        yaml.safe_dump({"gemma4-oc": {"model": "decoy"}}),
    )
    real = _write(
        tmp_path / "elsewhere" / "profiles.yaml",
        yaml.safe_dump({"gemma4-oc": {"model": "m"}}),
    )
    edits.write_text(
        json.dumps({"A": [[str(real), yaml.safe_dump({"gemma4-oc": {"model": "m2"}})]]})
    )
    run = _new_run(config, use_case, tmp_path, "dotdot-check")

    result = RunRunner(config, run, use_case=use_case).execute()

    entry = read_run(run.path)["pinned_inputs"][reference]
    assert entry["rule"] == CHECK
    assert entry["source"] == str(real.resolve())
    assert result.failed == ("author",)
    changed = run.stage("author").failure["changed_inputs"]
    assert [item["reference"] for item in changed] == [reference]


_CREDENTIAL = "SYNTHETIC-CREDENTIAL-7f3a"


def _credentials(path: Path) -> Path:
    return _write(
        path, yaml.safe_dump({"gemma4-oc": {"model": "m", "api_key": _CREDENTIAL}})
    )


def _no_credential_copied(run) -> None:
    copies = run.path / "inputs"
    assert not any(
        path.is_file() and _CREDENTIAL.encode() in path.read_bytes()
        for path in (copies.rglob("*") if copies.is_dir() else ())
    )


@pytest.mark.parametrize("form", ["equals", "relative", "finalize"])
def test_every_spelling_of_a_profiles_argument_keeps_its_file_out_of_the_run(
    tmp_path: Path, form: str
) -> None:
    alias = "{repo:producer}/config/alias.yaml"
    # The author stage runs in the consumer checkout, as its commands do.
    creds = tmp_path / "consumer" / "secret" / "creds.yaml"
    argument = {
        "equals": ("--profiles-file=" + str(creds),),
        "relative": ("--profiles", "secret/creds.yaml"),
        "finalize": (),
    }[form]
    config, use_case, _ = _load(
        tmp_path,
        extra_author=(*argument, "--alias", alias),
        extra_finalize=("--profiles", str(creds)) if form == "finalize" else (),
    )
    _credentials(creds)
    (tmp_path / "producer" / "config" / "alias.yaml").symlink_to(creds)
    run = _new_run(config, use_case, tmp_path, f"creds-{form}")

    result = RunRunner(config, run, use_case=use_case).execute()

    assert result.succeeded == ("generate", "author")
    assert read_run(run.path)["pinned_inputs"][alias]["rule"] == CHECK
    _no_credential_copied(run)


_RECURSIVE = "gemma4-oc: &p {model: m, extra_body: *p}\n"


def test_an_input_that_cannot_be_digested_at_run_start_fails_the_run(
    tmp_path: Path,
) -> None:
    config, use_case, _ = _load(tmp_path)
    _write(tmp_path / "producer" / "config" / "model-profiles.yaml", _RECURSIVE)
    run = _new_run(config, use_case, tmp_path, "recursive-start")

    with pytest.raises(RunRecordError, match="Circular reference"):
        RunRunner(config, run, use_case=use_case).execute()

    document = read_run(run.path)
    assert document["outcome"] == "failed"
    assert document["notes"][-1].startswith("inputs not pinned: cannot pin input")
    assert "Circular reference" in document["notes"][-1]
    assert set(document["stages"].values()) == {"not_attempted"}


def test_any_error_while_pinning_fails_the_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, use_case, _ = _load(tmp_path)
    run = _new_run(config, use_case, tmp_path, "pin-error")

    def explode(*_: Any, **__: Any) -> None:
        raise TypeError("unexpected pin error")

    monkeypatch.setattr(runner_module, "pin_run_inputs", explode)
    with pytest.raises(RunRecordError, match="cannot pin inputs: TypeError"):
        RunRunner(config, run, use_case=use_case).execute()

    document = read_run(run.path)
    assert document["outcome"] == "failed"
    assert document["notes"][-1] == (
        "inputs not pinned: cannot pin inputs: TypeError: unexpected pin error"
    )
    assert set(document["stages"].values()) == {"not_attempted"}


def test_an_input_that_cannot_be_digested_at_stage_end_fails_the_stage(
    tmp_path: Path,
) -> None:
    config, use_case, edits = _load(tmp_path)
    profiles = tmp_path / "producer" / "config" / "model-profiles.yaml"
    edits.write_text(json.dumps({"C": [[str(profiles), _RECURSIVE]]}))
    run = _new_run(config, use_case, tmp_path, "recursive-end")

    result = RunRunner(config, run, use_case=use_case).execute()

    assert result.failed == ("author",)
    assert read_run(run.path)["stages"]["author"] == "failed"
    changed = run.stage("author").failure["changed_inputs"]
    assert [item["reference"] for item in changed] == [PROFILES]
    assert "Circular reference" in changed[0]["error"]


@pytest.mark.parametrize("nested", [False, True], ids=["flat", "nested"])
def test_the_profiles_digest_ignores_a_rotated_key_in_either_shape(
    tmp_path: Path, nested: bool
) -> None:
    path = tmp_path / "profiles.yaml"

    def digest(**entry: str) -> str:
        profiles = {"gemma4-oc": {"base_url": "http://m.invalid", **entry}}
        document = {"profiles": profiles} if nested else profiles
        path.write_text(yaml.safe_dump(document), encoding="utf-8")
        return profiles_file_digest(path)

    original = digest(model="m", api_key="k1")

    assert digest(model="m", api_key="k2") == original
    assert digest(model="m2", api_key="k1") != original


def test_an_error_in_the_stage_end_check_still_ends_the_stage_recorded(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    config, use_case, _ = _load(tmp_path)
    run = _new_run(config, use_case, tmp_path, "check-error")

    def explode(*_: Any, **__: Any) -> None:
        raise TypeError("unexpected check error")

    monkeypatch.setattr(runner_module, "changed_inputs", explode)
    result = RunRunner(config, run, use_case=use_case).execute()

    assert result.failed == ("generate",)
    document = read_run(run.path)
    assert document["stages"]["generate"] == "failed"
    assert document["outcome"] == "failed"
    failure = run.stage("generate").failure
    assert failure["kind"] == INPUT_CHANGED
    assert "TypeError: unexpected check error" in failure["detail"]


def _api_key_profile(nested: bool, **fields: str) -> dict:
    """Return a profiles document with one profile *named* ``api_key``."""

    profiles = {"api_key": {"base_url": "http://m.invalid", **fields}}
    return {"profiles": profiles} if nested else profiles


@pytest.mark.parametrize("nested", [False, True], ids=["flat", "nested"])
def test_a_profile_named_api_key_is_a_profile_not_a_credential(
    tmp_path: Path, nested: bool
) -> None:
    path = tmp_path / "profiles.yaml"

    def digest(**fields: str) -> str:
        path.write_text(
            yaml.safe_dump(_api_key_profile(nested, **fields)), encoding="utf-8"
        )
        return profiles_file_digest(path)

    original = digest(model="m1", api_key="k1")

    assert digest(model="m2", api_key="k1") != original
    # Its own credential field is still left out.
    assert digest(model="m1", api_key="k2") == original


def test_a_scalar_api_key_beside_nested_profiles_is_left_out(tmp_path: Path) -> None:
    # The producer reads the ``profiles`` key as one flat entry, whose scalar
    # ``api_key`` is a credential; the nested readers see no profile there.
    path = tmp_path / "profiles.yaml"

    def digest(key: str, model: str = "m1") -> str:
        document = {"profiles": {"api_key": key, "gemma4-oc": {"model": model}}}
        path.write_text(yaml.safe_dump(document), encoding="utf-8")
        return profiles_file_digest(path)

    original = digest("k1")

    assert digest("k2") == original
    assert digest("k1", model="m2") != original


def test_a_nested_api_key_profile_changed_while_a_stage_runs_fails_it(
    tmp_path: Path,
) -> None:
    config, use_case, edits = _load(tmp_path)
    profiles = tmp_path / "producer" / "config" / "model-profiles.yaml"
    profiles.write_text(
        yaml.safe_dump(_api_key_profile(True, model="m1")), encoding="utf-8"
    )
    changed = yaml.safe_dump(_api_key_profile(True, model="m2"))
    edits.write_text(json.dumps({"A": [[str(profiles), changed]]}))
    run = _new_run(config, use_case, tmp_path, "api-key-profile")

    result = RunRunner(config, run, use_case=use_case).execute()

    assert result.failed == ("author",)
    failure = run.stage("author").failure
    assert failure["kind"] == INPUT_CHANGED
    assert [item["reference"] for item in failure["changed_inputs"]] == [PROFILES]


# --- a missing profiles file ----------------------------------------------


def _profiles(tmp_path: Path) -> Path:
    return (tmp_path / "producer" / "config" / "model-profiles.yaml").resolve()


def _missing_profiles(tmp_path: Path, *, template: bool) -> Path:
    """Remove the producer's profiles file, as a clean checkout lacks it.

    With ``template``, leave the tracked example the producer ships beside it.
    """

    profiles = _profiles(tmp_path)
    if template:
        profiles.with_name("model-profiles.example.yaml").write_text(
            profiles.read_text(encoding="utf-8"), encoding="utf-8"
        )
    profiles.unlink()
    return profiles


@pytest.mark.parametrize("template", [True, False], ids=["template", "no-template"])
def test_a_missing_profiles_file_refuses_the_run_before_any_stage(
    tmp_path: Path, template: bool
) -> None:
    config, use_case, _ = _load(tmp_path)
    profiles = _missing_profiles(tmp_path, template=template)
    run = _new_run(config, use_case, tmp_path, "no-profiles")
    create = (
        f"create it from {profiles.with_name('model-profiles.example.yaml')}, "
        if template
        else "create it, "
    )
    message = (
        f"stage 'generate' reads model profiles from {profiles}, which does not "
        f"exist; {create}or name another file in the --profiles-file argument of "
        "stage 'generate' in projects.yaml, or --stage-arg "
        "generate=--profiles-file --stage-arg generate=<file>"
    )

    with pytest.raises(ConfigError) as raised:
        RunRunner(config, run, use_case=use_case).execute()

    assert str(raised.value) == message
    document = read_run(run.path)
    assert document["outcome"] == "failed"
    assert document["notes"][-1] == f"model profiles missing: {message}"
    assert set(document["stages"].values()) == {"not_attempted"}
    assert not (run.stage_output_dir("generate") / "argv.json").exists()


def test_a_stage_arg_profiles_file_stands_in_for_the_missing_default(
    tmp_path: Path,
) -> None:
    config, use_case, _ = _load(tmp_path)
    profiles = _missing_profiles(tmp_path, template=True)
    other = tmp_path / "profiles.yaml"
    other.write_text(
        profiles.with_name("model-profiles.example.yaml").read_text("utf-8"), "utf-8"
    )
    extra = parse_stage_args(
        [
            f"{stage}={value}"
            for stage in ("generate", "author")
            for value in ("--profiles-file", str(other))
        ],
        config,
    )
    run = _new_run(config, use_case, tmp_path, "other-profiles")

    result = RunRunner(config, run, use_case=use_case, extra_argv=extra).execute()

    assert result.succeeded == ("generate", "author")
    generated = json.loads(
        (run.stage_output_dir("generate") / "argv.json").read_text(encoding="utf-8")
    )
    # The last --profiles-file is the one the component reads.
    assert generated["argv"][-1] == str(other)


def _profiles_args(config, *values: str) -> dict[str, list[str]]:
    """Return ``values`` as ``--stage-arg`` values of generate and author."""

    return parse_stage_args(
        [f"{stage}={value}" for stage in ("generate", "author") for value in values],
        config,
    )


def _generated_argv(run) -> list[str]:
    path = run.stage_output_dir("generate") / "argv.json"
    return json.loads(path.read_text(encoding="utf-8"))["argv"]


def test_an_equals_form_profiles_file_stands_in_for_the_missing_default(
    tmp_path: Path,
) -> None:
    config, use_case, _ = _load(tmp_path)
    _missing_profiles(tmp_path, template=False)
    other = tmp_path / "profiles.yaml"
    other.write_text("gemma4-oc: {model: m}\n", encoding="utf-8")
    extra = _profiles_args(config, f"--profiles-file={other}")
    run = _new_run(config, use_case, tmp_path, "equals-form")

    result = RunRunner(config, run, use_case=use_case, extra_argv=extra).execute()

    assert result.succeeded == ("generate", "author")
    assert _generated_argv(run)[-1] == f"--profiles-file={other}"


@pytest.mark.parametrize(
    "values",
    [
        lambda missing: [f"--profiles-file={missing}"],
        lambda missing: [f"--profiles={missing}"],
    ],
    ids=["profiles-file", "profiles"],
)
def test_a_missing_equals_form_profiles_file_refuses_the_run_before_any_stage(
    tmp_path: Path, values
) -> None:
    config, use_case, _ = _load(tmp_path)
    missing = (tmp_path / "missing.yaml").resolve()
    extra = _profiles_args(config, *values(missing))
    run = _new_run(config, use_case, tmp_path, "missing-equals")

    with pytest.raises(
        ConfigError,
        match=f"stage 'generate' reads model profiles from {missing}, which does "
        "not exist",
    ):
        RunRunner(config, run, use_case=use_case, extra_argv=extra).execute()

    document = read_run(run.path)
    assert document["outcome"] == "failed"
    assert set(document["stages"].values()) == {"not_attempted"}


@pytest.mark.parametrize(
    ("order", "refused"),
    [
        (("equals-missing", "split-present"), False),
        (("split-missing", "equals-present"), False),
        (("equals-present", "split-missing"), True),
        (("split-present", "equals-missing"), True),
    ],
)
def test_mixed_profiles_file_forms_take_the_last_value(
    tmp_path: Path, order: tuple[str, str], refused: bool
) -> None:
    config, use_case, _ = _load(tmp_path)
    present = _profiles(tmp_path)
    missing = (tmp_path / "missing.yaml").resolve()

    def values(name: str) -> list[str]:
        form, which = name.split("-")
        path = present if which == "present" else missing
        if form == "equals":
            return [f"--profiles-file={path}"]
        return ["--profiles-file", str(path)]

    extra = _profiles_args(config, *values(order[0]), *values(order[1]))
    run = _new_run(config, use_case, tmp_path, "mixed")
    runner = RunRunner(config, run, use_case=use_case, extra_argv=extra)

    if refused:
        with pytest.raises(ConfigError, match=f"from {missing}, which does not"):
            runner.execute()
        assert set(read_run(run.path)["stages"].values()) == {"not_attempted"}
    else:
        assert runner.execute().succeeded == ("generate", "author")


def test_the_last_profiles_file_value_is_read_in_either_form() -> None:
    assert argv_profiles_file(["--profiles-file", "a", "--profiles-file=b"]) == "b"
    assert argv_profiles_file(["--profiles=a", "--profiles-file", "b"]) == "b"
    assert argv_profiles_file(["--profiles-file=a"]) == "a"
    assert argv_profiles_file(["--profile", "x"]) is None


def test_only_the_stages_a_run_runs_need_their_profiles_file(tmp_path: Path) -> None:
    config, use_case, _ = _load(tmp_path)
    _missing_profiles(tmp_path, template=False)
    other = tmp_path / "profiles.yaml"
    other.write_text("gemma4-oc: {model: m}\n", encoding="utf-8")
    extra = {"generate": ["--profiles-file", str(other)]}
    run = _new_run(config, use_case, tmp_path, "generate-only")

    result = RunRunner(config, run, use_case=use_case, extra_argv=extra).execute(
        to_stage="generate"
    )

    assert result.succeeded == ("generate",)


def test_an_in_process_stage_s_missing_profiles_file_refuses_the_run(
    tmp_path: Path,
) -> None:
    config, use_case, _ = _load(tmp_path, with_evaluate=True)
    missing = tmp_path / "missing" / "profiles.yaml"

    class Evaluate(FunctionStage):
        def fingerprint_profiles(self, stage):
            return {"judge": ("gemma4-oc", missing)}

    run = _new_run(config, use_case, tmp_path, "in-process")

    with pytest.raises(ConfigError) as raised:
        RunRunner(
            config, run, use_case=use_case, in_process={"evaluate": Evaluate()}
        ).execute()

    message = missing_profiles_message("evaluate", missing)
    assert str(raised.value) == message
    assert_refused_before_any_stage(run, message)
    assert not (run.stage_output_dir("generate") / "argv.json").exists()


def test_an_in_process_profiles_file_that_does_not_resolve_is_left_to_the_stage(
    tmp_path: Path,
) -> None:
    config, use_case, _ = _load(tmp_path, with_evaluate=True)

    class Evaluate(FunctionStage):
        def fingerprint_profiles(self, stage):
            raise ConfigError("evaluate judge must be a mapping")

    run = _new_run(config, use_case, tmp_path, "unresolved")

    result = RunRunner(
        config, run, use_case=use_case, in_process={"evaluate": Evaluate()}
    ).execute()

    assert result.succeeded == ("generate", "author", "evaluate")


def test_a_dry_run_does_not_need_the_profiles_file(tmp_path: Path) -> None:
    config, use_case, _ = _load(tmp_path)
    _missing_profiles(tmp_path, template=False)
    run = _new_run(config, use_case, tmp_path, "dry")

    result = RunRunner(config, run, use_case=use_case, dry_run=True).execute()

    assert result.failed == ()
