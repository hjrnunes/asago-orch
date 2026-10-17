"""The report-kit contract: the lock names every kit file with its digest.

The producer is the authority for its ``report_kit/`` directory; orch and the
consumer mirror it byte for byte, and doctor compares the copies.
"""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from asago_orch import report_kit as kit
from asago_orch.config import load_config

KIT = Path(kit.__file__).parent
LOCK = KIT / "CONTRACT.lock"
REPO_ROOT = Path(__file__).resolve().parents[1]


def _kit_files() -> set[str]:
    return {
        path.name
        for path in KIT.iterdir()
        if path.is_file()
        and path.name != "CONTRACT.lock"
        and not path.name.startswith(".")
    }


def test_the_lock_names_the_kit_and_its_authority() -> None:
    document = json.loads(LOCK.read_text(encoding="utf-8"))

    assert document["authority"] == "asago-scenario-generator"
    assert document["contract"] == "report-kit"
    assert document["schema_version"] == kit.KIT_VERSION


def test_the_lock_lists_every_kit_file_with_its_digest() -> None:
    files = json.loads(LOCK.read_text(encoding="utf-8"))["files"]

    assert (
        set(files)
        == _kit_files()
        == {
            "__init__.py",
            "catalog.html",
            "kit.css",
            "kit.js",
            "stage-summary-v1.schema.json",
        }
    )
    for name, digest in files.items():
        assert digest == hashlib.sha256((KIT / name).read_bytes()).hexdigest(), name


def test_the_config_registers_the_kit_with_the_producer_as_authority_and_two_mirrors():
    config = load_config(REPO_ROOT / "config" / "projects.yaml")
    contract = next(c for c in config.contracts if c.id == "report-kit")
    packages = {
        "producer": "asago_scenario_generator",
        "orch": "asago_orch",
        "consumer": "asago_artifact_generator",
    }

    assert contract.authority.repository == "producer"
    assert [m.repository for m in contract.mirrors] == ["orch", "consumer"]
    assert contract.mirrors[0].root.resolve() == KIT.resolve()
    for endpoint in (contract.authority, *contract.mirrors):
        root = config.repository(endpoint.repository).path
        package = packages[endpoint.repository]
        assert endpoint.root == root / "src" / package / "report_kit"
        assert endpoint.lock == endpoint.root / "CONTRACT.lock"
