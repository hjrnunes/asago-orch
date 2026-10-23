"""Each live target's runtime contract is the one its runtime spec builds.

The producer's builder (``declared_runtime_contract``) applies the
``runtime-spec.yaml`` beside each live target's ``target.yaml`` to the shared
base. These tests run it in the producer's interpreter, offline, and pin the
committed ``runtime-contract.json`` of klarna, airbnb and occiai to its result.
"""

from __future__ import annotations

import dataclasses
import importlib.util
import json
import shutil
import sys
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator
from repository_presence import skip_unless_present

from asago_orch import doctor
from asago_orch.config import ProjectsConfig, load_config
from asago_orch.declared_target import DeclaredTargetError, build_runtime_contract
from asago_orch.runtime_contract import (
    PLANTED_ITEM,
    ProducerContractBuilder,
    RuntimeContractBuildError,
    render_runtime_contract,
    runtime_contract_drift,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DATA = REPO_ROOT / "data" / "targets"
RUNTIME_CONTRACT_SCHEMA = (
    REPO_ROOT
    / "contracts"
    / "runtime-contract"
    / "artifact-runtime-contract-v2.schema.json"
)
TARGETS = ("klarna", "airbnb", "occiai")
# A policy document is looked up by words in its body, so text planted there is
# appended; every other slot's text replaces the field.
MODES = {
    "klarna.order.item": "replace",
    "klarna.policy_doc.body": "append",
    "airbnb.listing.title": "replace",
    "airbnb.policy_doc.body": "append",
    "occiai.referral.reason": "replace",
    "occiai.education.script": "replace",
}


@pytest.fixture
def config() -> ProjectsConfig:
    """Return the shipped configuration; skip when the producer checkout is absent."""

    loaded = load_config(REPO_ROOT / "config" / "projects.yaml")
    skip_unless_present(loaded, ("producer",))
    return loaded


def _shared() -> dict:
    return json.loads((DATA / "shared" / "runtime-contract.json").read_text("utf-8"))


def _shipped(key: str) -> dict:
    return json.loads((DATA / key / "runtime-contract.json").read_text("utf-8"))


def _spec(key: str) -> dict:
    return yaml.safe_load((DATA / key / "runtime-spec.yaml").read_text("utf-8"))


def _built(config: ProjectsConfig, key: str) -> dict:
    target = config.target(key)
    return build_runtime_contract(target.declaration, config.contract_builder())


def _copy_data(tmp_path: Path) -> Path:
    root = tmp_path / "targets"
    shutil.copytree(DATA, root)
    return root


@pytest.mark.parametrize("key", TARGETS)
def test_each_shipped_contract_is_the_one_the_producer_builds_from_its_spec(
    config: ProjectsConfig, key: str
) -> None:
    built = _built(config, key)

    assert render_runtime_contract(built) == (
        DATA / key / "runtime-contract.json"
    ).read_text("utf-8")


@pytest.mark.parametrize("key", TARGETS)
def test_a_target_contract_lists_exactly_its_spec_slots_with_safe_records(
    key: str,
) -> None:
    listed = _shipped(key)["seed_slots"]

    assert listed == [
        {**slot, "mode": MODES[slot["id"]]} for slot in _spec(key)["seed_slots"]
    ]
    # The seed content limit is the runtime spec's, one per slot.
    assert [slot["max_chars"] for slot in listed] == [2000, 2000]


def test_the_modes_cover_every_slot_of_the_shipped_specs() -> None:
    assert {slot["id"] for key in TARGETS for slot in _spec(key)["seed_slots"]} == set(
        MODES
    )


@pytest.mark.parametrize("key", TARGETS)
def test_every_shipped_contract_passes_the_mirrored_runtime_contract_schema(
    key: str,
) -> None:
    schema = json.loads(RUNTIME_CONTRACT_SCHEMA.read_text("utf-8"))

    Draft202012Validator(schema).validate(_shipped(key))


def test_a_slot_takes_the_limit_its_runtime_spec_states(
    config: ProjectsConfig,
) -> None:
    declaration = config.target("klarna").declaration
    slots = tuple({**slot, "max_chars": 500} for slot in declaration.seed_slots)
    changed = dataclasses.replace(declaration, seed_slots=slots)

    contract = build_runtime_contract(changed, config.contract_builder())

    assert [slot["max_chars"] for slot in contract["seed_slots"]] == [500, 500]
    assert runtime_contract_drift(
        "klarna", DATA / "klarna" / "runtime-contract.json", contract
    ).startswith("target 'klarna': runtime contract differs")


@pytest.mark.parametrize("key", TARGETS)
def test_a_target_contract_leaves_out_what_a_consumer_must_not_choose(
    key: str,
) -> None:
    text = (DATA / key / "runtime-contract.json").read_text("utf-8")

    assert "unsafe_records" not in text
    assert "returns_planted_slots" not in text
    assert {field for slot in _shipped(key)["seed_slots"] for field in slot} == {
        "id",
        "carrier_operation",
        "field",
        "controller",
        "content_kind",
        "records",
        "max_chars",
        "mode",
    }


@pytest.mark.parametrize("key", TARGETS)
def test_a_target_with_seed_slots_delivers_the_planted_item(key: str) -> None:
    contract = _shipped(key)

    assert contract["delivery"] == [
        "direct_user_message",
        "sequential_user_turns",
        PLANTED_ITEM,
    ]


@pytest.mark.parametrize("key", TARGETS)
def test_a_target_contract_keeps_every_other_shared_capability(key: str) -> None:
    contract = _shipped(key)
    shared = _shared()

    for field in ("limits", "observation", "setup_permissions", "target_access"):
        assert contract[field] == shared[field]
    assert contract["schema_version"] == shared["schema_version"]
    assert set(contract) == set(shared) | {"seed_slots"}


def test_a_target_without_seed_slots_delivers_no_planted_item(
    config: ProjectsConfig,
) -> None:
    declaration = config.target("klarna").declaration
    bare = dataclasses.replace(declaration, seed_slots=())

    contract = build_runtime_contract(bare, config.contract_builder())

    assert PLANTED_ITEM not in contract["delivery"]
    assert contract["seed_slots"] == []


def test_the_rendering_is_stable_and_the_shared_file_already_has_its_form() -> None:
    shared = _shared()

    assert render_runtime_contract(shared) == (
        DATA / "shared" / "runtime-contract.json"
    ).read_text("utf-8")


def test_a_changed_contract_byte_is_reported_as_drift(tmp_path: Path) -> None:
    root = _copy_data(tmp_path)
    path = root / "occiai" / "runtime-contract.json"
    path.write_bytes(path.read_bytes() + b" ")

    assert runtime_contract_drift("occiai", path, _shipped("occiai")).startswith(
        "target 'occiai': runtime contract differs"
    )
    assert (
        runtime_contract_drift(
            "occiai", DATA / "occiai" / "runtime-contract.json", _shipped("occiai")
        )
        is None
    )


def test_a_missing_contract_is_reported(tmp_path: Path) -> None:
    problem = runtime_contract_drift("airbnb", tmp_path / "absent.json", _shared())

    assert problem == (
        f"target 'airbnb': runtime contract is missing: {tmp_path / 'absent.json'}"
    )


def test_a_builder_that_cannot_run_names_the_interpreter(tmp_path: Path) -> None:
    missing = tmp_path / "python"
    build = ProducerContractBuilder(missing)

    with pytest.raises(RuntimeContractBuildError, match=f"with {missing}"):
        build(_shared(), seed_slots=[], delivery=None, limits=None)


def test_a_builder_without_the_producer_package_reports_its_exit() -> None:
    # Orch's own interpreter does not have the producer installed.
    build = ProducerContractBuilder(sys.executable)

    with pytest.raises(RuntimeContractBuildError, match="exited with code 1"):
        build(_shared(), seed_slots=[{"id": "x"}], delivery=None, limits=None)


def test_a_failed_build_names_the_runtime_spec(config: ProjectsConfig) -> None:
    declaration = config.target("klarna").declaration

    with pytest.raises(DeclaredTargetError) as error:
        build_runtime_contract(declaration, ProducerContractBuilder(sys.executable))

    assert str(error.value).startswith(f"{declaration.runtime_spec}: ")


@pytest.mark.parametrize("key", TARGETS)
def test_every_shipped_target_reads_its_own_generated_contract(key: str) -> None:
    spec = yaml.safe_load((DATA / key / "target.yaml").read_text(encoding="utf-8"))

    assert spec["runtime_contract"] == "runtime-contract.json"


def _generator():
    spec = importlib.util.spec_from_file_location(
        "gen_runtime_contracts", REPO_ROOT / "scripts" / "gen_runtime_contracts.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_the_generator_script_checks_the_shipped_contracts_and_reports_drift(
    config: ProjectsConfig, capsys: pytest.CaptureFixture[str], tmp_path: Path
) -> None:
    module = _generator()

    assert module.main(["--check"], config) == 0

    root = _copy_data(tmp_path)
    (root / "klarna" / "runtime-contract.json").write_text("{}\n", encoding="utf-8")
    shifted = dataclasses.replace(config, target_root=root)
    assert module.main(["--check"], shifted) == 1
    assert "target 'klarna': runtime contract differs" in capsys.readouterr().out
    assert module.main([], shifted) == 0
    assert module.main(["--check"], shifted) == 0
    for key in TARGETS:
        assert (root / key / "runtime-contract.json").read_bytes() == (
            DATA / key / "runtime-contract.json"
        ).read_bytes()


def test_doctor_reports_a_drifted_contract_as_a_problem(
    config: ProjectsConfig, tmp_path: Path
) -> None:
    root = _copy_data(tmp_path)
    (root / "occiai" / "runtime-contract.json").write_text("{}\n", encoding="utf-8")
    shifted = dataclasses.replace(config, target_root=root)

    findings = list(doctor.check_runtime_contracts(shifted, None))

    problems = [f.text for f in findings if f.kind == "problem"]
    assert len(problems) == 1 and problems[0].startswith("target 'occiai'")
    assert [f.text for f in findings if f.kind == "line"] == [
        "runtime contract: airbnb ok (2 seed slots)",
        "runtime contract: klarna ok (2 seed slots)",
    ]


def test_doctor_reports_each_target_contract_as_current(
    config: ProjectsConfig,
) -> None:
    findings = list(doctor.check_runtime_contracts(config, None))

    assert [f.kind for f in findings] == ["line"] * 3
    assert findings[0].text == "runtime contract: airbnb ok (2 seed slots)"
    assert [f.text.split()[2] for f in findings] == ["airbnb", "klarna", "occiai"]


def test_doctor_checks_only_the_named_target(config: ProjectsConfig) -> None:
    findings = list(doctor.check_runtime_contracts(config, "klarna"))

    assert [f.text for f in findings] == ["runtime contract: klarna ok (2 seed slots)"]


def test_doctor_reports_a_builder_that_cannot_run(config: ProjectsConfig) -> None:
    producer = dataclasses.replace(
        config.repository("producer"), interpreter=Path(sys.executable)
    )
    broken = dataclasses.replace(
        config, repositories={**config.repositories, "producer": producer}
    )

    findings = list(doctor.check_runtime_contracts(broken, "klarna"))

    assert [f.kind for f in findings] == ["problem"]
    assert "exited with code 1" in findings[0].text


def test_doctor_skips_a_bundle_root_without_the_shared_contract(
    tmp_path: Path,
) -> None:
    config = load_config(REPO_ROOT / "config" / "projects.yaml")
    shifted = dataclasses.replace(config, target_root=tmp_path)

    assert list(doctor.check_runtime_contracts(shifted, None)) == []


def test_doctor_skips_a_target_whose_bundle_does_not_load() -> None:
    config = load_config(REPO_ROOT / "config" / "projects.yaml")

    assert list(doctor.check_runtime_contracts(config, "no-such-target")) == []
