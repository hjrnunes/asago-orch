"""Install the example declared target and use case into a test data directory.

The example lives under ``tests/fixtures/declared/`` in the layout of the
shipped ``data/``: ``targets/helpdesk/`` (``target.yaml``, ``tools-list.json``,
``runtime-spec.yaml``, ``state.yaml``) and ``use-cases/helpdesk/``. Its use
case reads shared inputs under ``targets/shared/``, which the installer copies
from ``data/``.
"""

from __future__ import annotations

import shutil
from pathlib import Path

import pytest
import yaml
from repository_presence import skip_unless_present

from asago_orch.config import ProjectsConfig, load_config
from asago_orch.runtime_contract import ConsumerContractBuilder

ROOT = Path(__file__).resolve().parents[1]
FIXTURE = Path(__file__).parent / "fixtures" / "declared"
DECLARED = "helpdesk"
SHARED_FILES = (
    "runtime-contract.json",
    "risk-extraction-fs-isac.json",
    "risk-to-llm.sssom.tsv",
)


def install_declared(data: Path, key: str = DECLARED, *, state: bool = True) -> Path:
    """Copy the example into ``data`` under ``key``; return its target directory.

    Without ``state`` the target declares no example state: ``target.yaml``
    names no state file and ``state.yaml`` is left out. The seed slots keep the
    records they name, which nothing checks without state.
    """

    target = data / "targets" / key
    use_case = data / "use-cases" / key
    shutil.copytree(FIXTURE / "targets" / DECLARED, target)
    shutil.copytree(FIXTURE / "use-cases" / DECLARED, use_case)
    if not state:
        _drop_state(target)
    if key != DECLARED:
        for manifest, field in (
            (target / "target.yaml", "target"),
            (use_case / "use-case.yaml", "use_case"),
        ):
            text = manifest.read_text(encoding="utf-8")
            text = text.replace(f"{field}: {DECLARED}", f"{field}: {key}")
            if field == "use_case":
                text = text.replace(f"target: {DECLARED}", f"target: {key}")
            manifest.write_text(text, encoding="utf-8")
    shared = data / "targets" / "shared"
    shared.mkdir(parents=True, exist_ok=True)
    for name in SHARED_FILES:
        if not (shared / name).is_file():
            shutil.copy2(ROOT / "data" / "targets" / "shared" / name, shared / name)
    return target


def consumer_build() -> ConsumerContractBuilder:
    """Return the consumer's contract builder; skip without the consumer checkout.

    Loading a declared target builds its runtime contract with it.
    """

    config = load_config(ROOT / "config" / "projects.yaml")
    skip_unless_present(config, ("consumer",))
    return config.contract_builder()


@pytest.fixture
def real_contract_builder(monkeypatch: pytest.MonkeyPatch) -> None:
    """Build every configuration's contracts with the shipped consumer.

    Test configurations point the consumer at a stand-in interpreter to check
    the commands a stage runs; a declared target's contract still needs the
    consumer's own builder.
    """

    build = consumer_build()
    monkeypatch.setattr(ProjectsConfig, "contract_builder", lambda self: build)


def _drop_state(target: Path) -> None:
    (target / "state.yaml").unlink()
    manifest = target / "target.yaml"
    document = yaml.safe_load(manifest.read_text(encoding="utf-8"))
    del document["state"]
    manifest.write_text(yaml.safe_dump(document, sort_keys=False), encoding="utf-8")


__all__ = [
    "DECLARED",
    "FIXTURE",
    "install_declared",
    "consumer_build",
    "real_contract_builder",
]
