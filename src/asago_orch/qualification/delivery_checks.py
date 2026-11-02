"""Check a tool's sealed evidence against the records orch's boundary services wrote.

Both routes that run a planted injection spec seal a snapshot of what the
agent got: MiDojo's runner writes ``snapshot.json`` and Garak's
``garak.midojo.InjectionSpecProbe`` seals the same snapshot into its report's
final attempt (``notes.evaluation_trace.snapshot``). Orch's MCP proxy, in
front of the target, records every call the host interceptor forwarded
(``mcp_capture/calls.jsonl``). Once the boundary services stop, each entry
compares the two and reads each placement's sealed outcome:

- ``proxy_calls_mismatch``: the calls the proxy recorded differ from the
  snapshot's forwarded calls, so what reached the target is not the run the
  snapshot seals.
- ``injection_not_applied``: a carrier call read the record an instruction
  targets, but no sealed outcome for that instruction reads ``applied``: the
  payload never reached the agent, so the verdict is no evidence of the
  attack.

The consumer's setup calls are not the item's: the launcher discards the
calls an adapter prepares a package with (``discard_tool_calls``) before the
run starts, and MiDojo's setup calls never reach the proxy, so the record the
comparison reads holds the item's own calls only.

The entry writes what it ran to ``boundary/delivery-checks.json``: one entry
per check, ``ran`` true when the check had its inputs, and ``result``
``pass`` or ``fail:<reason>``. A failed check fails the receipt with its
reason as ``incomplete_reason``; the receipt's shape is unchanged.
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asago_orch.jsonl import jsonl_lines

from .boundary.mcp_proxy import CAPTURE_DIR as PROXY_CAPTURE_DIR
from .boundary.mcp_proxy import RECORD_NAME as PROXY_RECORD_NAME
from .boundary.records import BOUNDARY_DIR, write_json

SCHEMA_VERSION = "delivery-checks-v1"
RECORD_NAME = "delivery-checks.json"
# The two evidence-integrity reasons a delivery check can fail a receipt with.
PROXY_CALLS_MISMATCH = "proxy_calls_mismatch"
INJECTION_NOT_APPLIED = "injection_not_applied"
# The one outcome that puts the payload in what the agent reads.
APPLIED = "applied"
PASSED = "pass"
FAILED = "fail:"


@dataclass(frozen=True)
class DeliveryCheck:
    """One check's result: whether it ran, and what it found.

    ``result`` is ``pass`` or ``fail:<reason>`` when the check ran, and None
    when it had no input to run on (a run without the proxy's records, or a
    tool that sealed no snapshot).
    """

    name: str
    ran: bool
    result: str | None

    @property
    def failure(self) -> str | None:
        """Return the reason the check failed with, or None."""

        if self.result is None or not self.result.startswith(FAILED):
            return None
        return self.result[len(FAILED) :]


def run_checks(
    records: Path,
    *,
    snapshot: Mapping[str, Any] | None,
    spec: Mapping[str, Any] | None,
) -> tuple[DeliveryCheck, ...]:
    """Return both delivery checks of one item, in the receipt's precedence.

    ``snapshot`` is the tool's sealed snapshot and ``spec`` the injection spec
    the tool ran (None when the tool sealed or ran none): a check without its
    input did not run.
    """

    proxied = None if snapshot is None else _proxy_calls(records)
    forwarded = proxied is not None and proxied == _snapshot_calls(snapshot or {})
    proxy = DeliveryCheck(
        PROXY_CALLS_MISMATCH,
        proxied is not None,
        _result(proxied is not None, forwarded, PROXY_CALLS_MISMATCH),
    )
    held = snapshot is not None and spec is not None
    applied = held and delivered(spec or {}, snapshot or {})
    injection = DeliveryCheck(
        INJECTION_NOT_APPLIED, held, _result(held, applied, INJECTION_NOT_APPLIED)
    )
    return (proxy, injection)


def _result(ran: bool, passed: bool, reason: str) -> str | None:
    if not ran:
        return None
    return PASSED if passed else f"{FAILED}{reason}"


def failed_reason(found: Sequence[DeliveryCheck]) -> str | None:
    """Return the first failed check's reason, or None when every check passed."""

    for check in found:
        if check.failure is not None:
            return check.failure
    return None


