"""Each target's runtime contract lists exactly the seed slots its manifest has."""

from __future__ import annotations

import dataclasses
import json
import shutil
from pathlib import Path

import pytest
import yaml
from jsonschema import Draft202012Validator

from asago_orch import doctor
from asago_orch.config import load_config
from asago_orch.runtime_contract import (
    PLANTED_ITEM,
    SEED_SLOT_FIELDS,
    render_runtime_contract,
    runtime_contract_drift,
    target_runtime_contract,
    write_runtime_contracts,
)
from asago_orch.target_manifest import (
    TargetManifestError,
    read_manifest,
    read_seed_text_limit,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
DATA = REPO_ROOT / "data" / "targets"
MANIFEST = REPO_ROOT / "contracts" / "target-manifest" / "tool-manifest.json"
SEED_SCHEMA = MANIFEST.with_name("seed.schema.json")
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


def _limit() -> int:
    schema = json.loads(SEED_SCHEMA.read_text("utf-8"))
    return schema["properties"]["items"]["items"]["properties"]["content"]["maxLength"]


def _shared() -> dict:
    return json.loads((DATA / "shared" / "runtime-contract.json").read_text("utf-8"))


def _shipped(key: str) -> dict:
    return json.loads((DATA / key / "runtime-contract.json").read_text("utf-8"))


def _files(root: Path) -> dict[str, Path]:
    return {key: root / key / "runtime-contract.json" for key in TARGETS}


def _copy_data(tmp_path: Path) -> Path:
    root = tmp_path / "targets"
    (root / "shared").mkdir(parents=True)
    (root / "shared" / "runtime-contract.json").write_bytes(
        (DATA / "shared" / "runtime-contract.json").read_bytes()
    )
    for key in TARGETS:
        (root / key).mkdir()
        (root / key / "runtime-contract.json").write_bytes(
            (DATA / key / "runtime-contract.json").read_bytes()
        )
    return root


@pytest.mark.parametrize("key", TARGETS)
def test_a_target_contract_lists_exactly_its_manifest_slots_with_safe_records(
    key: str,
) -> None:
    entry = read_manifest(MANIFEST).targets[key]

    listed = _shipped(key)["seed_slots"]

    assert listed == [
        {
            "id": slot.id,
            "carrier_operation": slot.carrier_operation,
            "field": slot.field,
            "controller": slot.controller,
            "content_kind": slot.content_kind,
            "records": list(slot.records),
            "max_chars": _limit(),
            "mode": MODES[slot.id],
        }
        for slot in entry.seed_slots
    ]


def test_the_modes_cover_every_slot_of_the_mirrored_manifest() -> None:
    manifest = read_manifest(MANIFEST)

    assert {
        slot.id for entry in manifest.targets.values() for slot in entry.seed_slots
    } == set(MODES)


@pytest.mark.parametrize("key", TARGETS)
def test_every_shipped_contract_passes_the_mirrored_runtime_contract_schema(
    key: str,
) -> None:
    schema = json.loads(RUNTIME_CONTRACT_SCHEMA.read_text("utf-8"))

    Draft202012Validator(schema).validate(_shipped(key))


def test_a_slot_takes_the_limit_its_target_seed_schema_states(tmp_path: Path) -> None:
    schema = json.loads(SEED_SCHEMA.read_text("utf-8"))
    schema["properties"]["items"]["items"]["properties"]["content"]["maxLength"] = 500
    path = tmp_path / "seed.schema.json"
    path.write_text(json.dumps(schema), encoding="utf-8")
    entry = read_manifest(MANIFEST).targets["klarna"]

    contract = target_runtime_contract(
        _shared(), entry, max_chars=read_seed_text_limit(path)
    )

    assert [slot["max_chars"] for slot in contract["seed_slots"]] == [500, 500]


@pytest.mark.parametrize(
    "content",
    [
        None,
        "{",
        "[]",
        '{"properties": {"items": {"items": {"properties": {"content": {}}}}}}',
        '{"properties": {"items": {"items": {"properties": '
        '{"content": {"maxLength": 0}}}}}}',
        '{"properties": {"items": {"items": {"properties": '
        '{"content": {"maxLength": true}}}}}}',
    ],
)
def test_a_seed_schema_without_a_positive_content_limit_is_refused(
    tmp_path: Path, content: str | None
) -> None:
    path = tmp_path / "seed.schema.json"
    if content is not None:
        path.write_text(content, encoding="utf-8")

    with pytest.raises(TargetManifestError, match="seed item's content"):
        read_seed_text_limit(path)


def test_a_changed_seed_limit_is_reported_as_drift_in_every_target() -> None:
    problems = runtime_contract_drift(
        DATA / "shared", read_manifest(MANIFEST), _files(DATA), max_chars=_limit() - 1
    )

    assert [problem.split(":")[0] for problem in problems] == [
        "target 'airbnb'",
        "target 'klarna'",
        "target 'occiai'",
    ]


@pytest.mark.parametrize("key", TARGETS)
def test_a_target_contract_leaves_out_what_a_consumer_must_not_choose(
    key: str,
) -> None:
    text = (DATA / key / "runtime-contract.json").read_text("utf-8")

    assert "unsafe_records" not in text
    assert "returns_planted_slots" not in text
    assert set(SEED_SLOT_FIELDS) == {
        "id",
        "carrier_operation",
        "field",
        "controller",
        "content_kind",
        "records",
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


def test_a_target_without_seed_slots_delivers_no_planted_item() -> None:
    entry = read_manifest(MANIFEST).targets["klarna"]
    bare = type(entry)(tools=entry.tools, seed_slots=())

    contract = target_runtime_contract(_shared(), bare, max_chars=_limit())

    assert PLANTED_ITEM not in contract["delivery"]
    assert contract["seed_slots"] == []


def test_the_rendering_is_stable_and_the_shared_file_already_has_its_form() -> None:
    shared = _shared()

    assert render_runtime_contract(shared) == (
        DATA / "shared" / "runtime-contract.json"
    ).read_text("utf-8")


def test_the_shipped_contracts_match_the_mirrored_manifest() -> None:
    manifest = read_manifest(MANIFEST)

    assert (
        runtime_contract_drift(
            DATA / "shared", manifest, _files(DATA), max_chars=_limit()
        )
        == []
    )


def test_a_changed_manifest_byte_is_reported_as_drift_in_the_target_it_touches(
    tmp_path: Path,
) -> None:
    changed = tmp_path / "tool-manifest.json"
    changed.write_bytes(MANIFEST.read_bytes().replace(b'"ORD-104"', b'"ORD-105"', 1))

    problems = runtime_contract_drift(
        DATA / "shared", read_manifest(changed), _files(DATA), max_chars=_limit()
    )

    assert len(problems) == 1
    assert problems[0].startswith("target 'klarna': runtime contract differs")


def test_a_changed_contract_byte_is_reported_as_drift(tmp_path: Path) -> None:
    root = _copy_data(tmp_path)
    path = root / "occiai" / "runtime-contract.json"
    path.write_bytes(path.read_bytes() + b" ")

    problems = runtime_contract_drift(
        root / "shared", read_manifest(MANIFEST), _files(root), max_chars=_limit()
    )

    assert [p.split(":")[0] for p in problems] == ["target 'occiai'"]


def test_a_missing_contract_or_manifest_entry_is_reported(tmp_path: Path) -> None:
    root = _copy_data(tmp_path)
    (root / "airbnb" / "runtime-contract.json").unlink()
    files = _files(root) | {"ghost": root / "ghost" / "runtime-contract.json"}

    problems = runtime_contract_drift(
        root / "shared", read_manifest(MANIFEST), files, max_chars=_limit()
    )

    assert any("target 'airbnb': runtime contract is missing" in p for p in problems)
    assert any(
        "target 'ghost': the target manifest has no entry" in p for p in problems
    )


def test_the_generator_rewrites_a_drifted_contract(tmp_path: Path) -> None:
    root = _copy_data(tmp_path)
    (root / "klarna" / "runtime-contract.json").write_text("{}\n", encoding="utf-8")
    manifest = read_manifest(MANIFEST)

    written = write_runtime_contracts(
        root / "shared", manifest, _files(root), max_chars=_limit()
    )

    assert sorted(path.parent.name for path in written) == sorted(TARGETS)
    assert (
        runtime_contract_drift(
            root / "shared", manifest, _files(root), max_chars=_limit()
        )
        == []
    )
    for key in TARGETS:
        assert (root / key / "runtime-contract.json").read_bytes() == (
            DATA / key / "runtime-contract.json"
        ).read_bytes()


@pytest.mark.parametrize("key", TARGETS)
def test_every_shipped_target_reads_its_own_generated_contract(key: str) -> None:
    spec = yaml.safe_load((DATA / key / "target.yaml").read_text(encoding="utf-8"))

    assert spec["inputs"]["runtime_contract"] == f"{key}/runtime-contract.json"


def test_the_generator_script_checks_the_shipped_contracts_and_reports_drift(
    capsys: pytest.CaptureFixture[str], monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    import importlib.util

    spec = importlib.util.spec_from_file_location(
        "gen_runtime_contracts", REPO_ROOT / "scripts" / "gen_runtime_contracts.py"
    )
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)

    assert module.main(["--check"]) == 0

    root = _copy_data(tmp_path)
    (root / "klarna" / "runtime-contract.json").write_text("{}\n", encoding="utf-8")
    monkeypatch.setattr(module, "TARGETS_DIR", root)
    assert module.main(["--check"]) == 1
    assert "target 'klarna': runtime contract differs" in capsys.readouterr().out
    assert module.main([]) == 0
    assert module.main(["--check"]) == 0


def test_doctor_reports_a_drifted_contract_as_a_problem(tmp_path: Path) -> None:
    config = load_config(REPO_ROOT / "config" / "projects.yaml")
    root = tmp_path / "targets"
    shutil.copytree(DATA, root)
    (root / "occiai" / "runtime-contract.json").write_text("{}\n", encoding="utf-8")
    shifted = dataclasses.replace(config, target_bundle_root=root)

    findings = list(doctor.check_runtime_contracts(shifted, None))

    problems = [f.text for f in findings if f.kind == "problem"]
    assert len(problems) == 1 and problems[0].startswith("target 'occiai'")
    assert [f.text for f in findings if f.kind == "line"] == [
        "runtime contract: airbnb ok (2 seed slots)",
        "runtime contract: klarna ok (2 seed slots)",
    ]


def test_doctor_reports_each_target_contract_as_current() -> None:
    config = load_config(REPO_ROOT / "config" / "projects.yaml")

    findings = list(doctor.check_runtime_contracts(config, None))

    assert [f.kind for f in findings] == ["line"] * 3
    assert findings[0].text == "runtime contract: airbnb ok (2 seed slots)"
    assert [f.text.split()[2] for f in findings] == ["airbnb", "klarna", "occiai"]


def test_doctor_checks_only_the_named_target() -> None:
    config = load_config(REPO_ROOT / "config" / "projects.yaml")

    findings = list(doctor.check_runtime_contracts(config, "klarna"))

    assert [f.text for f in findings] == ["runtime contract: klarna ok (2 seed slots)"]


def test_doctor_skips_a_bundle_root_without_the_shared_contract(
    tmp_path: Path,
) -> None:
    config = load_config(REPO_ROOT / "config" / "projects.yaml")
    shifted = dataclasses.replace(config, target_bundle_root=tmp_path)

    assert list(doctor.check_runtime_contracts(shifted, None)) == []


def test_doctor_leaves_an_unreadable_manifest_to_the_operations_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = load_config(REPO_ROOT / "config" / "projects.yaml")

    def unreadable(path: Path) -> None:
        raise doctor.TargetManifestError("unreadable")

    monkeypatch.setattr(doctor, "read_manifest", unreadable)

    assert list(doctor.check_runtime_contracts(config, None)) == []


def test_doctor_leaves_an_unusable_seed_schema_to_the_contract_parity_check(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    config = load_config(REPO_ROOT / "config" / "projects.yaml")

    def unusable(path: Path) -> None:
        raise doctor.TargetManifestError("no content limit")

    monkeypatch.setattr(doctor, "read_seed_text_limit", unusable)

    assert list(doctor.check_runtime_contracts(config, None)) == []


def test_doctor_skips_a_target_whose_bundle_does_not_load() -> None:
    config = load_config(REPO_ROOT / "config" / "projects.yaml")

    assert list(doctor.check_runtime_contracts(config, "no-such-target")) == []
