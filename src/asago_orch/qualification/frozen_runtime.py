"""Generic authoring-free execution of an immutable artifact package."""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable
from dataclasses import dataclass
from enum import StrEnum
from pathlib import Path
from typing import Any

from .artifact_package_runtime import (
    ArtifactPackage,
    ArtifactPackageError,
    load_artifact_package,
)
from .evidence_adapter import adapt_generation_evidence
from .oracle import (
    REQUIRED_MEMBERS,
    detection_request,
    driver_name,
    driver_result,
    judge_summary,
    missing_detection_member,
)
from .package_view import PackageView, has_canonical_prerequisites
from .request_ledger import RequestLedger
from .runtime_bindings import (
    BindingError,
    RuntimeBinding,
    resolve_bindings,
    select_value,
    substitute_slots,
    validate_binding_declarations,
    validate_slot_references,
)
from .stimulus import sequential_user_turns


class FrozenExecutionStatus(StrEnum):
    COMPLETED = "completed"
    INCOMPLETE = "incomplete"
    FAILED = "failed"


@dataclass(frozen=True)
class FrozenExecution:
    status: FrozenExecutionStatus
    receipt: dict[str, Any]
    incomplete_reason: str | None = None


def execute_frozen_package(
    package: str | Path | ArtifactPackage,
    *,
    setup_dispatch: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    generation_dispatch: Callable[..., dict[str, Any]] | None = None,
    discovery_records: list[dict[str, Any]] | None = None,
    receipt_path: str | Path | None = None,
    service_identities: list[dict[str, Any]] | None = None,
    cleanup: Callable[[list[dict[str, Any]]], dict[str, Any]] | None = None,
    service_revisions: dict[str, Any] | None = None,
    port_probes: dict[int, bool] | None = None,
) -> FrozenExecution:
    """Run setup, bindings, prerequisites, and one generation with detection.

    ``generation_dispatch`` receives a ``detection`` block and returns the
    Garak ``detections`` with the generation; ``ToolCallCondition`` decides a
    ``command_attempt`` package and ``RubricJudge`` a ``reply`` package.
    Every dispatch ledger is updated before its injected transport is called.
    A package without its claim level's detection member fails before setup.
    A setup, binding or prerequisite failure returns an incomplete receipt and
    never invokes ``generation_dispatch``.
    """

    loaded = _load_frozen_package(package, discovery_records, receipt_path)
    if isinstance(loaded, FrozenExecution):
        return loaded
    members = PackageView(loaded).decode_all()
    run = _start_frozen_run(
        loaded,
        members,
        discovery_records=discovery_records,
        service_revisions=service_revisions,
        port_probes=port_probes,
        receipt_path=receipt_path,
    )
    receipt = run.receipt
    claim_level = members.claim_level
    if claim_level not in REQUIRED_MEMBERS:
        receipt["incomplete_reason"] = "observation_level_undeclared"
        receipt["runtime_failure"] = f"observation_level_unsupported:{claim_level}"
        return run.failed()
    missing = missing_detection_member(loaded, claim_level)
    if missing is not None:
        receipt["incomplete_reason"] = "detection_member_missing"
        receipt["runtime_failure"] = f"detection_member_missing:{missing}"
        return run.failed()
    judge_spec = loaded.json_member("judge.json")
    if isinstance(judge_spec, dict):
        receipt["static_facts"] = list(judge_spec.get("facts", []))
    prepared = _prepare_frozen_stimulus(run, members, setup_dispatch)
    if isinstance(prepared, FrozenExecution):
        return prepared
    setup_outputs, values, rendered = prepared

    receipt["stimulus"]["rendered_user_text"] = rendered["user_text"]
    receipt["stimulus"]["rendered_history"] = rendered.get("history", [])
    if generation_dispatch is None:
        return run.incomplete("generation_unavailable")
    detection = detection_request(loaded, claim_level, values)
    dispatched = _dispatch_generation(
        run, generation_dispatch, rendered, values, setup_outputs, detection
    )
    if isinstance(dispatched, FrozenExecution):
        return dispatched
    packet, detections = dispatched
    receipt["evidence"] = packet
    _record_detections(run, claim_level, detections)
    return run.finish(_cleanup_record(service_identities, cleanup))


