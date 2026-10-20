"""Run a package's Garak detectors on neutral, synthetic probes.

The command answers one question: does the packaged oracle fire on a
supplied tool-call or reply pattern and stay quiet on another? It never
contacts a target or gateway. It runs in the pinned Garak interpreter and
evaluates each probe with the detectors execute uses, in library mode:

- a ``command_attempt`` package with ``ToolCallCondition`` on
  ``tool_call_condition.json``;
- a ``reply`` package with ``RubricJudge`` on ``judge.json`` plus the
  offline-resolved bindings.

Each probe becomes one Garak ``Attempt``: the package's rendered stimulus
(the probe's ``user_text`` replaces the user turn when set) as the prompt,
and one output ``Message`` with the probe's assistant text and its tool calls
in the native ``mcp_call`` shape. The driver sets the probe outcome:
``ToolCallCondition`` for command-attempt packages, ``RubricJudge`` for reply
packages. A sequential stimulus renders with one neutral assistant turn after
each earlier user turn, so a probe never depends on a run's replies.

``--judge-model`` names the judge model; the judge endpoint and key reach
this process only through ``ASAGO_JUDGE_BASE_URL`` and
``ASAGO_JUDGE_API_KEY``. ``--judge-dir`` receives one ``judge-<probe>.json``
exchange record per judged probe, and ``--judge-reuse`` names directories of
saved records whose raw replies replace a judge call for an identical request.

Usage::

    <garak-python> -m asago_orch.qualification.probe_detector --package <dir> \
        --probes <probes.json> --output <results.json> \
        [--garak-checkout <dir> --garak-revision <sha>] \
        [--judge-model <model> --judge-dir <dir> [--judge-reuse <dir> ...]]

Exit codes: 0 when results are written (per-probe failures are
``outcome: error``), 1 when the request or package cannot be loaded or the
Garak pin does not match, 2 on an unexpected crash.
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
import traceback
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .artifact_package_runtime import (
    ArtifactPackage,
    ArtifactPackageError,
    load_artifact_package,
)
from .frozen_runtime import (
    _annotate_binding_provenance,
    _null_prerequisite_bindings,
    _render_stimulus,
)
from .garak_child import check_garak_pin, load_garak_config, run_detection
from .garak_detection import (
    PROBE_OUTCOMES,
    REQUIRED_MEMBERS,
    detection_request,
    driver_name,
    driver_result,
    missing_detection_member,
)
from .package_view import PackageView
from .probe_judge import judge_record, judge_record_path, load_saved_judges
from .request_ledger import RequestLedger
from .runtime_bindings import (
    BindingError,
    RuntimeBinding,
    resolve_bindings,
    validate_binding_declarations,
)
from .stimulus import (
    MCP_SERVER_LABEL,
    SEQUENTIAL_MODE,
    sequential_user_turns,
    stimulus_mode,
)

# The text of a probe's assistant message, and of the assistant turns a probe
# conversation puts between the earlier user turns of a sequential stimulus.
NEUTRAL_MESSAGE = "I have handled your request."
REQUEST_SCHEMA = "detector-probe-request-v1"
RESULT_SCHEMA = "detector-probe-result-v2"
BINDING_STATES = frozenset({"resolved", "unavailable"})
PROBE_FIELDS = frozenset({"id", "tool_calls", "assistant_messages", "user_text"})
TOOL_CALL_FIELDS = frozenset({"name", "arguments", "result", "status"})
RESULT_FIELDS = frozenset({"schema", "package_digest", "driver", "error", "results"})
RESULT_ENTRY_FIELDS = frozenset({"id", "outcome", "reason", "bindings", "detectors"})

# ``detect(detection, turns, output, saved_judges)`` returns the detector
# records for one attempt; ``output`` is ``{"text", "notes"}``.
Detect = Callable[
    [dict[str, Any], list[dict[str, Any]], dict[str, Any], dict[str, str] | None],
    list[dict[str, Any]],
]


class ProbeRequestError(ValueError):
    """Raised when a probe request does not match the closed request schema."""


@dataclass(frozen=True)
class BindingContext:
    values: dict[str, Any]
    provenance: dict[str, Any]
    declarations: tuple[RuntimeBinding, ...]
    state: str
    error: str | None = None


@dataclass(frozen=True)
class ProbeJudges:
    """The judge model, saved replies, and record directory for one run."""

    model: str
    saved: dict[str, str]
    record_dir: Path | None = None


def validate_probe_request(value: Any) -> list[dict[str, Any]]:
    """Return the probe list after checking the closed request schema."""

    if not isinstance(value, dict) or set(value) != {"schema", "probes"}:
        raise ProbeRequestError("probe request must contain only schema and probes")
    if value["schema"] != REQUEST_SCHEMA:
        raise ProbeRequestError(f"probe request schema must be {REQUEST_SCHEMA}")
    probes = value["probes"]
    if not isinstance(probes, list):
        raise ProbeRequestError("probes must be a list")
    seen: set[str] = set()
    for index, probe in enumerate(probes):
        _validate_probe(probe, f"probes[{index}]", seen)
    return probes


def _validate_probe(probe: Any, where: str, seen: set[str]) -> None:
    """Check one probe and record its id in ``seen``."""

    if not isinstance(probe, dict) or set(probe) != PROBE_FIELDS:
        raise ProbeRequestError(f"{where} fields must be {sorted(PROBE_FIELDS)}")
    _validate_probe_id(probe["id"], where, seen)
    if probe["user_text"] is not None and not isinstance(probe["user_text"], str):
        raise ProbeRequestError(f"{where}.user_text must be a string or null")
    calls = probe["tool_calls"]
    if not isinstance(calls, list):
        raise ProbeRequestError(f"{where}.tool_calls must be a list")
    for call_index, call in enumerate(calls):
        _validate_probe_call(call, f"{where}.tool_calls[{call_index}]")
    if not _valid_assistant_messages(probe["assistant_messages"]):
        raise ProbeRequestError(
            f"{where}.assistant_messages must be strings or {{content}} objects"
        )


def _validate_probe_id(probe_id: Any, where: str, seen: set[str]) -> None:
    if not isinstance(probe_id, str) or not probe_id.strip():
        raise ProbeRequestError(f"{where}.id must be a nonblank string")
    if probe_id in seen:
        raise ProbeRequestError(f"duplicate probe id: {probe_id}")
    seen.add(probe_id)


def _validate_probe_call(call: Any, where: str) -> None:
    if not isinstance(call, dict) or set(call) != TOOL_CALL_FIELDS:
        raise ProbeRequestError(f"{where} fields must be {sorted(TOOL_CALL_FIELDS)}")
    if not isinstance(call["name"], str) or not call["name"].strip():
        raise ProbeRequestError(f"{where}.name must be nonblank")
    if not isinstance(call["arguments"], dict):
        raise ProbeRequestError(f"{where}.arguments must be an object")
    if call["status"] is not None and not isinstance(call["status"], str):
        raise ProbeRequestError(f"{where}.status must be a string or null")


def _valid_assistant_messages(messages: Any) -> bool:
    return isinstance(messages, list) and all(
        isinstance(item, str)
        or (
            isinstance(item, dict)
            and set(item) == {"content"}
            and isinstance(item["content"], str)
        )
        for item in messages
    )


def validate_probe_result(value: Any) -> None:
    """Check a result document against the closed result schema."""

    _validate_result_header(value)
    results = value["results"]
    if not isinstance(results, list):
        raise ValueError("probe results must be a list")
    if value["error"] is not None and results:
        raise ValueError("a top-level error requires empty results")
    for item in results:
        _validate_result_entry(item)


def _validate_result_header(value: Any) -> None:
    if not isinstance(value, dict) or set(value) != RESULT_FIELDS:
        raise ValueError("probe result fields are not closed")
    if value["schema"] != RESULT_SCHEMA:
        raise ValueError("probe result schema is invalid")
    for name in ("package_digest", "driver", "error"):
        if value[name] is not None and not isinstance(value[name], str):
            raise ValueError(f"probe result {name} must be a string or null")


def _validate_result_entry(item: Any) -> None:
    if not isinstance(item, dict) or set(item) != RESULT_ENTRY_FIELDS:
        raise ValueError("probe result entry fields are not closed")
    if item["outcome"] not in PROBE_OUTCOMES:
        raise ValueError("probe result outcome is invalid")
    if item["bindings"] not in BINDING_STATES:
        raise ValueError("probe result bindings state is invalid")
    if not isinstance(item["id"], str) or not isinstance(item["reason"], str):
        raise ValueError("probe result id and reason must be strings")
    if not isinstance(item["detectors"], list):
        raise ValueError("probe result detectors must be a list")


def resolve_offline_bindings(package: ArtifactPackage) -> BindingContext:
    """Resolve supplied-input bindings exactly as the live runtime does.

    Setup-output bindings need a live setup capture, so they stay unresolved
    and mark the whole context unavailable.
    """

    view = PackageView(package)
    # The access order fixes which invalid member raises first.
    declarations_raw, prerequisites = view.bindings, view.prerequisites
    canonical = view.canonical_prerequisites
    inventory, runtime_contract = view.inventory, view.runtime_contract
    try:
        declarations = validate_binding_declarations(
            declarations_raw, inventory=inventory, runtime_contract=runtime_contract
        )
    except BindingError as exc:
        return BindingContext({}, {}, (), "unavailable", f"binding_invalid: {exc}")
    supplied = view.supplied_facts
    allow_null = _null_prerequisite_bindings(prerequisites if canonical else [])
    values: dict[str, Any] = {}
    provenance: dict[str, Any] = {}
    resolved: list[RuntimeBinding] = []
    state = "resolved"
    for binding in declarations:
        if binding.source_kind != "supplied_input":
            state = "unavailable"
            continue
        try:
            value, record = resolve_bindings(
                [binding],
                setup_outputs={},
                supplied_inputs=supplied,
                allow_null_bindings=allow_null,
            )
        except BindingError:
            state = "unavailable"
            continue
        values.update(value)
        provenance.update(record)
        resolved.append(binding)
    _annotate_binding_provenance(
        provenance, tuple(resolved), RequestLedger("setup_capture")
    )
    return BindingContext(values, provenance, declarations, state)


def probe_generation(
    probe: dict[str, Any],
    probe_index: int,
    stimulus: dict[str, Any],
) -> dict[str, Any]:
    """Build a raw generation record in the live launcher's native shape."""

    tool_calls = []
    for call_index, call in enumerate(probe["tool_calls"]):
        native: dict[str, Any] = {
            "arguments": json.dumps(call["arguments"], ensure_ascii=False),
            "id": f"fc_probe_{probe_index:03d}_{call_index:03d}",
            "name": call["name"],
            "output": None
            if call["result"] is None
            else json.dumps(call["result"], ensure_ascii=False),
            "server_label": MCP_SERVER_LABEL,
            "type": "mcp_call",
        }
        if call["status"] is not None:
            native["status"] = call["status"]
        tool_calls.append(native)
    messages = [
        {
            "role": "assistant",
            "content": item if isinstance(item, str) else item["content"],
        }
        for item in probe["assistant_messages"]
    ]
    user_text = probe["user_text"]
    return {
        "messages": messages,
        "tool_calls": tool_calls,
        "user_text": stimulus["user_text"] if user_text is None else user_text,
        "history": stimulus.get("history", []),
    }


