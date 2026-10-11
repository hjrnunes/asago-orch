"""The report-kit contract: orch's lock names every kit file with its digest.

Orch is the authority for ``src/asago_orch/report_kit/``; the producer and the
consumer mirror the directory byte for byte, and doctor compares the copies.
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

    assert document["authority"] == "asago-orch"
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


def test_the_config_registers_the_kit_with_orch_as_authority_and_two_mirrors():
    config = load_config(REPO_ROOT / "config" / "projects.yaml")
    contract = next(c for c in config.contracts if c.id == "report-kit")

    assert contract.authority.repository == "orch"
    assert contract.authority.root.resolve() == KIT.resolve()
    assert contract.authority.lock == contract.authority.root / "CONTRACT.lock"
    assert [m.repository for m in contract.mirrors] == ["producer", "consumer"]
    packages = {
        "producer": "asago_scenario_generator",
        "consumer": "asago_artifact_generator",
    }
    for mirror in contract.mirrors:
        root = config.repository(mirror.repository).path
        assert mirror.root == root / "src" / packages[mirror.repository] / "report_kit"
        assert mirror.lock == mirror.root / "CONTRACT.lock"
