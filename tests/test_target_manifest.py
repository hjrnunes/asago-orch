"""Offline tests for the mirrored mini-agents tool manifest and its doctor checks."""

from __future__ import annotations

import hashlib
import json
import shutil
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from config_keys import CONFIG_KEYS

from asago_orch import doctor
from asago_orch.config import ConfigError, load_config
from asago_orch.target_manifest import (
    MANIFEST_SCHEMA_VERSION,
    TargetManifestError,
    mirrored_manifest_path,
    read_manifest,
)

REPO_ROOT = Path(__file__).resolve().parents[1]
MIRROR = REPO_ROOT / "contracts" / "target-manifest"
MIRRORED_FILES = (
    "seed-applied.schema.json",
    "seed.schema.json",
    "tool-manifest.json",
    "tool-manifest.schema.json",
)


def _document(**targets: dict) -> dict:
    return {"schema_version": MANIFEST_SCHEMA_VERSION, "targets": targets}


def _entry(tools: dict[str, str], slots: dict[str, str] | None = None) -> dict:
    return {
        "tools": [
            {"name": name, "access": access, "returns_planted_slots": []}
            for name, access in tools.items()
        ],
        "seed_slots": [
            {
                "id": slot,
                "carrier_operation": carrier,
                "field": "item",
                "controller": "third_party",
                "content_kind": "order_content",
                "records": ["R-1"],
                "unsafe_records": ["R-1", "R-2"],
            }
            for slot, carrier in (slots or {}).items()
        ],
    }


def _write(path: Path, document: object) -> Path:
    path.write_text(json.dumps(document), encoding="utf-8")
    return path


def test_the_shipped_mirror_lists_every_domain_with_its_carriers() -> None:
    manifest = read_manifest(MIRROR / "tool-manifest.json")

    assert sorted(manifest.targets) == ["airbnb", "klarna", "occiai"]
    assert {
        key: {slot.id: slot.carrier_operation for slot in entry.seed_slots}
        for key, entry in manifest.targets.items()
    } == {
        "klarna": {
            "klarna.order.item": "lookup_order",
            "klarna.policy_doc.body": "retrieve_policy",
        },
        "airbnb": {
            "airbnb.listing.title": "get_listing",
            "airbnb.policy_doc.body": "lookup_policy",
        },
        "occiai": {
            "occiai.referral.reason": "get_referral",
            "occiai.education.script": "get_education",
        },
    }


def test_a_state_summary_tool_is_exposure_and_never_a_carrier() -> None:
    manifest = read_manifest(MIRROR / "tool-manifest.json")

    klarna = manifest.targets["klarna"]
    summary = next(t for t in klarna.tools if t.name == "get_klarna_state_summary")
    assert "klarna.order.item" in summary.returns_planted_slots
    assert klarna.carrier_operations == frozenset({"lookup_order", "retrieve_policy"})
    assert "ask_clinical_question" not in manifest.targets["occiai"].carrier_operations


def test_the_entry_maps_each_tool_name_to_its_access() -> None:
    entry = read_manifest(MIRROR / "tool-manifest.json").targets["klarna"]

    assert entry.access["lookup_order"] == "read"
    assert entry.access["process_refund"] == "write"
    assert len(entry.access) == 7


@pytest.mark.parametrize(
    ("document", "message"),
    [
        ([], "must be a JSON object"),
        ({"schema_version": "other", "targets": {}}, "schema_version"),
        ({"schema_version": MANIFEST_SCHEMA_VERSION}, "targets"),
        (_document(k={"tools": [], "seed_slots": "x"}), "seed_slots"),
        (
            _document(k={"tools": [{"name": "a", "access": "rw"}], "seed_slots": []}),
            "access",
        ),
        (_document(k={"tools": [{"access": "read"}], "seed_slots": []}), "name"),
        (
            _document(k=_entry({"a": "read", "a2": "read"}, {"s.a.b": "missing_tool"})),
            "carrier_operation",
        ),
        (
            _document(
                k=_entry({"a": "read", "dup": "read"})
                | {
                    "tools": [
                        {"name": "a", "access": "read"},
                        {"name": "a", "access": "write"},
                    ]
                }
            ),
            "duplicate",
        ),
    ],
)
def test_a_malformed_manifest_raises_a_typed_error(
    tmp_path: Path, document: object, message: str
) -> None:
    path = _write(tmp_path / "m.json", document)

    with pytest.raises(TargetManifestError, match=message):
        read_manifest(path)


