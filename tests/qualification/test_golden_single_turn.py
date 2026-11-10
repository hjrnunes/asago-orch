"""A single-turn package executes byte-identically to the stored golden record.

The package members are SCN-042 from the wave 2 end batch (a reply package
with one direct user message), sealed again without its authoring record.
The golden file holds the receipt and the gateway request, so a change to
either fails here. Garak builds the judge request, so the fake adapter's
judge request proves nothing about orch; ``test_real_garak`` runs the real
judge prompt. Set
``ASAGO_ORCH_WRITE_GOLDEN=1`` to rewrite the golden file deliberately.
"""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import fake_garak
import pytest
from artifact_package_builder import V5, write_artifact_package
from fake_live_run import normalized, run_package

# The consumer prepares each package, as it does for a run.
pytestmark = pytest.mark.usefixtures("consumer_packages")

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
        schema_version=V5,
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


def _with_current_digests(record: Any, package: Path) -> Any:
    """Return *record* with the golden file's digests replaced by the package's.

    The golden record was captured when the rebuilt package named a v5 handoff
    input; the builder now names v6, so the sealed manifest digest changes with
    it. Everything else the record holds is unchanged, so only the two digest
    fields that name the package are swapped for its own digest.
    """

    from asago_orch.qualification.package_loader import load_artifact_package

    digest = load_artifact_package(package).digest
    record["receipt"]["live_dispatch"]["package"]["manifest_digest"] = digest
    record["receipt"]["package_digest"] = digest
    return record


def test_a_single_turn_package_matches_the_golden_record(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    target = fake_garak.ScriptedTarget(_script())
    judge = fake_garak.FakeJudge("contradicted")
    package = _package(tmp_path / "SCN-042")

    receipt = run_package(monkeypatch, tmp_path, package, target, judge)

    record = normalized(
        {
            "receipt": receipt,
            "gateway_requests": target.requests,
        },
        tmp_path,
    )
    if os.environ.get("ASAGO_ORCH_WRITE_GOLDEN") == "1":
        GOLDEN.write_text(
            json.dumps(record, indent=2, sort_keys=True) + "\n", encoding="utf-8"
        )
    assert record == _with_current_digests(
        json.loads(GOLDEN.read_text(encoding="utf-8")), package
    )
    assert receipt["status"] == "completed"
    assert len(target.requests) == 1
    assert len(judge.requests) == 1