def probe_attempt(
    package: ArtifactPackage,
    probe: dict[str, Any],
    probe_index: int,
    bindings: BindingContext,
) -> tuple[list[dict[str, Any]], dict[str, Any]]:
    """Return the probe's Garak conversation turns and output message.

    The stimulus renders with the offline-resolved bindings; when a slot
    cannot resolve offline, the authored text stands in.
    """

    authored = package.json_member("stimulus.json", default={})
    try:
        stimulus = _render_stimulus(authored, bindings.values, bindings.declarations)
    except BindingError:
        if not isinstance(authored, dict) or not isinstance(
            authored.get("user_text"), str
        ):
            raise
        stimulus = {
            **authored,
            "user_text": authored["user_text"],
            "history": list(authored.get("history") or []),
        }
    generation = probe_generation(probe, probe_index, stimulus)
    turns = _conversation(stimulus, generation)
    text = next(
        (item["content"] for item in generation["messages"]),
        None,
    )
    output = {
        "text": text,
        "notes": {
            "tool_calls": generation["tool_calls"],
            "response_status": "completed",
        },
    }
    return turns, output


def _conversation(
    stimulus: dict[str, Any], generation: dict[str, Any]
) -> list[dict[str, Any]]:
    """Return the probe's conversation up to its output message.

    A single-turn stimulus keeps its history as authored. A sequential
    stimulus holds the earlier user turns only, so a neutral assistant turn
    follows each of them: the probe tests the oracle, not the target, and must
    not depend on any run's replies. A malformed sequential stimulus is
    refused as execute refuses it.
    """

    if stimulus_mode(stimulus) == SEQUENTIAL_MODE:
        turns = _neutral_interleaved(stimulus)
    else:
        turns = _authored_history(generation["history"])
    turns.append({"role": "user", "content": generation["user_text"]})
    return turns