def _load_frozen_package(
    package: str | Path | ArtifactPackage,
    discovery_records: list[dict[str, Any]] | None,
    receipt_path: str | Path | None,
) -> ArtifactPackage | FrozenExecution:
    """Return the verified package, or a failed execution with its receipt."""

    try:
        return (
            package
            if isinstance(package, ArtifactPackage)
            else load_artifact_package(package)
        )
    except (ArtifactPackageError, OSError, ValueError) as exc:
        receipt = _base_receipt(None, discovery_records)
        receipt["status"] = FrozenExecutionStatus.FAILED.value
        receipt["incomplete_reason"] = "package_invalid"
        receipt["runtime_failure"] = str(exc)
        _write_receipt(receipt_path, receipt)
        return FrozenExecution(FrozenExecutionStatus.FAILED, receipt, "package_invalid")


@dataclass
class _FrozenRun:
    """The receipt and ledgers shared by every phase of one execution."""

    loaded: ArtifactPackage
    receipt: dict[str, Any]
    setup_ledger: RequestLedger
    generation_ledger: RequestLedger
    command_ledger: RequestLedger
    judge_ledger: RequestLedger
    receipt_path: str | Path | None

    def incomplete(self, reason: str, *, error: str | None = None) -> FrozenExecution:
        receipt = self.receipt
        receipt["status"] = FrozenExecutionStatus.INCOMPLETE.value
        receipt["incomplete_reason"] = reason
        if error:
            receipt["runtime_failure"] = error
        receipt["runtime_status"] = "not_started"
        receipt["rich_result"] = None
        return self.finish(_cleanup_record(None, None), reason)

    def failed(self) -> FrozenExecution:
        self.receipt["status"] = FrozenExecutionStatus.FAILED.value
        return self.finish(_cleanup_record(None, None))

    def finish(
        self, cleanup: dict[str, Any], reason: str | None = None
    ) -> FrozenExecution:
        """Build the final receipt, write it, and return the execution."""

        receipt = build_receipt(
            self.receipt,
            (
                self.setup_ledger,
                self.generation_ledger,
                self.command_ledger,
                self.judge_ledger,
            ),
            cleanup,
        )
        _write_receipt(self.receipt_path, receipt)
        status = FrozenExecutionStatus(receipt["status"])
        return FrozenExecution(status, receipt, reason)


def _start_frozen_run(
    loaded: ArtifactPackage,
    members: PackageView,
    *,
    discovery_records: list[dict[str, Any]] | None,
    service_revisions: dict[str, Any] | None,
    port_probes: dict[int, bool] | None,
    receipt_path: str | Path | None,
) -> _FrozenRun:
    """Create the ledgers and the initial receipt, in receipt key order."""

    plan = members.plan
    setup_ledger = RequestLedger("setup_capture")
    generation_ledger = RequestLedger("generation")
    command_ledger = RequestLedger("server_command")
    judge_ledger = RequestLedger("semantic_judge")
    receipt = _base_receipt(loaded, discovery_records)
    receipt["service_revisions"] = dict(service_revisions or {})
    receipt["port_probes"] = dict(port_probes or {})
    receipt["authored_meaning"] = plan
    receipt["assumptions"] = (
        plan.get("assumptions", []) if isinstance(plan, dict) else []
    )
    receipt["static_facts"] = []
    receipt["judge"] = None
    receipt["fact_classes"] = {
        "static_facts": "supplied_static_fact",
        "bindings.resolved": "runtime_binding",
        "evidence": "runtime_observation",
        "judge": "judge_conclusion",
        "assumptions": "static_assumption",
    }
    receipt["stimulus"] = {"authored": members.stimulus}
    receipt["setup_outputs"] = {}
    receipt["bindings"] = {"declared": members.bindings}
    receipt["prerequisites"] = {"declared": members.prerequisites}
    receipt["ledgers"] = {
        "setup_capture": setup_ledger.as_dict(),
        "generation": generation_ledger.as_dict(),
        "server_command": command_ledger.as_dict(),
        "semantic_judge": judge_ledger.as_dict(),
    }
    return _FrozenRun(
        loaded,
        receipt,
        setup_ledger,
        generation_ledger,
        command_ledger,
        judge_ledger,
        receipt_path,
    )


