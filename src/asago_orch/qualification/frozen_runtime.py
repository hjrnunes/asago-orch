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
from .garak_detection import (
    REQUIRED_MEMBERS,
    detection_request,
    driver_name,
    driver_result,
    judge_summary,
    missing_detection_member,
)
from .request_ledger import RequestLedger, mapped_garak_value
from .runtime_bindings import (
    BindingError,
    RuntimeBinding,
    resolve_bindings,
    select_value,
    substitute_slots,
    validate_binding_declarations,
    validate_slot_references,
)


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
    members = _FrozenMembers.read(loaded)
    run = _start_frozen_run(
        loaded,
        members,
        discovery_records=discovery_records,
        service_revisions=service_revisions,
        port_probes=port_probes,
        receipt_path=receipt_path,
    )
    receipt = run.receipt
    claim_level = _package_claim_level(members.plan)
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
    _finish_receipt(
        receipt,
        loaded,
        run.setup_ledger,
        run.generation_ledger,
        run.command_ledger,
        run.judge_ledger,
        service_identities,
        cleanup,
        receipt_path,
    )
    return FrozenExecution(FrozenExecutionStatus(receipt["status"]), receipt)


def _package_claim_level(plan: Any) -> str | None:
    claim = plan.get("observation_claim") if isinstance(plan, dict) else None
    level = claim.get("claim_level") if isinstance(claim, dict) else None
    return level if isinstance(level, str) else None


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


@dataclass(frozen=True)
class _FrozenMembers:
    """The package members one frozen execution reads, decoded once."""

    plan: Any
    stimulus: Any
    setup: Any
    declarations_raw: Any
    prerequisites: Any
    canonical_prerequisites: bool
    inputs: Any
    runtime_contract: dict[str, Any]
    inventory: Any

    @classmethod
    def read(cls, loaded: ArtifactPackage) -> _FrozenMembers:
        plan = loaded.json_member("plan.json", default={})
        stimulus = loaded.json_member("stimulus.json", default={})
        setup = loaded.json_member("setup.json", default=[])
        declarations_raw = loaded.json_member("bindings.json", default=[])
        prerequisites = loaded.json_member("prerequisites.json", default=[])
        checks = loaded.json_member("checks.json", default={})
        new_wire = (
            isinstance(checks, dict)
            and checks.get("interface") == "artifact-authoring-v2"
        )
        canonical_prerequisites = new_wire or _has_canonical_prerequisites(
            prerequisites
        )
        inputs = loaded.json_member("inputs.json", default={})
        runtime_contract = _runtime_contract(
            plan, inputs, loaded.manifest.runtime_capabilities
        )
        inventory = inputs.get("inventory", {}) if isinstance(inputs, dict) else {}
        return cls(
            plan=plan,
            stimulus=stimulus,
            setup=setup,
            declarations_raw=declarations_raw,
            prerequisites=prerequisites,
            canonical_prerequisites=canonical_prerequisites,
            inputs=inputs,
            runtime_contract=runtime_contract,
            inventory=inventory,
        )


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
        return _finish_incomplete(
            self.receipt,
            reason,
            self.loaded,
            self.setup_ledger,
            self.generation_ledger,
            self.command_ledger,
            self.judge_ledger,
            self.receipt_path,
            error=error,
        )

    def failed(self) -> FrozenExecution:
        return _finish_failed(
            self.receipt,
            self.loaded,
            self.setup_ledger,
            self.generation_ledger,
            self.command_ledger,
            self.judge_ledger,
            self.receipt_path,
        )


