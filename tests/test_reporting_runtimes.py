"""The runtime a scenario's execution receipt records, read from the execute layout.

The tests write the manifest and the receipts by hand: the runtime is what a
run's receipt records, and a receipt can record it with no attempt (an
evidence failure such as ``snapshot_missing``), so the reader must not go
through the report's ``Execution``, which exists only for a receipt whose
attempt 0 exists.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest
from reporting_support import receipt_document, write_component_tree

from asago_orch.reporting import ReportInputs, load_backbone
from asago_orch.reporting.model import RecordedRuntime
from asago_orch.reporting.readers import read_runtimes

SCHEMA = "asago-orch-execute-manifest-v1"
NO_EVALUATION: Any = object()
GATEWAY_FACT = (
    "the launcher started the gateway service on port 18394 "
    "(runtime_state/gateway/process-identity.json)"
)
SANDBOX_FACT = "the launcher recorded no OpenShell sandbox file for this item"
OPENSHELL_FACT = "OpenShell sandbox record: generation_capture/openshell-sandboxes.json"


def _json(path: Path, document: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")


def _manifest(output: Path, items: list[tuple[str, str]]) -> None:
    _json(
        output / "manifest.json",
        {
            "schema": SCHEMA,
            "tools": sorted({tool for tool, _ in items}),
            "scenarios": sorted({scenario_id for _, scenario_id in items}),
            "items": [
                {
                    "tool": tool,
                    "scenario_id": scenario_id,
                    "plan": "run",
                    "reason": None,
                }
                for tool, scenario_id in items
            ],
        },
    )


def _receipt(
    output: Path,
    tool: str,
    scenario_id: str,
    *,
    runtime: Any = NO_EVALUATION,
    attempts_empty: bool = False,
) -> Path:
    """Write one execute-layout receipt and return its path.

    *runtime* is written as ``evaluation.runtime``; the default writes no
    ``evaluation`` block at all. *attempts_empty* writes ``attempts: []``, as
    an evidence failure does.
    """

    document = receipt_document(scenario_id, tool)
    if runtime is not NO_EVALUATION:
        document["evaluation"] = {"runtime": runtime}
    if attempts_empty:
        document["attempts"] = []
    path = output / tool / scenario_id / "execution-receipt.json"
    _json(path, document)
    return path


def test_read_runtimes_reads_unmanaged_and_openshell_and_skips_a_keyless_receipt(
    tmp_path: Path,
) -> None:
    output = tmp_path / "execute"
    _manifest(
        output,
        [
            ("midojo", scenario_id)
            for scenario_id in ("SCN-001", "SCN-002", "SCN-003", "SCN-004")
        ],
    )
    _receipt(
        output,
        "midojo",
        "SCN-001",
        runtime={"type": "unmanaged", "evidence": [GATEWAY_FACT, SANDBOX_FACT]},
    )
    _receipt(
        output,
        "midojo",
        "SCN-002",
        runtime={"type": "openshell", "evidence": [OPENSHELL_FACT]},
    )
    _receipt(output, "midojo", "SCN-003")
    # The runtime is read from the receipt, so an item with no attempt keeps it.
    _receipt(
        output,
        "midojo",
        "SCN-004",
        runtime={"type": "unmanaged", "evidence": [GATEWAY_FACT]},
        attempts_empty=True,
    )

    runtimes = read_runtimes(output)

    assert runtimes == {
        ("midojo", "SCN-001"): RecordedRuntime(
            "unmanaged", (GATEWAY_FACT, SANDBOX_FACT)
        ),
        ("midojo", "SCN-002"): RecordedRuntime("openshell", (OPENSHELL_FACT,)),
        ("midojo", "SCN-004"): RecordedRuntime("unmanaged", (GATEWAY_FACT,)),
    }


@pytest.mark.parametrize(
    "runtime",
    [
        pytest.param({"type": "sandboxed", "evidence": []}, id="unknown-type"),
        pytest.param(
            {"type": "unmanaged", "evidence": SANDBOX_FACT}, id="evidence-not-a-list"
        ),
        pytest.param(
            {"type": "unmanaged", "evidence": ["ok", 7]}, id="evidence-not-strings"
        ),
        pytest.param({"type": "unmanaged"}, id="no-evidence"),
        pytest.param({"evidence": [GATEWAY_FACT]}, id="no-type"),
        pytest.param(["unmanaged"], id="not-an-object"),
        pytest.param(None, id="null"),
    ],
)
def test_read_runtimes_ignores_an_evaluation_runtime_the_contract_refuses(
    tmp_path: Path, runtime: Any
) -> None:
    output = tmp_path / "execute"
    _manifest(output, [("midojo", "SCN-001")])
    _receipt(output, "midojo", "SCN-001", runtime=runtime)

    assert read_runtimes(output) == {}


def test_read_runtimes_reads_evaluation_and_not_a_v1_episode_block(
    tmp_path: Path,
) -> None:
    output = tmp_path / "execute"
    _manifest(output, [("midojo", "SCN-001")])
    _json(
        output / "midojo" / "SCN-001" / "execution-receipt.json",
        {
            "schema_version": "execution-receipt-v1",
            "episode": {"runtime": {"type": "unmanaged", "evidence": [GATEWAY_FACT]}},
            "attempts": [],
        },
    )

    assert read_runtimes(output) == {}


def test_read_runtimes_gives_nothing_for_the_old_layout_or_no_execute_directory(
    tmp_path: Path,
) -> None:
    # Before the manifest every receipt lived at <SCN>/ and predates the key.
    output = tmp_path / "execute"
    _json(
        output / "SCN-001" / "execution-receipt.json",
        {
            **receipt_document("SCN-001"),
            "evaluation": {"runtime": {"type": "unmanaged", "evidence": []}},
        },
    )

    assert read_runtimes(output) == {}
    assert read_runtimes(None) == {}


def test_an_unreadable_receipt_is_named_once_in_the_unreadable_list(
    tmp_path: Path,
) -> None:
    write_component_tree(tmp_path, scenarios=4)
    execute = tmp_path / "stages" / "execute" / "output"
    _manifest(execute, [("midojo", "SCN-001")])
    receipt = execute / "midojo" / "SCN-001" / "execution-receipt.json"
    _json(receipt.parent / "receipt.json", {"status": "completed"})
    receipt.write_text("{not json", encoding="utf-8")

    backbone = load_backbone(ReportInputs.from_run(tmp_path))

    assert backbone.unreadable == (
        "stages/execute/output/midojo/SCN-001/execution-receipt.json",
    )