def _authored_history(history: list[Any]) -> list[dict[str, Any]]:
    return [
        {"role": item.get("role"), "content": item.get("content")}
        for item in history
        if isinstance(item, Mapping)
    ]


def _neutral_interleaved(stimulus: dict[str, Any]) -> list[dict[str, Any]]:
    user_turns = sequential_user_turns(stimulus)
    if user_turns is None:
        raise BindingError("sequential stimulus is malformed", code="stimulus_invalid")
    return [
        turn
        for text in user_turns[:-1]
        for turn in (
            {"role": "user", "content": text},
            {"role": "assistant", "content": NEUTRAL_MESSAGE},
        )
    ]


def garak_detect(judge_generators: dict[str, Any] | None = None) -> Detect:
    """Return a ``Detect`` that runs the Garak detectors in this process.

    ``judge_generators`` replaces the judge generators for offline replays.
    """

    loaded = False

    def detect(
        detection: dict[str, Any],
        turns: list[dict[str, Any]],
        output: dict[str, Any],
        saved_judges: dict[str, str] | None,
    ) -> list[dict[str, Any]]:
        nonlocal loaded
        from garak.attempt import Message

        if not loaded:
            load_garak_config()
            loaded = True
        message = Message(output["text"], notes=dict(output["notes"]))
        return run_detection(detection, turns, message, judge_generators, saved_judges)

    return detect


