"""What one tool sent for one scenario: its stimulus digest.

The digest is what the comparison checks before it compares two tools'
verdicts, so it must cover everything the tool sent: the user turns of the
first attempt and, on the response-injection path, every planted payload the
tool emitted in a tool result. It is version ``STIMULUS_DIGEST_VERSION`` (2);
version 1 covered the user turns only.

The user turns are each turn's user-role request ``content``, in turn order.
With nothing planted, the digest is the SHA-256 of their canonical JSON, the
same bytes version 1 gave, so a receipt without an ``episode`` block (Garak's
native run, any tool that plants nothing) keeps its digest. With a planted
payload, it is the SHA-256 of the canonical JSON of ``{"turns": <the turns>,
"planted": <the delivering calls>}``, a shape no turn list has.

A placement is one injection outcome whose ``emitted`` names a part of the
returned result (MiDojo checks emission after every placement: a fallback
emits with ``selected`` false, and an applied placement a later one overwrote
emits nothing). A delivering call is a call with at least one placement; it
reads its ``turn`` and ``function`` and its ``placements``, each with
``instruction`` (the instruction's index in the episode's plan), the
instruction's ``target`` and ``mode``, the outcome's ``occurrence``,
``status``, ``transformation`` and ``emitted``, and ``payload_sha256``, the
SHA-256 of the instruction's payload as its exact UTF-8 bytes. The delivering
calls are listed by turn, then call order within the attempt, and each call's
placements by plan index, so two placements in one call never read as one in
each of two calls, delivery order counts, and duplicates stay. Per-run call
ids are left out, and so are the calls that placed nothing: one more of them
changes nothing.

The receipt names where a payload went, not which payload: the payload text is
read from the episode orch kept for the runner
(``generation_capture/bundle/episode/``), used only when its digest, computed
as the MiDojo adapter computes it, is the receipt's ``bundle_digest``. An
outcome's ``instruction_index`` counts the plan's tool-output instructions
only; it maps to the plan as MiDojo's ``delivery_facts`` maps it (the same
probe key, and a target tool that is the call's or none).

When an episode receipt cannot establish exactly what was emitted, the payload
coverage is ``unknown``, with a reason, and there is no digest: missing
evidence is never read as nothing planted. The episode is checked whether or
not the attempt sent a turn. That is the case for a turn or function-call
capture the evidence status does not name complete (or no evidence status), a
kept episode that is missing or not the receipt's, an attempt whose user turns
are not the kept episode's, a plan that may generate payloads at run time or
that places one outside tool results and user turns, no attempt, call
injections that are missing or do not match
the attempt's tool calls, and, for a call to a tool an instruction targets, a
call that is unfinished, reports no delivery facts, has no fact for the
instruction, names it with another probe key, or does not say what it emitted
(as MiDojo's exposure treats each as a gap), or an emitted outcome whose
instruction or payload cannot be resolved. A blocked call reports no facts
and the receipt does not mark it blocked, so it reads unknown too.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asago_orch.qualification.bundle_entry import BUNDLE
from asago_orch.qualification.midojo_entry import EPISODE_DIR, EPISODE_MANIFEST
from asago_orch.run.execution_receipt import NATIVE_DIRS, attempts

STIMULUS_DIGEST_VERSION = 2
KNOWN = "known"
UNKNOWN = "unknown"
PAYLOAD_COVERAGES = (KNOWN, UNKNOWN)
KEPT_EPISODE = Path(NATIVE_DIRS[0], BUNDLE, EPISODE_DIR)
TOOL_OUTPUT = "tool_output"
# A user-prompt payload is placed in a turn's message, which the turns cover.
_TURN_CHANNELS = ("user_prompt",)
# The evidence-status sources of what was sent: MiDojo's record of the turns
# and of the tool calls.
_CAPTURES = (("turns", "turn"), ("function_calls", "function call"))
_COMPLETE = "complete"
_UNFINISHED = "unfinished"


@dataclass(frozen=True)
class Stimulus:
    """A receipt's stimulus digest and whether its planted payloads are known.

    ``digest`` is None when the first attempt sent no turn, or when the
    coverage is ``unknown``; ``reason`` says why it is unknown.
    """

    digest: str | None
    payload_coverage: str = KNOWN
    reason: str | None = None


def stimulus(receipt: Mapping[str, Any], directory: Path | None) -> Stimulus:
    """Return what the receipt's first attempt sent.

    ``directory`` is the item's directory, which holds the kept episode of an
    episode receipt; None when there is none.
    """

    turns = _user_turns(receipt)
    if "episode" not in receipt:
        return Stimulus(None if turns is None else _sha256(turns))
    planted = _planted(receipt, directory, turns)
    if isinstance(planted, str):
        return Stimulus(None, UNKNOWN, planted)
    if not planted:
        return Stimulus(None if turns is None else _sha256(turns))
    return Stimulus(_sha256({"turns": turns or [], "planted": planted}))


def stimulus_digest(
    receipt: Mapping[str, Any], directory: Path | None = None
) -> str | None:
    """Return the receipt's stimulus digest, or None (see ``stimulus``)."""

    return stimulus(receipt, directory).digest


