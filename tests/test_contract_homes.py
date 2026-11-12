"""Orch keeps no copy of a contract an installed package ships.

``config/projects.yaml`` names each contract orch copies, plus that contract's
authority, so ``asago-orch doctor`` can compare the two locks. Orch writes
``execution-receipt`` and reads a recorded ``tool-bundle`` through
``asago_bundle_core``, so it keeps no copy of either. The shared core ships
``scenario-handoff``, which orch only passes through.
"""

from __future__ import annotations

from pathlib import Path

import pytest

from asago_orch.config import ProjectsConfig, load_config
from asago_orch.run import execution_receipt

_REPO = Path(__file__).resolve().parents[1]
# The contracts orch no longer copies, because a package ships them.
_SHIPPED = ("execution-receipt", "scenario-handoff", "tool-bundle")
# Each contract orch still holds, as (authority, *repositories holding a copy).
_KEPT = {
    "attack-flow": ("producer", "orch"),
    "model-profile": ("producer", "consumer", "orch"),
    "policy-coverage": ("producer", "orch"),
    "runtime-context": ("consumer", "orch"),
    "target-profile": ("producer", "consumer"),
    "tool-call-condition": ("producer", "consumer"),
}


@pytest.fixture
def config() -> ProjectsConfig:
    return load_config(_REPO / "config" / "projects.yaml")


def test_orch_holds_only_the_contracts_no_package_ships() -> None:
    held = {
        path.name
        for path in (_REPO / "contracts").iterdir()
        if (path / "CONTRACT.lock").is_file()
    }

    assert held == {contract for contract, copies in _KEPT.items() if "orch" in copies}
    for contract in _SHIPPED:
        assert not (path := _REPO / "contracts" / contract).exists(), path


def test_the_registry_names_the_copies_orch_keeps_and_no_other(
    config: ProjectsConfig,
) -> None:
    assert {
        contract.id: (
            contract.authority.repository,
            *(mirror.repository for mirror in contract.mirrors),
        )
        for contract in config.contracts
    } == _KEPT
    for contract in _SHIPPED:
        assert contract not in {entry.id for entry in config.contracts}


def test_every_copy_the_registry_names_is_a_directory() -> None:
    for contract, copies in _KEPT.items():
        if "orch" in copies:
            assert (_REPO / "contracts" / contract / "CONTRACT.lock").is_file(), (
                contract
            )


def test_the_packages_write_the_contracts_orch_stamps() -> None:
    from asago_bundle_core.receipt_contract import write_receipt

    assert execution_receipt.write_receipt is write_receipt