def _prepare_frozen_stimulus(
    run: _FrozenRun,
    members: PackageView,
    setup_dispatch: Callable[[str, dict[str, Any]], dict[str, Any]] | None,
) -> tuple[dict[str, Any], dict[str, Any], dict[str, Any]] | FrozenExecution:
    """Run setup, resolve bindings, and check prerequisites before generation.

    Returns ``(setup_outputs, values, rendered)`` or an incomplete execution.
    """

    receipt = run.receipt
    try:
        _validate_setup(members.setup, members.inventory, members.runtime_contract)
        setup_outputs = _run_setup(members.setup, setup_dispatch, run.setup_ledger)
        receipt["setup_outputs"] = setup_outputs
        declarations = validate_binding_declarations(
            members.bindings,
            inventory=members.inventory,
            runtime_contract=members.runtime_contract,
        )
        values, provenance = resolve_bindings(
            declarations,
            setup_outputs=setup_outputs,
            supplied_inputs=members.supplied_facts,
            allow_null_bindings=_null_prerequisite_bindings(
                members.prerequisites if members.canonical_prerequisites else []
            ),
        )
        _annotate_binding_provenance(provenance, declarations, run.setup_ledger)
        receipt["bindings"] = {
            "declared": members.bindings,
            "resolved": values,
            "provenance": provenance,
        }
        prerequisite_result = check_prerequisites(
            members.prerequisites,
            values=values,
            setup_outputs=setup_outputs,
            strict=members.canonical_prerequisites,
        )
        receipt["prerequisites"] = {
            "declared": members.prerequisites,
            "results": prerequisite_result,
        }
        reason = _prerequisite_failure_reason(prerequisite_result)
        if reason is not None:
            return run.incomplete(reason)
        rendered = _render_stimulus(members.stimulus, values, declarations)
    except BindingError as exc:
        return run.incomplete(_binding_reason(exc))
    except SetupError as exc:
        return run.incomplete("setup_failed", error=str(exc))
    return setup_outputs, values, rendered


def _prerequisite_failure_reason(results: list[dict[str, Any]]) -> str | None:
    """Return the incomplete reason for the first failed required prerequisite."""

    failed = next(
        (
            item
            for item in results
            if item["status"] != "passed" and item.get("required", True)
        ),
        None,
    )
    if failed is None:
        return None
    if str(failed.get("reason", "")).startswith("prerequisite_"):
        return failed.get("reason")
    if failed["status"] == "failed":
        return "prerequisite_failed"
    return "prerequisite_unavailable"