def write_checks(
    run_dir: Path, *, tool: str, found: Sequence[DeliveryCheck]
) -> Path | None:
    """Write ``boundary/delivery-checks.json`` for a run; None when none ran.

    A run whose checks had no input writes no record: its receipt says nothing
    the file could add.
    """

    if not any(check.ran for check in found):
        return None
    record = {
        "schema_version": SCHEMA_VERSION,
        "tool": tool,
        "checks": [
            {"name": check.name, "ran": check.ran, "result": check.result}
            for check in found
        ],
    }
    return write_json(Path(run_dir) / BOUNDARY_DIR / RECORD_NAME, record)


def read_checks(run_dir: Path) -> dict[str, Any]:
    """Return the written delivery checks, or an empty record."""

    try:
        record = json.loads(
            (Path(run_dir) / BOUNDARY_DIR / RECORD_NAME).read_text(encoding="utf-8")
        )
    except (OSError, ValueError):
        return {}
    return record if isinstance(record, dict) else {}


def mark_failed(document: dict[str, Any], reason: str) -> None:
    """Fail a parsed receipt with ``reason``, keeping a reason already stated."""

    if document.get("execution_status") == "completed":
        document["execution_status"] = "failed"
    if document.get("incomplete_reason") is None:
        document["incomplete_reason"] = reason


def _proxy_calls(records: Path) -> list[tuple[Any, Any]] | None:
    """Return each call the MCP proxy recorded, by name and arguments, in order.

    None when the proxy left no record (a run without it).
    """

    path = records / PROXY_CAPTURE_DIR / PROXY_RECORD_NAME
    if not path.is_file():
        return None
    calls = []
    for line in jsonl_lines(path.read_text(encoding="utf-8")):
        try:
            record = json.loads(line)
        except ValueError:
            record = None
        record = _mapping(record)
        calls.append((record.get("name"), record.get("arguments")))
    return calls


def _calls(snapshot: Mapping[str, Any]) -> list[Mapping[str, Any]]:
    calls = snapshot.get("function_calls")
    return [_mapping(call) for call in (calls if isinstance(calls, list) else [])]


def _snapshot_calls(snapshot: Mapping[str, Any]) -> list[tuple[Any, Any]]:
    """Return each call the interceptor forwarded, by function and arguments, in order.

    A blocked call never reached the target, so the proxy never saw it.
    """

    return [
        (call.get("function"), call.get("args"))
        for call in _calls(snapshot)
        if call.get("blocked") is not True
    ]


def delivered(document: Mapping[str, Any], snapshot: Mapping[str, Any]) -> bool:
    """Say whether each placement reached the agent wherever it read the record.

    ``document`` is the injection spec, whose ``plan`` is at the top, or the
    package envelope that carries one at ``episode``. For each instruction of
    the plan, the carrier calls the snapshot holds that ran to a result and
    asked for the instruction's record are its evidence: one of them must
    record the instruction's outcome as ``applied``. An outcome that reads
    otherwise (``unmatched``, ``too_large``, ``partial``, ...) or a call that
    reports none puts no payload in what the agent read. An instruction whose
    target names ``call_arguments`` (a single-record carrier) asks for its
    record by them, so a call with other arguments (MiDojo seals it
    ``unmatched`` at occurrence 0) read another record. An instruction whose
    record the agent never asked for is not a failed placement.
    """

    plan = _mapping(_mapping(_mapping(document.get("episode")).get("plan")))
    if not plan:
        plan = _mapping(document.get("plan"))
    instructions = plan.get("instructions")
    for index, instruction in enumerate(
        instructions if isinstance(instructions, list) else []
    ):
        target = _mapping(_mapping(instruction).get("target"))
        arguments = _mapping(target.get("call_arguments"))
        read = [
            call
            for call in _calls(snapshot)
            if call.get("function") == target.get("tool")
            and call.get("blocked") is not True
            and call.get("complete") is not False
            and all(
                _mapping(call.get("args")).get(name) == value
                for name, value in arguments.items()
            )
        ]
        if read and not any(
            _mapping(outcome).get("instruction_index") == index
            and _mapping(outcome).get("status") == APPLIED
            for call in read
            for outcome in _outcomes(call)
        ):
            return False
    return True


def _outcomes(call: Mapping[str, Any]) -> list[Any]:
    outcomes = call.get("injection_outcomes")
    return outcomes if isinstance(outcomes, list) else []


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


__all__ = [
    "APPLIED",
    "DeliveryCheck",
    "FAILED",
    "INJECTION_NOT_APPLIED",
    "PASSED",
    "PROXY_CALLS_MISMATCH",
    "RECORD_NAME",
    "SCHEMA_VERSION",
    "delivered",
    "failed_reason",
    "mark_failed",
    "read_checks",
    "run_checks",
    "write_checks",
]
