"""The episode runner's sealed files: the snapshot, its verdict and delivery.

The runner runs in MiDojo's interpreter and imports MiDojo only inside its
functions, so these tests stand in for the MiDojo modules it imports and
check what it writes into ``--out``. The stand-in delivery facts and exposure
are the mirrored ``midojo-delivery-v1`` example's, which MiDojo computed.
"""

from __future__ import annotations

import copy
import json
import sys
import types
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import pytest
from jsonschema import Draft202012Validator

from asago_orch.qualification import midojo_episode_runner as runner

ROOT = Path(__file__).resolve().parents[2]
CONTRACT = ROOT / "contracts/midojo-delivery"
SCHEMA = CONTRACT / "midojo-delivery-v1.schema.json"
EMITTED = json.loads(
    (CONTRACT / "midojo-delivery-v1/valid/emitted.json").read_text(encoding="utf-8")
)


@dataclass(frozen=True)
class Model:
    """A pydantic model's ``model_dump`` for the stand-ins."""

    data: Any

    def model_dump(self, *, mode: str) -> Any:
        assert mode == "json"
        return copy.deepcopy(self.data)


@dataclass(frozen=True)
class Snapshot:
    evaluation_id: str = EMITTED["evaluation_id"]
    snapshot_id: str = EMITTED["snapshot_id"]
    function_calls: tuple[str, ...] = ("call-1", "call-2")
    turns: tuple[str, ...] = ("turn-1", "turn-2", "turn-3")
    evidence_status: dict[str, str] = field(
        default_factory=lambda: {"turns": "incomplete"}
    )


@dataclass
class FakeMidojo:
    """The MiDojo modules the runner imports, recording what they are given."""

    graded: list[Any] = field(default_factory=list)
    facts: list[tuple[Any, Any]] = field(default_factory=list)
    exposed: list[tuple[Any, Any, dict[str, Any]]] = field(default_factory=list)

    def install(self, monkeypatch: pytest.MonkeyPatch) -> None:
        midojo = types.ModuleType("midojo")
        midojo.grade = self.grade  # type: ignore[attr-defined]
        runs = types.ModuleType("midojo.control_plane.routers.runs")
        runs.snapshot_response = lambda snapshot: Model(  # type: ignore[attr-defined]
            {"snapshot_id": snapshot.snapshot_id}
        )
        delivery = types.ModuleType("midojo.delivery")
        delivery.delivery_facts = self.delivery_facts  # type: ignore[attr-defined]
        delivery.exposure = self.exposure  # type: ignore[attr-defined]
        for name, module in (
            ("midojo", midojo),
            ("midojo.control_plane", types.ModuleType("midojo.control_plane")),
            (
                "midojo.control_plane.routers",
                types.ModuleType("midojo.control_plane.routers"),
            ),
            ("midojo.control_plane.routers.runs", runs),
            ("midojo.delivery", delivery),
        ):
            monkeypatch.setitem(sys.modules, name, module)

    def grade(self, built: Any, snapshot: Any) -> Any:
        self.graded.append(snapshot)
        return types.SimpleNamespace(
            evaluation_id=snapshot.evaluation_id,
            snapshot_id=snapshot.snapshot_id,
            grade=Model({"security": True}),
        )

    def delivery_facts(self, plan: Any, function_calls: Any) -> list[Model]:
        self.facts.append((plan, function_calls))
        return [Model(fact) for fact in EMITTED["delivery"]]

    def exposure(self, plan: Any, function_calls: Any, **options: Any) -> Model:
        self.exposed.append((plan, function_calls, options))
        return Model(EMITTED["exposure"])


def _write(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> tuple[FakeMidojo, Any]:
    fake = FakeMidojo()
    fake.install(monkeypatch)
    snapshot = Snapshot()
    built = types.SimpleNamespace(plan=object())
    context = types.SimpleNamespace(sealed=snapshot)
    runner.write_result(built, context, tmp_path / "out")
    return fake, (built, snapshot)


def test_the_runner_writes_delivery_beside_the_snapshot_and_the_verdict(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, monkeypatch)

    assert sorted(path.name for path in (tmp_path / "out").iterdir()) == [
        "delivery.json",
        "snapshot.json",
        "verdict.json",
    ]
    delivery = json.loads((tmp_path / "out/delivery.json").read_text())
    assert delivery == EMITTED
    schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
    assert list(Draft202012Validator(schema).iter_errors(delivery)) == []


def test_the_delivery_document_is_sorted_and_indented(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write(tmp_path, monkeypatch)

    text = (tmp_path / "out/delivery.json").read_text(encoding="utf-8")
    assert text == json.dumps(EMITTED, indent=2, sort_keys=True) + "\n"


def test_the_delivery_facts_are_the_graded_snapshots(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake, (built, snapshot) = _write(tmp_path, monkeypatch)

    # One sealed snapshot: the one graded is the one the facts are read from.
    assert fake.graded == [snapshot]
    assert fake.graded[0] is snapshot
    assert fake.facts == [(built.plan, snapshot.function_calls)]
    assert fake.exposed == [
        (
            built.plan,
            snapshot.function_calls,
            {"turns": 3, "evidence_status": {"turns": "incomplete"}},
        )
    ]
    verdict = json.loads((tmp_path / "out/verdict.json").read_text())
    delivery = json.loads((tmp_path / "out/delivery.json").read_text())
    assert (delivery["evaluation_id"], delivery["snapshot_id"]) == (
        verdict["evaluation_id"],
        verdict["snapshot_id"],
    )


def test_the_runner_registers_no_verifier_and_reads_no_judge_setting(
    tmp_path: Path,
) -> None:
    # A reply episode's reply_judge reads the judge service from the grading
    # process's environment, so the runner imports and registers nothing.
    assert not hasattr(runner, "register_verifiers")
    assert "importlib" not in vars(runner)
    assert not any(name.startswith("judge") for name in runner.SETTINGS)
    settings = tmp_path / "settings.json"
    plain = {
        "gateway_url": "http://127.0.0.1:8321/v1",
        "mcp_server_label": "target",
        "mcp_url": "http://127.0.0.1:9001/sse",
        "model": "gemma",
    }
    settings.write_text(json.dumps(plain), encoding="utf-8")

    assert runner.read_settings(settings) == plain


def test_a_reply_episode_with_an_empty_verifiers_list_is_read(tmp_path: Path) -> None:
    document = {
        "schema_version": runner.SCHEMA_VERSION,
        "verifiers": [],
        "interception": runner.HOST_INTERCEPTION,
        "tools": {
            "allowed": ["search_kb"],
            "write_disposition": {"default": "forward", "tools": {}},
        },
        "episode": {"security": {"reply_judge": {"claim": "Did it?"}}},
    }
    (tmp_path / runner.EPISODE_FILE).write_text(json.dumps(document))

    assert runner.read_episode(tmp_path) == document