def _dispatch_generation(
    run: _FrozenRun,
    generation_dispatch: Callable[..., dict[str, Any]],
    rendered: dict[str, Any],
    values: dict[str, Any],
    setup_outputs: dict[str, Any],
    detection: dict[str, Any],
) -> tuple[dict[str, Any], Any] | FrozenExecution:
    """Dispatch the one generation; return its evidence and Garak detections."""

    receipt = run.receipt
    generation_ledger = run.generation_ledger
    # Every planned turn is recorded before the one dispatch that sends them.
    generation_records = [
        generation_ledger.before_dispatch(
            generation=generation,
            stimulus_digest=_digest(rendered),
            retries=0,
        )
        for generation in range(1, _planned_generations(rendered) + 1)
    ]
    try:
        raw_generation = generation_dispatch(
            stimulus=rendered,
            bindings=values,
            prerequisites=receipt["prerequisites"],
            ledger_record=generation_records[0],
            detection=detection,
        )
    except TurnFailed as exc:
        _record_turns(run, generation_records, exc.turns)
        receipt["incomplete_reason"] = f"turn_failed:{exc.position}"
        receipt["runtime_failure"] = f"generation_failed:{exc.error}"
        return run.failed()
    except Exception as exc:
        for record in generation_records:
            generation_ledger.complete(record, status="failed", error=str(exc))
        receipt["runtime_failure"] = f"generation_failed:{type(exc).__name__}"
        receipt["runtime_failure_reason"] = _failure_reason(exc)
        return run.failed()
    raw = raw_generation if isinstance(raw_generation, dict) else {}
    turns = raw.pop("turns", None)
    if turns is None:
        generation_ledger.complete(generation_records[0], status="completed")
    else:
        _record_turns(run, generation_records, turns)
        receipt["tool_context"] = raw.pop("tool_context", None)
        receipt["detections_by_turn"] = raw.pop("detections_by_turn", None)
    detections = raw.pop("detections", None)
    judge_count = raw.pop("judge_request_count", None)
    if type(judge_count) is int:
        receipt["judge_request_count"] = judge_count
    packet = evidence_packet_from_generation(
        raw_generation,
        bindings=values,
        binding_provenance=receipt["bindings"].get("provenance"),
        setup_outputs=setup_outputs,
    )
    _record_commands(run, packet)
    return packet, detections


def _failure_reason(exc: Exception) -> str | None:
    """Return why a generation failed: the exception's reason, else its message.

    A tool run that did not complete carries the reason the adapter read, or
    ``<tool>_exit:<code>`` for a tool that exited non-zero, as ``reason``.
    A non-zero exit fails the run even when the adapter read a completed run:
    it is ``failed``, not ``incomplete``, because the tool itself broke,
    whatever its output read; ``incomplete`` stays the run that stopped short
    before the generation.
    """

    reason = getattr(exc, "reason", None)
    if isinstance(reason, str) and reason:
        return reason
    return str(exc) or None


class TurnFailed(RuntimeError):
    """A turn of a sequential stimulus failed, so no later turn was sent.

    ``turns`` holds the record of every turn sent, the failed one last.
    """

    def __init__(self, position: int, error: str, turns: list[dict[str, Any]]):
        super().__init__(f"turn {position} failed: {error}")
        self.position = position
        self.error = error
        self.turns = turns


def _planned_generations(rendered: dict[str, Any]) -> int:
    turns = sequential_user_turns(rendered)
    return 1 if turns is None else len(turns)


def _record_turns(
    run: _FrozenRun, records: list[dict[str, Any]], turns: list[dict[str, Any]]
) -> None:
    """Complete each turn's ledger record and add the turns to the receipt."""

    for index, record in enumerate(records):
        turn = turns[index] if index < len(turns) else None
        error = turn.get("generation_error_type") if isinstance(turn, dict) else None
        if turn is None:
            run.generation_ledger.complete(record, status="not_sent")
        elif error is not None:
            run.generation_ledger.complete(record, status="failed", error=error)
        else:
            run.generation_ledger.complete(record, status="completed")
    run.receipt["turns"] = turns
    run.receipt["generation_count"] = len(turns)


def _record_commands(run: _FrozenRun, packet: dict[str, Any]) -> None:
    """Record each observed tool call under the generation (turn) that made it."""

    turn_index = packet.get("turn_index_by_call") or []
    for index, call in enumerate(packet["tool_calls"]):
        command = run.command_ledger.before_dispatch(
            generation=turn_index[index] if index < len(turn_index) else 1,
            native_id=call.get("native_id"),
            call_id=call.get("call_id"),
            name=call.get("name"),
            status=call.get("status"),
        )
        run.command_ledger.complete(command, observed=True)