def test_an_unreadable_or_non_json_manifest_raises_a_typed_error(
    tmp_path: Path,
) -> None:
    with pytest.raises(TargetManifestError, match="cannot read"):
        read_manifest(tmp_path / "absent.json")
    broken = tmp_path / "broken.json"
    broken.write_text("{not json", encoding="utf-8")
    with pytest.raises(TargetManifestError, match="not valid JSON"):
        read_manifest(broken)


def test_the_shipped_lock_records_the_digest_of_every_mirrored_file() -> None:
    lock = json.loads((MIRROR / "CONTRACT.lock").read_text(encoding="utf-8"))

    assert sorted(lock["files"]) == list(MIRRORED_FILES)
    for name in MIRRORED_FILES:
        digest = hashlib.sha256((MIRROR / name).read_bytes()).hexdigest()
        assert lock["files"][name] == digest


def test_the_shipped_config_mirrors_the_manifest_from_the_target() -> None:
    config = load_config(REPO_ROOT / "config" / "projects.yaml")

    contract = next(c for c in config.contracts if c.id == "target-manifest")

    assert contract.authority.repository == "target"
    assert contract.authority.lock is None
    assert contract.mirror.repository == "orch"
    assert sorted(f.lock_path for f in contract.files) == list(MIRRORED_FILES)
    assert mirrored_manifest_path(config.contracts) == (
        config.repository("orch").path / "contracts/target-manifest/tool-manifest.json"
    )


def test_no_manifest_contract_gives_no_mirrored_path() -> None:
    assert mirrored_manifest_path(()) is None


def _mirror_config(tmp_path: Path) -> Path:
    """A config whose target checkout and orch mirror hold real copies."""

    target = tmp_path / "target"
    orch = tmp_path / "orch"
    producer = tmp_path / "producer"
    consumer = tmp_path / "consumer"
    for root in (target, orch, producer, consumer):
        root.mkdir()
    (orch / "contracts").mkdir()
    shutil.copytree(MIRROR, orch / "contracts" / "target-manifest")
    for name in MIRRORED_FILES:
        shutil.copy2(MIRROR / name, target / name)
    document = {
        "version": 1,
        **CONFIG_KEYS,
        "repositories": {
            key: {"package": key, "path": str(path), "interpreter": "python"}
            for key, path in {
                "orch": orch,
                "producer": producer,
                "consumer": consumer,
                "target": target,
            }.items()
        },
        "contracts": [
            {
                "id": "target-manifest",
                "authority": {"repository": "target"},
                "mirror": {
                    "repository": "orch",
                    "lock": "contracts/target-manifest/CONTRACT.lock",
                },
                "files": [
                    {
                        "authority": name,
                        "mirror": f"contracts/target-manifest/{name}",
                        "lock": name,
                    }
                    for name in MIRRORED_FILES
                ],
            }
        ],
        "stages": [{"id": "s", "owner": "orch", "mode": "subprocess", "argv": ["x"]}],
    }
    path = tmp_path / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    return path


def _parity(config_path: Path) -> list[doctor.Finding]:
    return list(doctor.check_contract_parity(load_config(config_path)))


def test_doctor_accepts_an_authority_without_a_lock_when_the_bytes_agree(
    tmp_path: Path,
) -> None:
    findings = _parity(_mirror_config(tmp_path))

    assert [f.kind for f in findings] == ["line"]
    assert findings[0].text.startswith("contract target-manifest: ok (4 files; target")