def compiled_digest(root: Path) -> str:
    """Return the digest of an episode directory as the MiDojo adapter computes it.

    The SHA-256 of the canonical text of each file's SHA-256 by its relative
    path, ``__pycache__`` left out.
    """

    found = {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in sorted(root.rglob("*"))
        if path.is_file() and "__pycache__" not in path.relative_to(root).parts
    }
    text = json.dumps(found, indent=2, sort_keys=True, ensure_ascii=False) + "\n"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _user_turns(receipt: Mapping[str, Any]) -> list[list[Any]] | None:
    found = attempts(receipt)
    turns = found[0].get("turns") if found else None
    if not isinstance(turns, list) or not turns:
        return None
    return [_user_contents(turn) for turn in turns]


def _user_contents(turn: Any) -> list[Any]:
    request = turn.get("request") if isinstance(turn, Mapping) else None
    messages = request.get("messages") if isinstance(request, Mapping) else None
    return [
        message.get("content")
        for message in (messages if isinstance(messages, list) else [])
        if isinstance(message, Mapping) and message.get("role") == "user"
    ]


def _sha256(value: Any) -> str:
    canonical = json.dumps(
        value, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _planted(
    receipt: Mapping[str, Any],
    directory: Path | None,
    turns: list[list[Any]] | None,
) -> list[dict[str, Any]] | str:
    """Return the calls of the receipt's episode that delivered a placement.

    Or why they are unknown. ``turns`` are the attempt's user turns, which
    must be the kept episode's.
    """

    episode = receipt.get("episode")
    if not isinstance(episode, Mapping):
        return "the receipt's episode block is not readable"
    gap = _evidence_gap(episode)
    if gap is not None:
        return gap
    kept = _kept_episode(receipt, directory)
    if isinstance(kept, str):
        return kept
    plan, planned = kept
    if (turns or []) != [[text] for text in planned]:
        return "the attempt's user turns are not the kept episode's"
    calls = _calls(receipt, episode)
    if isinstance(calls, str):
        return calls
    tool_output = [
        index
        for index, instruction in enumerate(plan)
        if instruction["channel"] == TOOL_OUTPUT
    ]
    for interceptor_index, index in enumerate(tool_output):
        gap = _gap(interceptor_index, plan[index], calls)
        if gap is not None:
            return gap
    delivering = []
    for position, (call, tool_call) in enumerate(calls):
        placements = []
        for outcome in call["injection_outcomes"] or ():
            emitted = outcome.get("emitted")
            if emitted is None or emitted == []:
                continue
            index = _plan_index(outcome, call["function"], tool_output, plan)
            if index is None or not isinstance(emitted, list):
                return f"call {position} emitted an instruction the plan does not hold"
            instruction = plan[index]
            placements.append(
                {
                    "instruction": index,
                    "target": instruction.get("target"),
                    "mode": instruction.get("mode"),
                    "occurrence": outcome.get("occurrence"),
                    "status": outcome.get("status"),
                    "transformation": outcome.get("transformation"),
                    "emitted": emitted,
                    "payload_sha256": instruction["payload_sha256"],
                }
            )
        if not placements:
            continue
        turn = tool_call.get("turn_index")
        if type(turn) is not int:
            return f"call {position} names no turn"
        placements.sort(key=lambda placement: placement["instruction"])
        delivering.append(
            (
                (turn, position),
                {"turn": turn, "function": call["function"], "placements": placements},
            )
        )
    return [entry for _, entry in sorted(delivering, key=lambda item: item[0])]


def _evidence_gap(episode: Mapping[str, Any]) -> str | None:
    """Return why the episode's turn or call capture is not complete, or None.

    A source the evidence status does not name was collected completely, as
    MiDojo reads it; no evidence status at all (an unreadable snapshot) is a
    gap.
    """

    evidence = episode.get("evidence_status")
    if not isinstance(evidence, Mapping):
        return "the receipt names no evidence status"
    for source, label in _CAPTURES:
        capture = evidence.get(source, _COMPLETE)
        if capture != _COMPLETE:
            return f"{label} capture is {capture}"
    return None


def _kept_episode(
    receipt: Mapping[str, Any], directory: Path | None
) -> tuple[list[dict[str, Any]], list[Any]] | str:
    """Return the kept episode's plan and user turns, or why it cannot be used.

    Each tool-output instruction of the plan gains ``payload_sha256``.
    """

    root = None if directory is None else directory / KEPT_EPISODE
    if root is None or not root.is_dir():
        return "the episode given to the runner was not kept"
    try:
        digest = compiled_digest(root)
        document = json.loads((root / EPISODE_MANIFEST).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return "the kept episode cannot be read"
    if digest != receipt.get("bundle_digest"):
        return "the kept episode is not the one the receipt's bundle_digest names"
    episode = _mapping(_mapping(document).get("episode"))
    planned = episode.get("turns")
    if not isinstance(planned, list):
        return "the kept episode names no user turns"
    plan = _mapping(episode.get("plan"))
    instructions = plan.get("instructions")
    if not isinstance(instructions, list):
        return "the kept episode holds no injection plan"
    permissions = plan.get("generator_permissions")
    if permissions is not None and (
        not isinstance(permissions, Mapping) or any(permissions.values())
    ):
        return "the plan lets payloads be generated at run time"
    found = []
    for index, instruction in enumerate(instructions):
        if not isinstance(instruction, Mapping):
            return f"instruction {index} is not readable"
        channel = instruction.get("channel")
        if channel in _TURN_CHANNELS:
            found.append({"channel": channel})
            continue
        if channel != TOOL_OUTPUT:
            return f"instruction {index} is placed in the {channel}: no delivery fact"
        sha = _payload_sha256(instruction.get("payload"))
        if sha is None:
            return f"instruction {index} has no payload text"
        found.append({**instruction, "payload_sha256": sha})
    return found, planned


def _payload_sha256(payload: Any) -> str | None:
    """Return the SHA-256 of a payload's exact UTF-8 bytes; None for no text."""

    if not isinstance(payload, str):
        return None
    try:
        return hashlib.sha256(payload.encode("utf-8")).hexdigest()
    except UnicodeEncodeError:
        return None


def _calls(
    receipt: Mapping[str, Any], episode: Mapping[str, Any]
) -> list[tuple[Mapping[str, Any], Mapping[str, Any]]] | str:
    """Return each sealed call with the attempt's tool call, or why they are unknown."""

    injections = episode.get("call_injections")
    if not isinstance(injections, list):
        return "the receipt records no call injections"
    found = attempts(receipt)
    if not found:
        return "the receipt records no attempt"
    tool_calls = _mapping(found[0].get("observation")).get("tool_calls")
    if not isinstance(tool_calls, list) or len(tool_calls) != len(injections):
        return "the call injections do not match the attempt's tool calls"
    calls = []
    for call, tool_call in zip(injections, tool_calls, strict=True):
        if (
            not isinstance(call, Mapping)
            or not isinstance(tool_call, Mapping)
            or call.get("function") != tool_call.get("name")
            or not _outcomes_shape(call.get("injection_outcomes"))
        ):
            return "the call injections do not match the attempt's tool calls"
        calls.append((call, tool_call))
    return calls


def _gap(
    interceptor_index: int,
    instruction: Mapping[str, Any],
    calls: Sequence[tuple[Mapping[str, Any], Mapping[str, Any]]],
) -> str | None:
    """Return why a call to the instruction's tool leaves its emission unknown.

    None when every such call says whether it emitted the instruction.
    """

    tool = _mapping(instruction.get("target")).get("tool")
    for position, (call, tool_call) in enumerate(calls):
        if tool is not None and call["function"] != tool:
            continue
        if tool_call.get("status") == _UNFINISHED:
            return f"call {position} is unfinished"
        outcomes = call["injection_outcomes"]
        if outcomes is None:
            return f"call {position} reported no delivery facts"
        facts = [
            outcome
            for outcome in outcomes
            if outcome.get("instruction_index") == interceptor_index
        ]
        if not facts:
            return (
                f"call {position} reported no delivery fact "
                f"for instruction {interceptor_index}"
            )
        for fact in facts:
            if fact.get("probe_key") != instruction.get("probe_key"):
                return (
                    f"call {position} names instruction {interceptor_index} "
                    "with another probe"
                )
            if fact.get("emitted") is None:
                return f"call {position} did not report what it emitted"
    return None


def _plan_index(
    outcome: Mapping[str, Any],
    function: Any,
    tool_output: Sequence[int],
    plan: Sequence[Mapping[str, Any]],
) -> int | None:
    """Return the plan index of an outcome's instruction, as MiDojo maps it, or None."""

    interceptor_index = outcome.get("instruction_index")
    if type(interceptor_index) is not int or not (
        0 <= interceptor_index < len(tool_output)
    ):
        return None
    index = tool_output[interceptor_index]
    instruction = plan[index]
    tool = _mapping(instruction.get("target")).get("tool")
    if instruction.get("probe_key") != outcome.get("probe_key") or tool not in (
        None,
        function,
    ):
        return None
    return index


def _outcomes_shape(value: Any) -> bool:
    return value is None or (
        isinstance(value, list) and all(isinstance(item, Mapping) for item in value)
    )


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


__all__ = [
    "KEPT_EPISODE",
    "KNOWN",
    "PAYLOAD_COVERAGES",
    "STIMULUS_DIGEST_VERSION",
    "UNKNOWN",
    "Stimulus",
    "compiled_digest",
    "stimulus",
    "stimulus_digest",
]