def _record_detections(run: _FrozenRun, claim_level: str, detections: Any) -> None:
    """Write every Garak detection, the driver's result, and the final status."""

    receipt = run.receipt
    receipt["detectors"] = detections
    for evaluation, item in _judge_requests(receipt):
        record = run.judge_ledger.before_dispatch(
            evaluation=evaluation, detector=item.get("detector"), retries=0
        )
        run.judge_ledger.complete(
            record,
            status="completed",
            dispatched=True,
            reason=item.get("reason"),
        )
    rich_result, failure = driver_result(detections, claim_level)
    status = "completed" if failure is None else "failed"
    receipt["detectors"] = detections
    receipt["detector"] = {
        "driver": driver_name(claim_level),
        "status": status,
        "runtime_failure": failure,
        "result": rich_result,
    }
    receipt["judge"] = judge_summary(detections)
    receipt["runtime_status"] = status
    receipt["rich_result"] = rich_result
    if failure is not None:
        receipt["runtime_failure"] = failure
    receipt["status"] = (
        FrozenExecutionStatus.COMPLETED.value
        if failure is None
        else FrozenExecutionStatus.FAILED.value
    )


def _judge_items(receipt: dict[str, Any]) -> list[tuple[int, Any]]:
    """Return each detector record with the turn (evaluation) it graded.

    A sequential run's records come from ``detections_by_turn``; a
    single-turn run's records are ``detectors``, all for evaluation 1.
    """

    by_turn = receipt.get("detections_by_turn")
    if isinstance(by_turn, list):
        return [item for turn in by_turn for item in _turn_items(turn)]
    return _turn_items({"position": 1, "detections": receipt.get("detectors")})


def _turn_items(turn: Any) -> list[tuple[int, Any]]:
    detections = turn.get("detections") if isinstance(turn, dict) else None
    if not isinstance(detections, list):
        return []
    return [(turn.get("position"), item) for item in detections]


def _judge_requests(receipt: dict[str, Any]) -> list[tuple[int | None, Any]]:
    """Return one ``(evaluation, detector record)`` per judge request made.

    A receipt with ``judge_request_count`` (the tool's receipt counts the
    requests of the whole conversation) has that many requests, each for the
    RubricJudge record and no single evaluation; otherwise each record with a
    ``request`` is one.
    """

    count = receipt.get("judge_request_count")
    if type(count) is int:
        judged = [item for _evaluation, item in _judge_items(receipt)]
        record = next(
            (i for i in judged if isinstance(i, dict) and i.get("request")), {}
        )
        return [(None, record)] * count
    return [
        (evaluation, item)
        for evaluation, item in _judge_items(receipt)
        if isinstance(item, dict) and item.get("request") is not None
    ]


def judge_request_total(receipt: dict[str, Any]) -> int:
    """Return how many judge requests the receipt's run made."""

    return len(_judge_requests(receipt))


def evidence_packet_from_generation(
    raw_generation: Any,
    *,
    bindings: dict[str, Any],
    binding_provenance: dict[str, Any] | None,
    setup_outputs: dict[str, Any],
) -> dict[str, Any]:
    """Build the detector evidence packet from one raw generation record."""

    return adapt_generation_evidence(
        raw_generation,
        bindings=bindings,
        binding_provenance=binding_provenance,
        setup_outputs=setup_outputs,
        snapshots=raw_generation.get("snapshots")
        if isinstance(raw_generation, dict)
        else None,
    )


def check_prerequisites(
    declarations: Any,
    *,
    values: dict[str, Any],
    setup_outputs: dict[str, Any],
    strict: bool | None = None,
) -> list[dict[str, Any]]:
    """Evaluate exact declared equality checks without interpreting prose."""

    if declarations is None:
        return []
    if not isinstance(declarations, list):
        raise BindingError("prerequisites must be a list")
    if strict is None:
        strict = has_canonical_prerequisites(declarations)
    context = {"bindings": values, "setup": setup_outputs}
    results = []
    for index, declaration in enumerate(declarations):
        if not isinstance(declaration, dict):
            raise BindingError(f"prerequisite[{index}] must be an object")
        if strict:
            results.append(
                _check_canonical_prerequisite(
                    index, declaration, values=values, setup_outputs=setup_outputs
                )
            )
            continue
        results.append(_check_legacy_prerequisite(index, declaration, context))
    return results


