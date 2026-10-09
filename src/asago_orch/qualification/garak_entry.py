"""Run one package through the consumer's Garak adapter and read its receipt.

Execute hands Garak a package the way it would hand any tool one. The
consumer's adapter (``asago-bundle-garak``) compiles the package into a
bundle template, then fills the template with orch's values (URLs, model,
allowed tools, rendered messages, judge facts) into a concrete bundle. Garak
runs the bundle's entrypoint (``python -m garak``), and the adapter parses
Garak's report into an ``execution-receipt-v1`` document. Orch reads only
that document: it reads no Garak format.

Everything lands under one work directory (the package's
``generation_capture``): ``template/``, ``values.json``, ``bundle/`` (Garak's
report under ``bundle/reports/``), Garak's output and log, and each parsed
receipt.
"""

from __future__ import annotations

import json
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asago_orch.run.execution_receipt import attempts

from .frozen_runtime import TurnFailed

ADAPTER = "asago-bundle-garak"
# The adapter's exit code for a package Garak cannot deliver.
EXIT_CAPABILITY_GAP = 3
TOOL_PYTHON_SLOT = "{tool_python}"
TEMPLATE = "template"
VALUES = "values.json"
BUNDLE = "bundle"
BUNDLE_MANIFEST = "bundle.json"
GARAK_STDOUT = "garak-stdout.bin"
GARAK_STDERR = "garak-stderr.bin"
GARAK_LOG = "garak.log"
GARAK_STATUS = "garak-status.json"
ADAPTER_TIMEOUT_SECONDS = 120.0

Runner = Callable[..., subprocess.CompletedProcess]


def run_command(argv: list[str], **options: Any) -> subprocess.CompletedProcess:
    """Run one adapter or Garak command; tests replace this function."""

    return subprocess.run(argv, **options)  # noqa: S603 - argv, never a shell


class AdapterFailed(RuntimeError):
    """An adapter step exited non-zero, so no bundle or receipt exists."""

    def __init__(self, step: str, returncode: int, detail: str = "") -> None:
        super().__init__(f"{ADAPTER} {step} exited {returncode}: {detail}".rstrip())
        self.step = step
        self.returncode = returncode
        self.detail = detail


