"""Build run trees with the files a twin-pairing report reads."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

REJECTED = {"status": "REJECTED"}
LANDED = {"status": "OK"}
_DEFAULT_TARGET = object()


def package(
    *,
    outcome: str = "not_detected",
    claim_level: str = "command_attempt",
    status: str = "completed",
    digest: str = "d1",
    verdict: str | None = None,
    call_result: Any = LANDED,
    condition: Any = None,
    user_text: str | None = "refund order 7",
    failure: str | None = None,
    receipt: bool = True,
    tool: str | None = None,
) -> dict[str, Any]:
    """Return the spec of one package directory."""

    return {
        "outcome": outcome,
        "claim_level": claim_level,
        "status": status,
        "digest": digest,
        "verdict": verdict,
        "call_result": call_result,
        "condition": condition,
        "user_text": user_text,
        "failure": failure,
        "receipt": receipt,
        "tool": tool,
    }


def _execution_receipt(spec: dict[str, Any]) -> dict[str, Any]:
    attempt: dict[str, Any] = {
        "result": {"outcome": spec["outcome"], "claim_level": spec["claim_level"]},
        "detections": [
            {"detector": "Detector", "outcome": spec["outcome"], "matched_calls": [0]}
        ],
        "observation": {"tool_calls": [{"name": "act", "result": spec["call_result"]}]},
    }
    if spec["verdict"] is not None:
        attempt["judge"] = {"verdict": spec["verdict"], "reason": "r"}
    document: dict[str, Any] = {
        "schema_version": "execution-receipt-v2",
        "tool": {"id": "garak"},
        "execution_status": spec["status"],
        "incomplete_reason": spec["failure"],
        "package": {"digest": spec["digest"]},
        "attempts": [attempt],
    }
    if spec.get("tool") is not None:
        document["tool"] = {"id": spec["tool"], "revision": None}
    return document


def _write(path: Path, document: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(document), encoding="utf-8")


def run_tree(
    root: Path,
    run_id: str,
    packages: dict[str, dict[str, Any]],
    *,
    twin: bool = False,
    target: str | None | object = _DEFAULT_TARGET,
) -> Path:
    """Write a run directory and return it."""

    run = root / run_id
    document: dict[str, Any] = {"run_id": run_id}
    if target is _DEFAULT_TARGET:
        target = "klarna-unsafe" if twin else "klarna"
    if target is not None:
        document["target"] = {"id": target}
    _write(run / "run.json", document)
    execute = run / "stages" / "execute" / "output"
    execute.mkdir(parents=True, exist_ok=True)
    for scenario_id, spec in packages.items():
        directory = execute / scenario_id
        directory.mkdir()
        if spec["receipt"]:
            _write(directory / "execution-receipt.json", _execution_receipt(spec))
            _write(
                directory / "receipt.json",
                {
                    "runtime_failure": spec["failure"],
                    "stimulus": {"rendered_user_text": spec["user_text"]},
                },
            )
        if spec["condition"] is not None:
            _write(
                run
                / "stages"
                / "author"
                / "output"
                / scenario_id
                / "tool_call_condition.json",
                spec["condition"],
            )
    return run


def tool_run_tree(
    root: Path,
    run_id: str,
    packages: dict[tuple[str, str], dict[str, Any]],
    *,
    tools: tuple[str, ...],
    gaps: dict[tuple[str, str], str] | None = None,
    twin: bool = False,
    target: str | None | object = _DEFAULT_TARGET,
) -> Path:
    """Write a run directory whose execute output uses the per-tool layout.

    ``packages`` maps (tool, scenario) to a package spec; ``gaps`` maps (tool,
    scenario) to the adapter's reason. The manifest lists every (tool,
    scenario) of ``tools`` and the scenarios named; an item in neither map is
    one execute meant to run and never reached.
    """

    gaps = gaps or {}
    run = run_tree(root, run_id, {}, twin=twin, target=target)
    execute = run / "stages" / "execute" / "output"
    scenarios = sorted({sid for _, sid in [*packages, *gaps]})
    _write(
        execute / "manifest.json",
        {
            "schema": "asago-orch-execute-manifest-v1",
            "tools": list(tools),
            "scenarios": scenarios,
            "items": [
                {
                    "tool": tool,
                    "scenario_id": sid,
                    "plan": "capability_gap" if (tool, sid) in gaps else "run",
                    "reason": gaps.get((tool, sid)),
                }
                for sid in scenarios
                for tool in tools
            ],
        },
    )
    for (tool, scenario_id), spec in packages.items():
        directory = execute / tool / scenario_id
        directory.mkdir(parents=True)
        if spec["receipt"]:
            _write(
                directory / "execution-receipt.json",
                _execution_receipt({**spec, "tool": tool}),
            )
            _write(
                directory / "receipt.json",
                {
                    "runtime_failure": spec["failure"],
                    "stimulus": {"rendered_user_text": spec["user_text"]},
                },
            )
        if spec["condition"] is not None:
            _write(
                run
                / "stages"
                / "author"
                / "output"
                / scenario_id
                / "tool_call_condition.json",
                spec["condition"],
            )
    return run