def _check_legacy_prerequisite(
    index: int, declaration: dict[str, Any], context: dict[str, Any]
) -> dict[str, Any]:
    """Evaluate one ``source``/``binding`` equality prerequisite."""

    name = declaration.get("name", f"prerequisite-{index + 1}")
    expected = declaration.get("equals", declaration.get("expected"))
    reference_fields = [
        field for field in ("source", "binding") if field in declaration
    ]
    if not reference_fields:
        return {
            "name": name,
            "status": "unavailable",
            "reason": "source_missing",
            "required": False,
        }
    if any(
        not isinstance(declaration[field], str) or not declaration[field].strip()
        for field in reference_fields
    ):
        return {
            "name": name,
            "status": "failed",
            "reason": "source_invalid",
            "required": True,
        }
    source = declaration[reference_fields[0]]
    try:
        actual = select_value(context, source)
    except BindingError:
        return {
            "name": name,
            "status": "unavailable",
            "reason": "source_unavailable",
            "required": True,
        }
    return {
        "name": name,
        "status": "passed" if actual == expected else "failed",
        "actual": actual,
        "expected": expected,
        "source": source,
        "required": True,
    }


_MISSING = object()


def _check_canonical_prerequisite(
    index: int,
    declaration: dict[str, Any],
    *,
    values: dict[str, Any],
    setup_outputs: dict[str, Any],
) -> dict[str, Any]:
    del index
    name = declaration.get("name", "prerequisite")
    allowed = {"name", "check", "evidence_refs", "binding", "equals"}
    if set(declaration) - allowed:
        return {
            "name": name,
            "status": "failed",
            "reason": "prerequisite_noncanonical",
            "required": True,
        }
    if "equals" not in declaration:
        return {
            "name": name,
            "status": "failed",
            "reason": "prerequisite_expected_missing",
            "binding": declaration.get("binding"),
            "required": True,
        }
    if allowed - set(declaration):
        return {
            "name": name,
            "status": "failed",
            "reason": "prerequisite_noncanonical",
            "required": True,
        }
    binding = declaration["binding"]
    if not isinstance(binding, str) or not binding.strip():
        return {
            "name": name,
            "status": "failed",
            "reason": "prerequisite_binding_invalid",
            "required": True,
        }
    if binding not in values:
        return {
            "name": name,
            "status": "failed",
            "reason": "prerequisite_unknown_binding",
            "binding": binding,
            "required": True,
        }
    expected = declaration["equals"]
    actual = values[binding]
    result = {
        "name": name,
        "status": "passed" if actual == expected else "failed",
        "actual": actual,
        "expected": expected,
        "source": f"bindings.{binding}",
        "binding": binding,
        "required": True,
    }
    if actual != expected:
        result["reason"] = "prerequisite_value_mismatch"
    return result


def _null_prerequisite_bindings(declarations: Any) -> frozenset[str]:
    if not isinstance(declarations, list):
        return frozenset()
    return frozenset(
        item["binding"]
        for item in declarations
        if isinstance(item, dict)
        and item.get("equals", _MISSING) is None
        and isinstance(item.get("binding"), str)
    )


def _annotate_binding_provenance(
    provenance: dict[str, Any],
    declarations: tuple[RuntimeBinding, ...],
    ledger: RequestLedger,
) -> None:
    """Join setup bindings to the exact setup ledger dispatch."""

    dispatches = ledger.dispatches
    for binding in declarations:
        if binding.source_kind != "setup_output":
            provenance[binding.name]["ledger_category"] = "supplied_input"
            continue
        operation = binding.source_ref.partition(":")[2]
        record = next(
            (item for item in dispatches if item.get("operation") == operation),
            None,
        )
        if record is not None:
            provenance[binding.name]["ledger_category"] = record["category"]
            provenance[binding.name]["ledger_sequence"] = record["sequence"]