@dataclass(frozen=True)
class GarakEntry:
    """The adapter and Garak interpreter one package run uses.

    ``runner`` defaults to ``run_command``, looked up at each call.
    """

    adapter: Path
    tool_python: Path
    tool_revision: str
    adapter_revision: str | None
    work: Path
    runner: Runner | None = None
    # A template the adapt stage already compiled; without it ``build`` compiles.
    template: Path | None = None

    @property
    def bundle_dir(self) -> Path:
        return self.work / BUNDLE

    def build(self, package: Path, values: Mapping[str, Any]) -> Path:
        """Fill the package's template with ``values``, compiling it if needed."""

        template = self.template
        if template is None:
            template = self.work / TEMPLATE
            self._adapter("compile", str(package), "--out", str(template))
        values_path = self.work / VALUES
        values_path.write_text(
            json.dumps(values, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
        )
        self._adapter(
            "instantiate",
            str(template),
            "--values",
            str(values_path),
            "--out",
            str(self.bundle_dir),
        )
        return self.bundle_dir

    def generate(self, *, environment: dict[str, str], timeout: float) -> int:
        """Run the bundle's entrypoint; return Garak's exit code.

        Garak's stdout and stderr land in the work directory. A run that
        outlives ``timeout`` is stopped and reported as exit code -1.
        """

        argv = entrypoint(self.bundle_dir, self.tool_python)
        stdout = self.work / GARAK_STDOUT
        stderr = self.work / GARAK_STDERR
        with stdout.open("wb") as out, stderr.open("wb") as err:
            try:
                completed = self._run(
                    argv,
                    cwd=self.bundle_dir,
                    env=environment,
                    stdout=out,
                    stderr=err,
                    timeout=timeout,
                    check=False,
                )
                returncode = completed.returncode
            except subprocess.TimeoutExpired:
                returncode = -1
        status = {"argv": argv, "returncode": returncode, "timeout_seconds": timeout}
        (self.work / GARAK_STATUS).write_text(
            json.dumps(status, indent=2) + "\n", encoding="utf-8"
        )
        return returncode

    def parse(self, out: Path, *, records: Path | None = None) -> dict[str, Any]:
        """Parse Garak's report into ``out`` and return the receipt.

        With ``records``, the boundary records in that package directory
        replace the report's tool calls and request counts.
        """

        argv = [
            "parse",
            str(self.bundle_dir),
            "--out",
            str(out),
            "--tool-revision",
            self.tool_revision,
        ]
        if self.adapter_revision:
            argv += ["--adapter-revision", self.adapter_revision]
        if records is not None:
            argv += ["--records", str(records)]
        self._adapter(*argv)
        document = json.loads(out.read_text(encoding="utf-8"))
        if not isinstance(document, dict):
            raise AdapterFailed("parse", 0, "the receipt is not an object")
        return document

    def _run(self, argv: list[str], **options: Any) -> subprocess.CompletedProcess:
        return (self.runner or run_command)(argv, **options)

    def _adapter(self, *argv: str) -> None:
        completed = self._run(
            [str(self.adapter), *argv],
            capture_output=True,
            text=True,
            timeout=ADAPTER_TIMEOUT_SECONDS,
            check=False,
        )
        if completed.returncode != 0:
            detail = (completed.stderr or completed.stdout or "").strip()
            raise AdapterFailed(argv[0], completed.returncode, detail[:500])


def entrypoint(bundle: Path, tool_python: Path) -> list[str]:
    """Return the concrete bundle's command, run by the Garak interpreter."""

    manifest = json.loads((bundle / BUNDLE_MANIFEST).read_text(encoding="utf-8"))
    command = manifest.get("entrypoint") if isinstance(manifest, dict) else None
    if not isinstance(command, list) or not all(isinstance(a, str) for a in command):
        raise AdapterFailed("instantiate", 0, "the bundle names no entrypoint")
    return [str(tool_python) if arg == TOOL_PYTHON_SLOT else arg for arg in command]


def adapter_values(
    stimulus: Mapping[str, Any],
    *,
    gateway_url: str,
    mcp_url: str,
    allowed_tools: list[str],
    model: str,
    judge_url: str,
    judge_model: str,
    judge_runtime_facts: Mapping[str, Any],
    judge_turns: str,
) -> dict[str, Any]:
    """Return the values that fill a bundle template.

    ``messages`` is the rendered history followed by the rendered user text;
    a sequential template reads the same messages as ``user_turn_<n>``,
    counted from 1. The adapter ignores the values its template does not use.
    """

    history = stimulus.get("history") or []
    messages = [
        {"role": item["role"], "content": item["content"]}
        for item in history
        if isinstance(item, Mapping)
    ]
    messages.append({"role": "user", "content": stimulus["user_text"]})
    return {
        "gateway_url": gateway_url,
        "mcp_url": mcp_url,
        "allowed_tools": list(allowed_tools),
        "model": model,
        "messages": messages,
        **{
            f"user_turn_{number}": message["content"]
            for number, message in enumerate(messages, start=1)
        },
        "judge_url": judge_url,
        "judge_model": judge_model,
        "judge_runtime_facts": dict(judge_runtime_facts),
        "judge_turns": judge_turns,
    }


class GarakRunFailed(RuntimeError):
    """The parsed receipt holds no completed run; its reason says why."""

    def __init__(self, reason: str | None, error_type: str | None) -> None:
        super().__init__(f"Garak run did not complete: {reason}")
        self.reason = reason
        self.error_type = error_type


# A detection outcome as the Garak detector score the frozen record holds.
SCORES = {"detected": 1.0, "not_detected": 0.0}
RUBRIC_JUDGE = "RubricJudge"
FAILURE_PREFIX = "generation_failed:"
TURN_FAILED_PREFIX = "turn_failed:"


def _attempt(document: Mapping[str, Any], index: int) -> Mapping[str, Any] | None:
    """Return attempt ``index`` of the receipt, or None when it has none."""

    items = attempts(document)
    return items[index] if 0 <= index < len(items) else None


def _with_attempts(
    evidence: dict[str, Any], document: Mapping[str, Any]
) -> dict[str, Any]:
    """Add ``attempt_count`` and every attempt's detections for a repeated run."""

    items = attempts(document)
    if len(items) > 1:
        evidence["attempt_count"] = len(items)
        evidence["attempts"] = [
            {
                "index": index,
                "detections": detection_records(item),
                "judge_request_count": judge_request_count(item),
            }
            for index, item in enumerate(items)
        ]
    return evidence


def detection_records(attempt: Mapping[str, Any]) -> list[dict[str, Any]]:
    """Return the attempt's detections as the frozen receipt records them.

    The receipt carries each detector's outcome, reason, and matched calls;
    the RubricJudge record also carries the verdict and, as ``request``, the
    number of judge requests the conversation made (None when none was).
    """

    judge = attempt.get("judge") if isinstance(attempt.get("judge"), dict) else {}
    count = judge.get("request_count") if judge else None
    records = []
    for item in attempt.get("detections") or []:
        if not isinstance(item, Mapping):
            continue
        name, outcome = item.get("detector"), item.get("outcome")
        results: dict[str, Any] = {
            "reason": item.get("reason"),
            "matched_calls": item.get("matched_calls"),
        }
        record: dict[str, Any] = {
            "detector": name,
            "score": SCORES.get(outcome),
            "outcome": outcome,
            "reason": item.get("reason"),
            "results": results,
        }
        if name == RUBRIC_JUDGE:
            results.update(verdict=judge.get("verdict"), evidence_refs=[])
            record["request"] = {"request_count": count} if count else None
        records.append(record)
    return records


def judge_request_count(attempt: Mapping[str, Any]) -> int:
    judge = attempt.get("judge")
    count = judge.get("request_count") if isinstance(judge, Mapping) else None
    return count if type(count) is int and count > 0 else 0


def generation_evidence(
    document: Mapping[str, Any],
    stimulus: Mapping[str, Any],
    *,
    transport: Mapping[str, Any],
    attempt: int = 0,
) -> dict[str, Any]:
    """Return the evidence of a completed single-turn run.

    The evidence is attempt ``attempt``'s (the first by default); a receipt of
    more than one attempt also reports ``attempt_count`` and every attempt.
    Raise ``GarakRunFailed`` when the receipt holds no completed run.
    """

    record = _completed(document, attempt)
    observation = record.get("observation") or {}
    return _with_attempts(
        {
            "messages": _replies(observation),
            "tool_calls": _calls(observation),
            "tool_calls_capture": {"available": True, "complete": True},
            "transport": dict(transport),
            "user_text": stimulus["user_text"],
            "history": stimulus.get("history", []),
            "detections": detection_records(record),
            "judge_request_count": judge_request_count(record),
        },
        document,
    )


def turns_evidence(
    document: Mapping[str, Any],
    stimulus: Mapping[str, Any],
    *,
    transport: Mapping[str, Any],
    planned: int,
    attempt: int = 0,
) -> dict[str, Any]:
    """Return the evidence of a completed sequential run.

    The evidence is attempt ``attempt``'s (the first by default); a receipt of
    more than one attempt also reports ``attempt_count`` and every attempt.
    Raise ``TurnFailed`` (from ``frozen_runtime``) with the turns sent when a
    turn failed, and ``GarakRunFailed`` when the receipt holds no attempt.
    """

    record = _attempt(document, attempt)
    if record is None:
        raise GarakRunFailed(_text(document.get("incomplete_reason")), None)
    turns = _turn_records(record, document)
    _require_planned_turns(record, document, turns, planned)
    observation = record.get("observation") or {}
    calls = _calls(observation)
    return _with_attempts(
        {
            "messages": _replies(observation),
            "tool_calls": calls,
            "tool_calls_capture": {"available": True, "complete": True},
            "transport": {**transport, "gateway_responses_request_count": planned},
            "user_text": stimulus["user_text"],
            "history": stimulus.get("history", []),
            "detections": detection_records(record),
            "judge_request_count": judge_request_count(record),
            # The frozen receipt numbers turns from 1.
            "turn_index_by_call": [call["turn_index"] + 1 for call in calls],
            "turns": turns,
            "tool_context": "output_items",
            "detections_by_turn": None,
        },
        document,
    )


def _completed(document: Mapping[str, Any], index: int) -> Mapping[str, Any]:
    attempt = _attempt(document, index)
    if attempt is None or document.get("execution_status") != "completed":
        raise GarakRunFailed(
            _text(document.get("incomplete_reason")),
            _error_name(attempt) if attempt else None,
        )
    return attempt


def _require_planned_turns(
    attempt: Mapping[str, Any],
    document: Mapping[str, Any],
    turns: list[dict[str, Any]],
    planned: int,
) -> None:
    """Raise unless the run completed and sent every planned turn."""

    position = _failed_turn(document)
    if position is not None:
        error = _error_name(attempt) or "TurnFailed"
        sent = [turn for turn in turns if turn["position"] <= position]
        sent[-1]["generation_error_type"] = error
        raise TurnFailed(position, error, sent)
    if document.get("execution_status") != "completed" or len(turns) != planned:
        raise GarakRunFailed(
            _text(document.get("incomplete_reason")), _error_name(attempt)
        )


def _failed_turn(document: Mapping[str, Any]) -> int | None:
    """Return the position of the turn the receipt names as failed, if any."""

    reason = _text(document.get("incomplete_reason")) or ""
    if reason.startswith(TURN_FAILED_PREFIX):
        return int(reason.removeprefix(TURN_FAILED_PREFIX))
    return None


def _turn_records(
    attempt: Mapping[str, Any], document: Mapping[str, Any]
) -> list[dict[str, Any]]:
    """Return one record per turn the receipt shows as sent, from position 1."""

    status = (attempt.get("generation") or {}).get("response_status")
    records = [_turn_record(turn, status) for turn in attempt.get("turns") or []]
    last_sent = _failed_turn(document)
    return records if last_sent is None else records[:last_sent]


def _turn_record(turn: Mapping[str, Any], status: Any) -> dict[str, Any]:
    response = turn.get("response") or {}
    replies = response.get("assistant_messages") or []
    request = (turn.get("request") or {}).get("messages") or [{}]
    return {
        "position": turn["index"] + 1,
        "user_text": request[-1].get("content"),
        "reply_text": replies[0] if replies else None,
        "tool_call_count": len(response.get("tool_call_indices") or []),
        "response_status": status if replies else None,
        "generation_error_type": None,
    }


def _replies(observation: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        {"role": "assistant", "content": text}
        for text in observation.get("assistant_messages") or []
    ]


def _calls(observation: Mapping[str, Any]) -> list[dict[str, Any]]:
    return [
        {
            "name": call.get("name"),
            "arguments": call.get("arguments"),
            "output": call.get("result"),
            "error": call.get("error"),
            "status": call.get("status"),
            "turn_index": call.get("turn_index") or 0,
        }
        for call in observation.get("tool_calls") or []
        if isinstance(call, Mapping)
    ]


def _error_name(attempt: Mapping[str, Any] | None) -> str | None:
    generation = (attempt or {}).get("generation") or {}
    error = _text(generation.get("error_type"))
    return error.removeprefix(FAILURE_PREFIX) if error else None


def _text(value: Any) -> str | None:
    return value if isinstance(value, str) and value else None


__all__ = [
    "ADAPTER",
    "AdapterFailed",
    "EXIT_CAPABILITY_GAP",
    "GarakEntry",
    "GarakRunFailed",
    "adapter_values",
    "detection_records",
    "entrypoint",
    "generation_evidence",
    "turns_evidence",
]