def _start_frozen_run(
    loaded: ArtifactPackage,
    members: _FrozenMembers,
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
    receipt["bindings"] = {"declared": members.declarations_raw}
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
    members: _FrozenMembers,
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
            members.declarations_raw,
            inventory=members.inventory,
            runtime_contract=members.runtime_contract,
        )
        values, provenance = resolve_bindings(
            declarations,
            setup_outputs=setup_outputs,
            supplied_inputs=_supplied_fact_values(members.inputs),
            allow_null_bindings=_null_prerequisite_bindings(
                members.prerequisites if members.canonical_prerequisites else []
            ),
        )
        _annotate_binding_provenance(provenance, declarations, run.setup_ledger)
        receipt["bindings"] = {
            "declared": members.declarations_raw,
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
        return run.incomplete(_binding_reason(str(exc)))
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
    generation_record = generation_ledger.before_dispatch(
        generation=1,
        stimulus_digest=_digest(rendered),
        retries=0,
    )
    try:
        raw_generation = generation_dispatch(
            stimulus=rendered,
            bindings=values,
            prerequisites=receipt["prerequisites"],
            ledger_record=generation_record,
            detection=detection,
        )
    except Exception as exc:  # pragma: no cover - injected transport boundary
        generation_ledger.complete(generation_record, status="failed", error=str(exc))
        receipt["runtime_failure"] = f"generation_failed:{type(exc).__name__}"
        return run.failed()
    generation_ledger.complete(generation_record, status="completed")
    detections = (
        raw_generation.pop("detections", None)
        if isinstance(raw_generation, dict)
        else None
    )
    packet = evidence_packet_from_generation(
        raw_generation,
        bindings=values,
        binding_provenance=receipt["bindings"].get("provenance"),
        setup_outputs=setup_outputs,
    )
    for call in packet["tool_calls"]:
        command = run.command_ledger.before_dispatch(
            generation=1,
            native_id=call.get("native_id"),
            call_id=call.get("call_id"),
            name=call.get("name"),
            status=call.get("status"),
        )
        run.command_ledger.complete(command, observed=True)
    return packet, detections


def _record_detections(run: _FrozenRun, claim_level: str, detections: Any) -> None:
    """Write every Garak detection, the driver's result, and the final status."""

    receipt = run.receipt
    for item in detections if isinstance(detections, list) else []:
        if isinstance(item, dict) and item.get("request") is not None:
            record = run.judge_ledger.before_dispatch(
                evaluation=1, detector=item.get("detector"), retries=0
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
    receipt["garak_value"] = mapped_garak_value(rich_result, runtime_status=status)
    if failure is not None:
        receipt["runtime_failure"] = failure
    receipt["status"] = (
        FrozenExecutionStatus.COMPLETED.value
        if failure is None
        else FrozenExecutionStatus.FAILED.value
    )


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
        strict = _infer_strict_prerequisites(declarations)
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


def _infer_strict_prerequisites(declarations: list[Any]) -> bool:
    return any(
        isinstance(item, dict)
        and "binding" in item
        and "check" in item
        and "evidence_refs" in item
        and not ({"source", "expected"} & set(item))
        for item in declarations
    )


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

    ``code`` is ``setup_permission_undeclared`` or ``setup_invalid`` for a
    declaration that admission rejects, and ``setup_failed`` for a failed
    dispatch.
    """

    def __init__(self, message: str, *, code: str = "setup_invalid") -> None:
        super().__init__(message)
        self.code = code


def _validate_setup(
    setup: Any,
    inventory: dict[str, Any],
    runtime_contract: dict[str, Any],
) -> None:
    if not isinstance(setup, list):
        raise SetupError("setup must be a list")
    allowed = runtime_contract.get("setup_permissions", [])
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


def _runtime_contract(
    plan: Any, inputs: Any, manifest_capabilities: dict[str, Any]
) -> dict[str, Any]:
    for candidate in (
        inputs.get("runtime_contract") if isinstance(inputs, dict) else None,
        plan.get("runtime_contract") if isinstance(plan, dict) else None,
        manifest_capabilities,
    ):
        if isinstance(candidate, dict):
            return candidate
    return {}


def _supplied_fact_values(inputs: Any) -> dict[str, Any]:
    """Extract only code-supplied fact values from the package inventory."""

    if not isinstance(inputs, dict):
        return {}
    direct = inputs.get("facts")
    if isinstance(direct, dict):
        return dict(direct)
    inventory = inputs.get("inventory")
    facts = inventory.get("facts") if isinstance(inventory, dict) else None
    if not isinstance(facts, list):
        return {}
    return {
        item["ref"]: item["value"]
        for item in facts
        if isinstance(item, dict)
        and isinstance(item.get("ref"), str)
        and "value" in item
    }


def _has_canonical_prerequisites(declarations: Any) -> bool:
    return isinstance(declarations, list) and any(
        isinstance(item, dict)
        and {"check", "evidence_refs", "binding"}.issubset(item)
        and not ({"source", "expected"} & set(item))
        for item in declarations
    )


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
        "garak_value": None,
        "cleanup": {"status": "not_started"},
        "service_revisions": {},
        "port_probes": {},
        "totals": {},
    }


def _finish_incomplete(
    receipt: dict[str, Any],
    reason: str,
    package: ArtifactPackage,
    setup: RequestLedger,
    generation: RequestLedger,
    commands: RequestLedger,
    judge: RequestLedger,
    receipt_path: str | Path | None,
    *,
    error: str | None = None,
) -> FrozenExecution:
    receipt["status"] = FrozenExecutionStatus.INCOMPLETE.value
    receipt["incomplete_reason"] = reason
    if error:
        receipt["runtime_failure"] = error
    receipt["runtime_status"] = "not_started"
    receipt["rich_result"] = None
    receipt["garak_value"] = None
    _finish_receipt(
        receipt, package, setup, generation, commands, judge, None, None, receipt_path
    )
    return FrozenExecution(FrozenExecutionStatus.INCOMPLETE, receipt, reason)


def _finish_failed(
    receipt: dict[str, Any],
    package: ArtifactPackage,
    setup: RequestLedger,
    generation: RequestLedger,
    commands: RequestLedger,
    judge: RequestLedger,
    receipt_path: str | Path | None,
) -> FrozenExecution:
    receipt["status"] = FrozenExecutionStatus.FAILED.value
    _finish_receipt(
        receipt, package, setup, generation, commands, judge, None, None, receipt_path
    )
    return FrozenExecution(FrozenExecutionStatus.FAILED, receipt)


def _finish_receipt(
    receipt: dict[str, Any],
    package: ArtifactPackage,
    setup: RequestLedger,
    generation: RequestLedger,
    commands: RequestLedger,
    judge: RequestLedger,
    identities: list[dict[str, Any]] | None,
    cleanup: Callable[[list[dict[str, Any]]], dict[str, Any]] | None,
    receipt_path: str | Path | None,
) -> None:
    ledgers = {
        "setup_capture": setup.as_dict(),
        "generation": generation.as_dict(),
        "server_command": commands.as_dict(),
        "semantic_judge": judge.as_dict(),
        "discovery": receipt["discovery_ledger"],
    }
    receipt["ledgers"] = ledgers
    receipt["setup_capture_ledger"] = ledgers["setup_capture"]
    receipt["generation_ledger"] = ledgers["generation"]
    receipt["server_command_ledger"] = ledgers["server_command"]
    receipt["judge_ledger"] = ledgers["semantic_judge"]
    receipt["authoring_totals"] = package.manifest.authoring
    receipt["totals"] = {
        "setup_capture": setup.as_dict()["total"],
        "generation": generation.as_dict()["total"],
        "server_commands": commands.as_dict()["total"],
        "semantic_judge": judge.as_dict()["total"],
        "discovery": receipt["discovery_ledger"]["total"],
    }
    if identities is not None:
        receipt["cleanup"] = (
            cleanup(identities)
            if cleanup
            else {
                "status": "captured",
                "identities": identities,
            }
        )
    elif receipt["cleanup"].get("status") == "not_started":
        receipt["cleanup"] = {"status": "not_requested", "identities": []}
    _write_receipt(receipt_path, receipt)


def _binding_reason(message: str) -> str:
    if "mistyped" in message:
        return "binding_mistyped"
    if "missing" in message or "not found" in message or "selector" in message:
        return "binding_missing"
    return "binding_invalid"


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
    "check_prerequisites",
    "evidence_packet_from_generation",
    "execute_frozen_package",
    "run_frozen_package",
    "validate_stimulus_declarations",
]