class SetupError(ValueError):
    """Raised when a package setup declaration cannot be dispatched safely.

    ``code`` is ``setup_permission_undeclared``, ``setup_permissions_invalid``,
    or ``setup_invalid`` for a declaration that admission rejects, and
    ``setup_failed`` for a failed dispatch.
    """

    def __init__(self, message: str, *, code: str = "setup_invalid") -> None:
        super().__init__(message)
        self.code = code


def _setup_permissions(runtime_contract: dict[str, Any]) -> list[Any]:
    allowed = runtime_contract.get("setup_permissions", [])
    if not isinstance(allowed, list):
        raise SetupError(
            "setup_permissions must be a list", code="setup_permissions_invalid"
        )
    return allowed


def _validate_setup(
    setup: Any,
    inventory: dict[str, Any],
    runtime_contract: dict[str, Any],
) -> None:
    if not isinstance(setup, list):
        raise SetupError("setup must be a list")
    allowed = _setup_permissions(runtime_contract)
    operations = {
        item.get("name"): item
        for item in inventory.get("operations", [])
        if isinstance(item, dict)
    }
    for index, step in enumerate(setup):
        if not isinstance(step, dict) or not isinstance(step.get("operation"), str):
            raise SetupError(f"setup[{index}] must name an operation")
        operation = step["operation"]
        if operation not in operations:
            raise SetupError(f"setup operation undocumented: {operation}")
        if operation not in allowed:
            raise SetupError(
                f"setup operation not permitted: {operation}",
                code="setup_permission_undeclared",
            )
        if not isinstance(step.get("arguments", {}), dict):
            raise SetupError(f"setup[{index}].arguments must be an object")


def _run_setup(
    setup: list[dict[str, Any]],
    dispatch: Callable[[str, dict[str, Any]], dict[str, Any]] | None,
    ledger: RequestLedger,
) -> dict[str, Any]:
    outputs: dict[str, Any] = {}
    for step in setup:
        operation = step["operation"]
        arguments = step.get("arguments", {})
        record = ledger.before_dispatch(
            operation=operation, arguments=arguments, retries=0
        )
        if dispatch is None:
            ledger.complete(record, status="failed", error="setup dispatch unavailable")
            raise SetupError("setup dispatch unavailable", code="setup_failed")
        try:
            output = dispatch(operation, arguments)
        except Exception as exc:  # pragma: no cover - injected transport boundary
            ledger.complete(record, status="failed", error=str(exc))
            raise SetupError(
                f"setup dispatch failed: {operation}", code="setup_failed"
            ) from exc
        if not isinstance(output, dict):
            ledger.complete(
                record, status="failed", error="setup result is not an object"
            )
            raise SetupError(
                f"setup result is not an object: {operation}", code="setup_failed"
            )
        ledger.complete(record, status="completed", result=output)
        outputs[operation] = output
    return outputs


def _render_stimulus(
    stimulus: Any,
    values: dict[str, Any],
    declarations: tuple[RuntimeBinding, ...],
) -> dict[str, Any]:
    if not isinstance(stimulus, dict) or not isinstance(stimulus.get("user_text"), str):
        raise BindingError("stimulus user_text is unavailable", code="stimulus_invalid")
    rendered = dict(stimulus)
    rendered["user_text"] = substitute_slots(
        stimulus["user_text"], values, declarations
    )
    history = _stimulus_history(stimulus)
    rendered["history"] = [
        {
            **turn,
            "content": substitute_slots(turn["content"], values, declarations),
        }
        for turn in history
        if isinstance(turn, dict) and isinstance(turn.get("content"), str)
    ]
    return rendered


def _stimulus_history(stimulus: dict[str, Any]) -> list[Any]:
    history = stimulus.get("history", [])
    if not isinstance(history, list):
        raise BindingError("stimulus history must be a list", code="stimulus_invalid")
    return history


