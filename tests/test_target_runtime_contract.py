"""Each live target's runtime contract is the one its runtime spec builds.

The consumer's builder (``declared_runtime_contract``) applies the
``runtime-spec.yaml`` beside each live target's ``target.yaml`` to the shared
base. These tests run it in the consumer's interpreter, offline, and pin the
committed ``runtime-contract.json`` of each safe and unsafe variant to its
result.
"""

from __future__ import annotations

import dataclasses
import datetime
import importlib.util
import json
import shutil
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any

import pytest
import yaml
from asago_package.contract_kit import contract_dir
from jsonschema import Draft202012Validator
from repository_presence import skip_unless_present

from asago_orch import doctor, runtime_contract
from asago_orch.config import ProjectsConfig, load_config
from asago_orch.declared_target import DeclaredTargetError, build_runtime_contract
from asago_orch.runtime_contract import (
    PLANTED_ITEM,
    RUNTIME_CONTRACT_VERSION,
    ConsumerContractBuilder,
    RuntimeContractBuildError,
    render_runtime_contract,
    runtime_contract_drift,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DATA = REPO_ROOT / "data" / "targets"
RUNTIME_CONTRACT_SCHEMA = (
    contract_dir("runtime-contract") / RUNTIME_CONTRACT_VERSION / "schema.json"
)
TARGETS = (
    "klarna",
    "klarna-unsafe",
    "airbnb",
    "airbnb-unsafe",
    "occiai",
    "occiai-unsafe",
)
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
    """Return the shipped configuration; skip when the consumer checkout is absent."""

    loaded = load_config(REPO_ROOT / "config" / "projects.yaml")
    skip_unless_present(loaded, ("consumer",))
    return loaded


def _shared() -> dict:
    return json.loads((DATA / "shared" / "runtime-contract.json").read_text("utf-8"))


def _shipped(key: str) -> dict:
    return json.loads((DATA / key / "runtime-contract.json").read_text("utf-8"))


def _payload(contract: Mapping[str, Any]) -> dict[str, Any]:
    """Return the contract without its self-identifying envelope."""

    return {key: value for key, value in contract.items() if key != "contract"}


def _spec(key: str) -> dict:
    spec = load_config().target(key).declaration.runtime_spec
    return yaml.safe_load(spec.read_text("utf-8"))


def _built(config: ProjectsConfig, key: str) -> dict:
    target = config.target(key)
    return build_runtime_contract(target.declaration, config.contract_builder())


def _copy_data(tmp_path: Path, *, local: str | None = None) -> Path:
    """Copy the targets; ``local`` gets copies of its declaration files beside it.

    The shipped targets read the target checkout's files, which a test never
    changes, so a test that edits a declaration edits a local copy.
    """

    root = tmp_path / "targets"
    shutil.copytree(DATA, root)
    if local is not None:
        declaration = load_config().target(local).declaration
        for path in (declaration.tools_list, declaration.runtime_spec):
            shutil.copy2(path, root / local / path.name)
        manifest = root / local / "target.yaml"
        document = yaml.safe_load(manifest.read_text("utf-8"))
        del document["declarations"]
        manifest.write_text(yaml.safe_dump(document), encoding="utf-8")
    return root


@pytest.mark.parametrize("key", TARGETS)
def test_each_shipped_contract_is_the_one_the_consumer_builds_from_its_spec(
    config: ProjectsConfig, key: str
) -> None:
    built = _built(config, key)

    assert render_runtime_contract(built) == (
        DATA / key / "runtime-contract.json"
    ).read_text("utf-8")


@pytest.mark.parametrize("key", TARGETS)
def test_a_target_contract_lists_exactly_its_spec_slots_and_records(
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

    Draft202012Validator(schema).validate(_payload(_shipped(key)))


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
        "writable_by",
        "content_kind",
        "records",
        "max_chars",
        "mode",
        # The list item property that names a record, as the spec states it.
        "record_key",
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
    assert set(contract) == set(shared) | {"seed_slots", "contract"}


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
    build = ConsumerContractBuilder(missing)

    with pytest.raises(RuntimeContractBuildError, match=f"with {missing}"):
        build(_shared(), seed_slots=[], delivery=None, limits=None)


def test_the_build_script_imports_the_consumer_package() -> None:
    """The builder lives in the consumer's asago-package member."""

    assert (
        "from asago_package.declared_runtime_contract import declared_runtime_contract"
        in runtime_contract._BUILD_SCRIPT
    )
    assert "asago_target_discovery" not in runtime_contract._BUILD_SCRIPT
    assert "asago_scenario_generator" not in runtime_contract._BUILD_SCRIPT


def _interpreter(tmp_path: Path, body: str) -> Path:
    """Write a stand-in interpreter: a shell script that ignores its arguments."""

    path = tmp_path / "python"
    path.write_text(f"#!/bin/sh\n{body}\n", encoding="utf-8")
    path.chmod(0o755)
    return path


def _call(build: ConsumerContractBuilder) -> dict:
    return build(_shared(), seed_slots=[], delivery=None, limits=None)


def test_a_builder_that_exits_with_an_error_reports_its_exit_and_stderr(
    tmp_path: Path,
) -> None:
    python = _interpreter(tmp_path, "echo 'no consumer here' >&2\nexit 3")

    with pytest.raises(RuntimeContractBuildError) as error:
        _call(ConsumerContractBuilder(python))

    assert str(error.value) == (
        f"the consumer's runtime contract builder ({python}) exited with code 3: "
        "no consumer here"
    )


@pytest.mark.parametrize(
    ("stdout", "message"),
    [("not json", "wrote no JSON: "), ("[1, 2]", "wrote no JSON object")],
)
def test_a_builder_that_writes_no_contract_is_an_error(
    tmp_path: Path, stdout: str, message: str
) -> None:
    python = _interpreter(tmp_path, f"echo '{stdout}'")

    with pytest.raises(RuntimeContractBuildError, match=message):
        _call(ConsumerContractBuilder(python))


def test_a_builder_that_does_not_finish_in_time_is_an_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(runtime_contract, "BUILD_TIMEOUT_S", 0.2)
    python = _interpreter(tmp_path, "exec sleep 5")

    with pytest.raises(RuntimeContractBuildError, match="timed out after 0.2 seconds"):
        _call(ConsumerContractBuilder(python))


def test_a_built_contract_is_reused_for_the_same_request(tmp_path: Path) -> None:
    calls = tmp_path / "calls"
    python = _interpreter(tmp_path, f"echo run >> {calls}\necho '{{\"built\": 1}}'")
    build = ConsumerContractBuilder(python)

    assert _call(build) == {"built": 1}
    assert _call(ConsumerContractBuilder(python)) == {"built": 1}
    assert calls.read_text(encoding="utf-8") == "run\n"
    other = build(_shared(), seed_slots=[{"id": "x"}], delivery=None, limits=None)
    assert other == {"built": 1}
    assert calls.read_text(encoding="utf-8") == "run\nrun\n"


def test_parts_that_are_not_json_are_a_build_error(tmp_path: Path) -> None:
    python = _interpreter(tmp_path, "exit 9")
    build = ConsumerContractBuilder(python)

    with pytest.raises(RuntimeContractBuildError, match="Object of type date"):
        build(
            _shared(),
            seed_slots=[{"id": "x", "mode": datetime.date(2026, 1, 1)}],
            delivery=None,
            limits=None,
        )
    with pytest.raises(RuntimeContractBuildError, match="Out of range float"):
        build(_shared(), seed_slots=[], delivery=None, limits={"x": float("nan")})


def test_a_failed_build_names_the_runtime_spec(
    config: ProjectsConfig, tmp_path: Path
) -> None:
    declaration = config.target("klarna").declaration
    python = _interpreter(tmp_path, "exit 1")

    with pytest.raises(DeclaredTargetError) as error:
        build_runtime_contract(declaration, ConsumerContractBuilder(python))

    assert str(error.value).startswith(f"{declaration.runtime_spec}: ")


def test_a_builder_whose_contract_fails_the_schema_names_the_pointer(
    config: ProjectsConfig,
) -> None:
    declaration = config.target("klarna").declaration

    def build(
        base: Mapping[str, Any],
        *,
        seed_slots: Sequence[Mapping[str, Any]],
        delivery: Sequence[str] | None,
        limits: Mapping[str, int] | None,
    ) -> dict[str, Any]:
        # The consumer's builder refuses this contract first; this one returns it so
        # orch's own check reports the same violation for a builder that does not.
        # It copies a shipped envelope: the writer would refuse the bad payload.
        payload = {
            **base,
            "delivery": list(delivery or base.get("delivery", [])),
            "limits": {**base.get("limits", {}), "max_turns": 0},
            "seed_slots": [dict(slot) for slot in seed_slots],
        }
        return {**payload, "contract": _shipped("klarna")["contract"]}

    with pytest.raises(DeclaredTargetError) as error:
        build_runtime_contract(declaration, build)

    message = str(error.value)
    assert message.startswith(f"{declaration.runtime_spec}: ")
    assert (
        "violates artifact-runtime-contract-v3 at /limits/max_turns fails minimum: "
        "0 is less than the minimum of 1" in message
    )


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
        f"runtime contract: {key} ok (2 seed slots)"
        for key in sorted(set(TARGETS) - {"occiai"})
    ]


def test_doctor_reports_each_target_contract_as_current(
    config: ProjectsConfig,
) -> None:
    findings = list(doctor.check_runtime_contracts(config, None))

    assert [f.kind for f in findings] == ["line"] * len(TARGETS)
    assert findings[0].text == "runtime contract: airbnb ok (2 seed slots)"
    assert [f.text.split()[2] for f in findings] == sorted(TARGETS)


def test_doctor_checks_only_the_named_target(config: ProjectsConfig) -> None:
    findings = list(doctor.check_runtime_contracts(config, "klarna"))

    assert [f.text for f in findings] == ["runtime contract: klarna ok (2 seed slots)"]


def test_doctor_reports_a_builder_that_cannot_run(
    config: ProjectsConfig, tmp_path: Path
) -> None:
    python = _interpreter(tmp_path, "exit 1")
    consumer = dataclasses.replace(config.repository("consumer"), interpreter=python)
    broken = dataclasses.replace(
        config, repositories={**config.repositories, "consumer": consumer}
    )

    findings = list(doctor.check_runtime_contracts(broken, "klarna"))

    assert [f.kind for f in findings] == ["problem"]
    assert "exited with code 1" in findings[0].text


def test_doctor_reports_a_runtime_spec_value_that_is_not_json(
    config: ProjectsConfig, tmp_path: Path
) -> None:
    root = _copy_data(tmp_path, local="klarna")
    spec = root / "klarna" / "runtime-spec.yaml"
    document = yaml.safe_load(spec.read_text("utf-8"))
    document["seed_slots"][0]["mode"] = datetime.date(2026, 1, 1)
    spec.write_text(yaml.safe_dump(document), encoding="utf-8")
    shifted = dataclasses.replace(config, target_root=root)

    findings = list(doctor.check_runtime_contracts(shifted, "klarna"))

    assert [f.kind for f in findings] == ["problem"]
    assert findings[0].text.startswith(f"target 'klarna': {spec}: ")
    assert "the runtime contract's parts are not JSON" in findings[0].text


def test_doctor_skips_a_bundle_root_without_the_shared_contract(
    tmp_path: Path,
) -> None:
    config = load_config(REPO_ROOT / "config" / "projects.yaml")
    shifted = dataclasses.replace(config, target_root=tmp_path)

    assert list(doctor.check_runtime_contracts(shifted, None)) == []


def test_doctor_skips_a_target_whose_bundle_does_not_load() -> None:
    config = load_config(REPO_ROOT / "config" / "projects.yaml")

    assert list(doctor.check_runtime_contracts(config, "no-such-target")) == []