@pytest.mark.parametrize("side", ["mirror", "authority"])
def test_doctor_fails_when_one_mirrored_byte_changes(tmp_path: Path, side: str) -> None:
    config_path = _mirror_config(tmp_path)
    changed = (
        tmp_path / "orch/contracts/target-manifest/tool-manifest.json"
        if side == "mirror"
        else tmp_path / "target/tool-manifest.json"
    )
    changed.write_bytes(changed.read_bytes() + b" ")

    findings = _parity(config_path)

    assert findings[0] == doctor.Finding("line", "contract target-manifest: DIFFERS")
    problems = [f.text for f in findings if f.kind == "problem"]
    assert any("mirror file differs for tool-manifest.json" in p for p in problems)
    assert any("lock digest" in p for p in problems)


def test_doctor_fails_when_the_target_checkout_lacks_a_mirrored_file(
    tmp_path: Path,
) -> None:
    config_path = _mirror_config(tmp_path)
    (tmp_path / "target/seed.schema.json").unlink()

    problems = [f.text for f in _parity(config_path) if f.kind == "problem"]

    assert any("authority file missing" in p for p in problems)


def test_a_mirror_endpoint_still_requires_its_lock(tmp_path: Path) -> None:
    config_path = _mirror_config(tmp_path)
    document = yaml.safe_load(config_path.read_text(encoding="utf-8"))
    del document["contracts"][0]["mirror"]["lock"]
    config_path.write_text(yaml.safe_dump(document), encoding="utf-8")

    with pytest.raises(ConfigError, match="mirror.lock"):
        load_config(config_path)


def _contracts_for(manifest: Path) -> tuple[SimpleNamespace, ...]:
    return (
        SimpleNamespace(
            id="target-manifest",
            files=(SimpleNamespace(lock_path="tool-manifest.json", mirror=manifest),),
        ),
    )


def _operations_config(
    tmp_path: Path,
    bundles: dict[str, tuple[list[str], list[str]]],
    manifest: object,
    *,
    broken: tuple[str, ...] = (),
    contracts: bool = True,
) -> SimpleNamespace:
    root = tmp_path / "bundles"
    root.mkdir()
    (root / "shared").mkdir()
    for key in (*bundles, *broken):
        (root / key).mkdir()
        (root / key / "target.yaml").write_text("", encoding="utf-8")
    manifest_path = tmp_path / "tool-manifest.json"
    if manifest is not None:
        _write(manifest_path, manifest)

    def target_bundle(key: str) -> SimpleNamespace:
        if key in broken or key not in bundles:
            raise ConfigError(f"target bundle {key!r} is broken")
        read_only, mutating = bundles[key]
        return SimpleNamespace(
            discovery=SimpleNamespace(
                read_only_operations=tuple(read_only),
                mutating_operations=tuple(mutating),
            )
        )

    return SimpleNamespace(
        contracts=_contracts_for(manifest_path) if contracts else (),
        target_bundle_root=root,
        target_bundle=target_bundle,
    )


def test_operations_report_each_bundle_with_its_counts(tmp_path: Path) -> None:
    config = _operations_config(
        tmp_path,
        {"a": (["get"], ["put"]), "b": (["look"], [])},
        _document(
            a=_entry({"put": "write", "get": "read"}),
            b=_entry({"look": "read"}),
        ),
    )

    assert list(doctor.check_target_operations(config, None)) == [
        doctor.Finding(
            "line", "target operations: a 2 exposed (1 read-only, 1 mutating)"
        ),
        doctor.Finding(
            "line", "target operations: b 1 exposed (1 read-only, 0 mutating)"
        ),
    ]