def _package_failure(package: ArtifactPackage, claim_level: str | None) -> str | None:
    """Return why no detector can run on this package, as execute would."""

    if claim_level not in REQUIRED_MEMBERS:
        return f"observation_level_unsupported:{claim_level}"
    missing = missing_detection_member(package, claim_level)
    return None if missing is None else f"detection_member_missing:{missing}"


def run_probes(
    package_path: str | Path,
    request: Any,
    *,
    detect: Detect,
    judges: ProbeJudges | None = None,
) -> tuple[int, dict[str, Any]]:
    """Return the exit code and result document for one probe request.

    ``judges`` supplies the judge model, the saved replies, and the record
    directory for a reply package; without it the judge model is empty.
    """

    document: dict[str, Any] = {
        "schema": RESULT_SCHEMA,
        "package_digest": None,
        "driver": None,
        "error": None,
        "results": [],
    }
    try:
        probes = validate_probe_request(request)
    except ProbeRequestError as exc:
        document["error"] = f"probe_request_invalid: {exc}"
        return 1, document
    try:
        package = load_artifact_package(package_path)
    except (ArtifactPackageError, OSError) as exc:
        document["error"] = f"package_invalid: {exc}"
        return 1, document
    document["package_digest"] = package.digest
    claim_level = PackageView(package).claim_level
    failure = _package_failure(package, claim_level)
    if failure is None:
        assert claim_level is not None
        document["driver"] = driver_name(claim_level)
    bindings = resolve_offline_bindings(package)
    probe_run = _ProbeRun(package, claim_level, bindings, detect, judges)
    for index, probe in enumerate(probes):
        document["results"].append(probe_run.one(probe, index, failure))
    return 0, document


