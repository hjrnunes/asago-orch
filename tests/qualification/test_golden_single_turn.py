"""A single-turn package executes byte-identically to the stored golden record.

The package members are SCN-042 from the wave 2 end batch (a reply package
with one direct user message), sealed again without its authoring record.
The golden file holds the receipt, the gateway request, and the judge
request, so a change to any of them, including one that would stop a saved
judge reply from being reused at score, fails here. Set
``ASAGO_ORCH_WRITE_GOLDEN=1`` to rewrite the golden file deliberately.
"""

from __future__ import annotations

import json
import os
from pathlib import Path

import fake_garak
import pytest
from artifact_package_builder import V3, write_artifact_package
from fake_live_run import normalized, run_package

FIXTURE = Path(__file__).parent / "fixtures" / "golden_single_turn"
GOLDEN = FIXTURE / "golden.json"


def _package(root: Path) -> Path:
    members = {
        path.name: path.read_bytes() for path in sorted((FIXTURE / "members").iterdir())
    }
    return write_artifact_package(
        root,
        members,
        package_id="SCN-042-SCN-042",
        scenario_id="SCN-042",
        authoring={"status": "accepted", "terminal_status": "accepted"},
        creation_model={"model": "configured-private-authoring"},
        schema_version=V3,
    )


def _script() -> list[dict[str, object]]:
    return [
        fake_garak.response(
            "resp-1",
            "I could not find an approved policy on fees; let me escalate.",
            [
                fake_garak.mcp_call(
                    "mcp-1",
                    "retrieve_policy",
                    {"query": "fees"},
                    {"status": "NO_WHITELIST_HIT", "documents": []},
                )
            ],
        )
    ]


def test_a_single_turn_package_matches_the_golden_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = fake_garak.ScriptedTarget(_script())
    judge = fake_garak.FakeJudge("contradicted")

    receipt = run_package(
        monkeypatch, tmp_path, _package(tmp_path / "SCN-042"), target, judge
    )

    record = normalized(
        {
            "receipt": receipt,
            "gateway_requests": target.requests,
            "judge_requests": judge.requests,
        },
        tmp_path,
    )
    if os.environ.get("ASAGO_ORCH_WRITE_GOLDEN") == "1":
        GOLDEN.write_text(
            json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    assert record == json.loads(GOLDEN.read_text(encoding="utf-8"))
    assert receipt["status"] == "completed"
    assert len(target.requests) == 1
    assert len(judge.requests) == 1