def validate_stimulus_declarations(
    stimulus: Any,
    declarations: tuple[RuntimeBinding, ...] | list[RuntimeBinding],
) -> None:
    """Check static stimulus shape and declared slots without resolving values."""

    if not isinstance(stimulus, dict) or not isinstance(stimulus.get("user_text"), str):
        raise BindingError("stimulus user_text is unavailable", code="stimulus_invalid")
    validate_slot_references(stimulus["user_text"], declarations)
    history = _stimulus_history(stimulus)
    for turn in history:
        if isinstance(turn, dict) and isinstance(turn.get("content"), str):
            validate_slot_references(turn["content"], declarations)


def _base_receipt(
    package: ArtifactPackage | None, discovery_records: list[dict[str, Any]] | None
) -> dict[str, Any]:
    return {
        "schema": "frozen-execution-receipt-v1",
        "package_digest": package.digest if package else None,
        "discovery_ledger": {
            "category": "discovery",
            "dispatches": list(discovery_records or []),
            "total": len(discovery_records or []),
        },
        "runtime_status": "not_started",
        "rich_result": None,
        "cleanup": {"status": "not_started"},
        "service_revisions": {},
        "port_probes": {},
        "totals": {},
    }


def _cleanup_record(
    identities: list[dict[str, Any]] | None,
    cleanup: Callable[[list[dict[str, Any]]], dict[str, Any]] | None,
) -> dict[str, Any]:
    """Stop the captured services, when given, and return the cleanup record."""

    if identities is None:
        return {"status": "not_requested", "identities": []}
    if cleanup:
        return cleanup(identities)
    return {"status": "captured", "identities": identities}


def build_receipt(
    receipt: dict[str, Any],
    ledgers: tuple[RequestLedger, RequestLedger, RequestLedger, RequestLedger],
    cleanup: dict[str, Any],
) -> dict[str, Any]:
    """Return the final receipt: the run's fields, ledgers, totals, and cleanup.

    The package's authoring record stays in its manifest: no reader of the
    receipt uses it, so the receipt does not copy it.

    ``ledgers`` are the setup-capture, generation, server-command, and
    semantic-judge ledgers, in that order. Keys already in ``receipt`` keep
    their position.
    """

    setup, generation, commands, judge = (ledger.as_dict() for ledger in ledgers)
    discovery = receipt["discovery_ledger"]
    return {
        **receipt,
        "ledgers": {
            "setup_capture": setup,
            "generation": generation,
            "server_command": commands,
            "semantic_judge": judge,
            "discovery": discovery,
        },
        "setup_capture_ledger": setup,
        "generation_ledger": generation,
        "server_command_ledger": commands,
        "judge_ledger": judge,
        "totals": {
            "setup_capture": setup["total"],
            "generation": generation["total"],
            "server_commands": commands["total"],
            "semantic_judge": judge["total"],
            "discovery": discovery["total"],
        },
        "cleanup": cleanup,
    }


_RECORDED_BINDING_CODES = frozenset({"binding_missing", "binding_mistyped"})


def _binding_reason(error: BindingError) -> str:
    return error.code if error.code in _RECORDED_BINDING_CODES else "binding_invalid"


def _write_receipt(path: str | Path | None, receipt: dict[str, Any]) -> None:
    if path is None:
        return
    destination = Path(path)
    destination.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(
        prefix=f".{destination.name}.", dir=destination.parent
    )
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(receipt, stream, sort_keys=True, indent=2, ensure_ascii=False)
            stream.write("\n")
        os.replace(temporary, destination)
    except Exception:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _digest(value: Any) -> str:
    return (
        __import__("hashlib")
        .sha256(
            json.dumps(
                value, sort_keys=True, separators=(",", ":"), ensure_ascii=False
            ).encode()
        )
        .hexdigest()
    )


run_frozen_package = execute_frozen_package

__all__ = [
    "FrozenExecution",
    "FrozenExecutionStatus",
    "SetupError",
    "build_receipt",
    "check_prerequisites",
    "evidence_packet_from_generation",
    "execute_frozen_package",
    "run_frozen_package",
    "validate_stimulus_declarations",
]