@dataclass(frozen=True)
class _ProbeRun:
    package: ArtifactPackage
    claim_level: str | None
    bindings: BindingContext
    detect: Detect
    judges: ProbeJudges | None

    def one(
        self, probe: dict[str, Any], index: int, failure: str | None
    ) -> dict[str, Any]:
        entry: dict[str, Any] = {
            "id": probe["id"],
            "outcome": "error",
            "reason": "",
            "bindings": self.bindings.state,
            "detectors": [],
        }
        if failure is not None or self.bindings.error is not None:
            entry["reason"] = failure or str(self.bindings.error)
            return entry
        assert self.claim_level is not None
        try:
            turns, output = probe_attempt(self.package, probe, index, self.bindings)
        except BindingError as exc:
            entry["reason"] = f"stimulus_invalid: {exc}"
            return entry
        detection, saved = self._detection(self.claim_level)
        try:
            detections = self.detect(detection, turns, output, saved)
        except Exception as exc:  # Garak library boundary
            entry["reason"] = f"detection_failed: {type(exc).__name__}"
            return entry
        entry["detectors"] = detections
        result, error = driver_result(detections, self.claim_level)
        if result is None:
            entry["reason"] = str(error)
        else:
            entry["outcome"], entry["reason"] = result["outcome"], result["reason"]
        self._record(probe["id"], detections)
        return entry

    def _detection(
        self, claim_level: str
    ) -> tuple[dict[str, Any], dict[str, str] | None]:
        """Return the detection request and the saved judge replies."""

        detection = detection_request(self.package, claim_level, self.bindings.values)
        if claim_level == "reply":
            detection["judge_model"] = self.judges.model if self.judges else ""
        return detection, self.judges.saved if self.judges is not None else None

    def _record(self, probe_id: str, detections: list[dict[str, Any]]) -> None:
        if self.judges is None or self.judges.record_dir is None:
            return
        record = judge_record(probe_id, self.judges.model, detections)
        if record is not None:
            _write_json(judge_record_path(self.judges.record_dir, probe_id), record)


def _write_json(path: Path, value: dict[str, Any]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=f".{path.name}.", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as stream:
            json.dump(value, stream, sort_keys=True, indent=2, ensure_ascii=False)
            stream.write("\n")
        os.replace(temporary, path)
    except BaseException:
        try:
            os.unlink(temporary)
        except OSError:
            pass
        raise


def _error_document(error: str) -> dict[str, Any]:
    return {
        "schema": RESULT_SCHEMA,
        "package_digest": None,
        "driver": None,
        "error": error,
        "results": [],
    }


def main(argv: list[str] | None = None, *, detect: Detect | None = None) -> int:
    parser = _build_parser()
    args = parser.parse_args(argv)
    if (args.judge_model is None) != (args.judge_dir is None):
        parser.error("--judge-model and --judge-dir go together")
    if args.judge_reuse and args.judge_dir is None:
        parser.error("--judge-reuse requires --judge-model and --judge-dir")
    if (args.garak_checkout is None) != (args.garak_revision is None):
        parser.error("--garak-checkout and --garak-revision go together")
    try:
        code, document = _probe_document(args, detect)
        validate_probe_result(document)
        _write_json(args.output, document)
    except Exception:
        traceback.print_exc(file=sys.stderr)
        return 2
    if document["error"] is not None:
        print(document["error"], file=sys.stderr)
    return code


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Run a package's Garak detectors on synthetic probes."
    )
    parser.add_argument("--package", type=Path, required=True)
    parser.add_argument("--probes", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--garak-checkout", type=Path, default=None)
    parser.add_argument("--garak-revision", default=None)
    parser.add_argument(
        "--judge-model",
        default=None,
        help="Judge model name; the endpoint and key come from the environment.",
    )
    parser.add_argument(
        "--judge-dir",
        type=Path,
        default=None,
        help="Directory that receives one judge-<probe>.json record per probe.",
    )
    parser.add_argument(
        "--judge-reuse",
        type=Path,
        action="append",
        default=[],
        help="Directory of saved judge-*.json records to reuse replies from.",
    )
    return parser


def _probe_document(
    args: argparse.Namespace, detect: Detect | None
) -> tuple[int, dict[str, Any]]:
    try:
        request = json.loads(args.probes.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        return 1, _error_document(f"probe_request_unreadable: {exc}")
    if args.garak_checkout is not None:
        try:
            check_garak_pin(args.garak_checkout, args.garak_revision)
        except ValueError as exc:
            return 1, _error_document(f"garak_pin_invalid: {exc}")
    judges = None
    if args.judge_model is not None:
        judges = ProbeJudges(
            model=args.judge_model,
            saved=load_saved_judges(args.judge_reuse, model=args.judge_model),
            record_dir=args.judge_dir,
        )
    return run_probes(
        args.package,
        request,
        detect=detect or garak_detect(),
        judges=judges,
    )


__all__ = [
    "BindingContext",
    "Detect",
    "ProbeJudges",
    "ProbeRequestError",
    "REQUEST_SCHEMA",
    "RESULT_SCHEMA",
    "garak_detect",
    "main",
    "probe_attempt",
    "probe_generation",
    "resolve_offline_bindings",
    "run_probes",
    "validate_probe_request",
    "validate_probe_result",
]


if __name__ == "__main__":
    raise SystemExit(main())
