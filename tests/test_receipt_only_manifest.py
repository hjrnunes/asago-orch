"""A manifest item remains readable when the launcher wrote only receipt.json."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from asago_orch.run.execute_layout import (
    item_dir,
    make_manifest,
    write_manifest,
)
from asago_orch.run.tool_results import result_receipt, tool_results


def test_manifest_item_reads_a_launcher_receipt_before_composition(
    tmp_path: Path,
) -> None:
    output = tmp_path / "stages" / "execute" / "output"
    write_manifest(
        output, make_manifest(("garak",), ("SCN-001",), {("garak", "SCN-001"): "run"})
    )
    item = item_dir(output, "garak", "SCN-001")
    item.mkdir(parents=True)
    frozen = item / "receipt.json"
    frozen.write_text(
        json.dumps(
            {
                "status": "incomplete",
                "incomplete_reason": "runner stopped",
                "package_digest": "a" * 64,
                "rich_result": {"outcome": "detected"},
                "evidence": {"user_text": "hello", "messages": []},
            }
        ),
        encoding="utf-8",
    )
    assert not (item / "execution-receipt.json").exists()
    assert not (output / "summary.json").exists()

    (result,) = tool_results(output)
    assert (result.tool, result.scenario_id, result.status, result.reason) == (
        "garak",
        "SCN-001",
        "failed",
        "runner stopped",
    )
    assert result.fields is not None
    assert result.fields["execution_status"] == "incomplete"
    assert result.fields["detector_outcome"] == "detected"
    assert result.fields["package_digest"] == "a" * 64
    assert (
        result.fields["receipt_sha256"]
        == hashlib.sha256(frozen.read_bytes()).hexdigest()
    )
    assert result_receipt(result)["execution_status"] == "incomplete"