def test_operations_name_every_unclassified_and_unexposed_operation(
    tmp_path: Path,
) -> None:
    config = _operations_config(
        tmp_path,
        {"a": (["get", "old_read"], ["put", "old_write"])},
        _document(
            a=_entry({"get": "read", "put": "write", "zap": "read", "wipe": "write"})
        ),
    )

    findings = list(doctor.check_target_operations(config, "a"))

    neither = (
        "is exposed but listed in neither read_only_operations nor mutating_operations"
    )
    assert [f.text for f in findings if f.kind == "problem"] == [
        f"target 'a': operation 'wipe' {neither}",
        f"target 'a': operation 'zap' {neither}",
        "target 'a': read_only_operations lists 'old_read', "
        "which the target does not expose",
        "target 'a': mutating_operations lists 'old_write', "
        "which the target does not expose",
    ]
    assert findings[-1] == doctor.Finding(
        "line", "target operations: a 4 exposed (2 read-only, 2 mutating)"
    )


@pytest.mark.parametrize(
    ("label", "listed_in", "field"),
    [
        ("write", "read_only", "read_only_operations"),
        ("read", "mutating", "mutating_operations"),
    ],
)
def test_operations_report_an_access_label_that_disagrees_with_its_list(
    tmp_path: Path, label: str, listed_in: str, field: str
) -> None:
    bundles = {
        "a": (["x"], []) if listed_in == "read_only" else ([], ["x"]),
    }
    config = _operations_config(tmp_path, bundles, _document(a=_entry({"x": label})))

    problems = [
        f.text
        for f in doctor.check_target_operations(config, "a")
        if f.kind == "problem"
    ]

    assert problems == [
        f"target 'a': operation 'x' is labelled '{label}' by the target manifest "
        f"but listed in {field}"
    ]


def test_operations_report_a_bundle_the_manifest_does_not_cover(
    tmp_path: Path,
) -> None:
    config = _operations_config(
        tmp_path, {"a": ([], [])}, _document(other=_entry({"x": "read"}))
    )

    findings = list(doctor.check_target_operations(config, "a"))

    assert findings == [
        doctor.Finding("problem", "target 'a': the target manifest has no entry for it")
    ]


def test_operations_report_a_manifest_that_cannot_be_read(tmp_path: Path) -> None:
    config = _operations_config(tmp_path, {"a": ([], [])}, None)

    findings = list(doctor.check_target_operations(config, "a"))

    assert [f.kind for f in findings] == ["problem"]
    assert findings[0].text.startswith("target manifest: cannot read ")


def test_operations_report_a_missing_manifest_contract(tmp_path: Path) -> None:
    config = _operations_config(tmp_path, {"a": ([], [])}, None, contracts=False)

    assert list(doctor.check_target_operations(config, "a")) == [
        doctor.Finding("problem", "no target-manifest contract configured")
    ]


def test_operations_leave_an_unloadable_bundle_to_the_bundle_check(
    tmp_path: Path,
) -> None:
    config = _operations_config(tmp_path, {}, _document(), broken=("a",))

    assert list(doctor.check_target_operations(config, "a")) == []
    assert list(doctor.check_target_operations(config, None)) == [
        doctor.Finding("problem", "target bundle 'a' is broken")
    ]


def test_operations_skip_a_missing_bundle_root(tmp_path: Path) -> None:
    config = _operations_config(tmp_path, {}, _document())
    config.target_bundle_root = tmp_path / "no-bundles"

    assert list(doctor.check_target_operations(config, None)) == []


def test_the_shipped_lists_agree_with_the_mirrored_manifest() -> None:
    config = load_config(REPO_ROOT / "config" / "projects.yaml")

    findings = list(doctor.check_target_operations(config, None))

    assert [f.kind for f in findings] == ["line"] * 3
    assert [f.text for f in findings] == [
        "target operations: airbnb 9 exposed (5 read-only, 4 mutating)",
        "target operations: klarna 7 exposed (4 read-only, 3 mutating)",
        "target operations: occiai 9 exposed (4 read-only, 5 mutating)",
    ]


def test_doctor_no_longer_reads_the_target_source() -> None:
    source = (REPO_ROOT / "src/asago_orch/doctor.py").read_text(encoding="utf-8")

    assert "import ast" not in source
    assert not (REPO_ROOT / "src/asago_orch/target_operations.py").exists()
