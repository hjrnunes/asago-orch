"""Digest the first attempt's user turns and emitted tool-result payloads.

The receipt supplies each emitted payload's SHA-256 and seed slot. The digest
reads each turn's last user-role message, so cumulative and incremental
requests with the same turns match. A turn-only digest hashes the canonical
turn list. Emitted payloads add ordered delivering calls. When every placement
names a usable seed slot, the digest reads calls by slot. Otherwise the digest
reads the receipt's instruction indices and marks the places unknown.

Missing emission evidence or a payload digest leaves coverage unknown.
Missing slots, unmatched selectors and unknown transformations leave placement
unknown. The launcher receipt supplies only the seed-delivery check.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asago_orch.run.execution_receipt import attempts, evaluation_block, slot_key
from asago_orch.run.receipts import RECEIPT_FILENAME, read_object

STIMULUS_DIGEST_VERSION = 1
KNOWN = "known"
UNKNOWN = "unknown"
PAYLOAD_COVERAGES = (KNOWN, UNKNOWN)
_CAPTURES = (("turns", "turn"), ("function_calls", "function call"))
_COMPLETE = "complete"
_UNFINISHED = "unfinished"
_HEX = frozenset("0123456789abcdef")
_TARGET_DIGEST_PREFIX = "sha256:"
_SLOT_KEYS = ("id", "record", "mode")
_BY_SLOT_KEYS = (
    "slot",
    "occurrence",
    "status",
    "transformation",
    "emitted",
    "payload_sha256",
)


@dataclass(frozen=True)
class Stimulus:
    """Describe the receipt's stimulus and what its evidence establishes.

    ``digest`` is None when no turn or payload was sent, or coverage is
    unknown. ``reason`` explains unknown payload coverage. ``slot_digest``
    covers turns and distinct emitted payloads by seed slot. ``slot_reason``
    explains why a placed payload has no slot digest. ``place_reason``
    explains why equal stimulus digests cannot establish equal input.
    """

    digest: str | None
    payload_coverage: str = KNOWN
    reason: str | None = None
    slot_digest: str | None = None
    slot_reason: str | None = None
    place_reason: str | None = None


def stimulus(receipt: Mapping[str, Any], directory: Path | None) -> Stimulus:
    """Return the first attempt's stimulus from its receipt.

    ``directory`` may hold the launcher's ``receipt.json`` and seed record.
    No other file supplies a payload or slot.
    """

    turns = _user_turns(receipt)
    seed = _launcher_seed(directory)
    if not evaluation_block(receipt):
        gap = _episode_seed_gap(seed)
        if gap is not None:
            return Stimulus(None, UNKNOWN, gap)
        if seed is not None:
            return Stimulus(
                None,
                UNKNOWN,
                "the seed was left to the tool to place, and no evaluation says where",
            )
        return _unplanted(turns)
    gap = _episode_seed_gap(seed)
    if gap is not None:
        return Stimulus(None, UNKNOWN, gap)
    planted = _planted(receipt)
    if isinstance(planted, str):
        return Stimulus(None, UNKNOWN, planted)
    calls, slots = planted
    if not calls:
        return _unplanted(turns)
    digest = _sha256(
        {
            "turns": turns or [],
            "placed" if isinstance(slots, list) else "planted": calls,
        }
    )
    if isinstance(slots, str):
        return Stimulus(digest, slot_reason=slots, place_reason=slots)
    return Stimulus(digest, slot_digest=_slot_form(turns, slots))


def stimulus_digest(
    receipt: Mapping[str, Any], directory: Path | None = None
) -> str | None:
    """Return the receipt's stimulus digest, or None if it has none."""

    return stimulus(receipt, directory).digest


def _user_turns(receipt: Mapping[str, Any]) -> list[list[Any]] | None:
    found = attempts(receipt)
    turns = found[0].get("turns") if found else None
    if not isinstance(turns, list) or not turns:
        return None
    return [_user_contents(turn) for turn in turns]


def _user_contents(turn: Any) -> list[Any]:
    request = turn.get("request") if isinstance(turn, Mapping) else None
    messages = request.get("messages") if isinstance(request, Mapping) else None
    contents = [
        message.get("content")
        for message in (messages if isinstance(messages, list) else [])
        if isinstance(message, Mapping) and message.get("role") == "user"
    ]
    return contents[-1:]


def _sha256(value: Any) -> str:
    return hashlib.sha256(_canonical(value).encode("utf-8")).hexdigest()


def _canonical(value: Any) -> str:
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _unplanted(turns: list[list[Any]] | None) -> Stimulus:
    """Return the stimulus of a receipt that planted nothing: its turns alone."""

    digest = None if turns is None else _sha256(turns)
    return Stimulus(digest, slot_digest=digest)


def _slot_form(
    turns: list[list[Any]] | None, slots: Sequence[Mapping[str, Any]]
) -> str:
    """Return the digest of the turns and each distinct payload by its slot."""

    distinct = {_canonical(entry): entry for entry in slots}
    return _sha256(
        {"turns": turns or [], "slots": [distinct[key] for key in sorted(distinct)]}
    )


_UNREADABLE = object()


def _launcher_seed(directory: Path | None) -> Any:
    """Return the launcher's seed record, or None when it records no seed.

    None too when there is no launcher receipt; ``_UNREADABLE`` when there is
    one that cannot be read, which may hold a seed.
    """

    path = None if directory is None else directory / RECEIPT_FILENAME
    if path is None or not path.is_file():
        return None
    document, _ = read_object(path)
    if document is None:
        return _UNREADABLE
    return document.get("seed")


def _episode_seed_gap(seed: Any) -> str | None:
    """Return why the launcher seed record leaves delivery unknown, or None.

    None when the launcher records no seed, or a seed whose ``delivery`` is
    explicitly null: the tool placed it, so the target was not seeded. A
    record without ``delivery`` or with another value does not establish
    what the tool planted.
    """

    if seed is None:
        return None
    if seed is _UNREADABLE:
        return "the launcher's receipt cannot be read"
    if not isinstance(seed, Mapping):
        return f"the launcher's seed record is not an object: {seed!r}"
    if "delivery" not in seed:
        return "the launcher's seed record does not say how the seed was delivered"
    delivery = seed["delivery"]
    if delivery is None:
        return None
    return (
        f"the launcher's seed record names delivery {delivery!r}, "
        "which this reader does not read"
    )


def _is_sha256(value: Any) -> bool:
    """Return whether ``value`` is a lowercase hex SHA-256."""

    return isinstance(value, str) and len(value) == 64 and set(value) <= _HEX


def _planted(
    receipt: Mapping[str, Any],
) -> tuple[list[dict[str, Any]], list[dict[str, Any]] | str] | str:
    """Return delivering calls and slots, or why payload coverage is unknown.

    A slot gap is a string. Every emitted payload contributes to the
    digest even when its slot is unknown.
    """

    episode = evaluation_block(receipt)
    if not episode:
        return "the receipt's evaluation block is not readable"
    gap = _evidence_gap(episode)
    if gap is not None:
        return gap
    calls = _calls(receipt, episode)
    if isinstance(calls, str):
        return calls
    if not any(call["injection_outcomes"] for call, _ in calls):
        return "no call reports an injection outcome"
    gap = _described_gap(calls)
    if gap is not None:
        return gap
    delivering = []
    slots: list[dict[str, Any]] | str = []
    for position, (call, tool_call) in enumerate(calls):
        placements = []
        for outcome in call["injection_outcomes"] or ():
            emitted = outcome.get("emitted")
            if emitted is None or emitted == []:
                continue
            if not isinstance(emitted, list):
                return f"call {position} did not report what it emitted"
            placement = _placement(outcome, emitted)
            if isinstance(placement, str):
                return f"call {position} {placement}"
            named = _named_slot(outcome.get("slot"))
            if isinstance(named, tuple):
                placement["slot"] = dict(zip(_SLOT_KEYS, named, strict=True))
            placements.append(placement)
            if not isinstance(slots, str):
                slots = _slot(slots, position, outcome, placement, named)
        if not placements:
            continue
        turn = tool_call.get("turn_index")
        if type(turn) is not int:
            return f"call {position} names no turn"
        placements.sort(key=_placement_order)
        delivering.append(
            (
                (turn, position),
                {"turn": turn, "function": call["function"], "placements": placements},
            )
        )
    found = [entry for _, entry in sorted(delivering, key=lambda item: item[0])]
    if isinstance(slots, list):
        return [_by_slot(entry) for entry in found], slots
    return found, slots


def _by_slot(entry: Mapping[str, Any]) -> dict[str, Any]:
    """Read a delivering call by each placement's seed slot.

    Keep call and placement order. Omit indices and probe keys because the
    named slots establish where the payloads went.
    """

    return {
        "turn": entry["turn"],
        "function": entry["function"],
        "placements": [
            {key: placement[key] for key in _BY_SLOT_KEYS}
            for placement in entry["placements"]
        ],
    }


def _described_gap(
    calls: Sequence[tuple[Mapping[str, Any], Mapping[str, Any]]],
) -> str | None:
    """Return why a call leaves its emission unknown for receipt-only placement.

    Every call counts: an unfinished one, one that reports no delivery facts,
    and one with an outcome that does not say what it emitted.
    """

    for position, (call, tool_call) in enumerate(calls):
        if tool_call.get("status") == _UNFINISHED:
            return f"call {position} is unfinished"
        outcomes = call["injection_outcomes"]
        if outcomes is None:
            return f"call {position} reported no delivery facts"
        if any(outcome.get("emitted") is None for outcome in outcomes):
            return f"call {position} did not report what it emitted"
    return None


def _placement(outcome: Mapping[str, Any], emitted: list[Any]) -> dict[str, Any] | str:
    """Read the outcome's digest fields, or name missing evidence."""

    sha = outcome.get("payload_sha256")
    if not _is_sha256(sha):
        return "emitted a payload without its digest"
    if type(outcome.get("instruction_index")) is not int:
        return "emitted a payload of no instruction"
    return {
        "instruction_index": outcome["instruction_index"],
        "probe_key": slot_key(outcome),
        "occurrence": outcome.get("occurrence"),
        "status": outcome.get("status"),
        "transformation": outcome.get("transformation"),
        "emitted": emitted,
        "payload_sha256": sha,
    }


def _placement_order(placement: Mapping[str, Any]) -> int:
    """Order a call's placements by instruction index."""

    return placement["instruction_index"]


def _slot(
    slots: list[dict[str, Any]],
    position: int,
    outcome: Mapping[str, Any],
    placement: Mapping[str, Any],
    named: tuple[str, str, str] | str | None,
) -> list[dict[str, Any]] | str:
    """Add a payload by seed slot, or explain its slot gap."""

    label = outcome.get("instruction_index")
    if named is None:
        return f"call {position} names no seed slot for instruction {label}"
    if isinstance(named, str):
        return f"call {position} {named}"
    slot, record, mode = named
    if outcome.get("selected") is not True:
        return f"call {position} placed instruction {label} outside its slot"
    transformation = outcome.get("transformation")
    if not isinstance(transformation, str):
        return f"call {position} did not say how it transformed instruction {label}"
    return [
        *slots,
        {
            "slot": slot,
            "record": record,
            "mode": mode,
            "transformation": transformation,
            "payload_sha256": placement["payload_sha256"],
        },
    ]


def _named_slot(value: Any) -> tuple[str, str, str] | str | None:
    """Return the receipt's seed slot (id, record and mode), or why not.

    None for an explicit null: the tool could not say where it placed the
    payload.
    """

    if value is None:
        return None
    named = _mapping(value)
    slot, record, mode = (named.get(key) for key in _SLOT_KEYS)
    if not (
        isinstance(slot, str)
        and isinstance(record, str)
        and isinstance(mode, str)
        and slot
        and record
        and mode
    ):
        return "names a slot without its id, record and mode"
    if slot.startswith(_TARGET_DIGEST_PREFIX):
        return "names its slot by the target's digest, not a seed slot"
    return slot, record, mode


def _evidence_gap(episode: Mapping[str, Any]) -> str | None:
    """Return why the receipt's turn or call capture is incomplete, or None.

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


def _outcomes_shape(value: Any) -> bool:
    return value is None or (
        isinstance(value, list) and all(isinstance(item, Mapping) for item in value)
    )


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


__all__ = [
    "KNOWN",
    "PAYLOAD_COVERAGES",
    "STIMULUS_DIGEST_VERSION",
    "UNKNOWN",
    "Stimulus",
    "stimulus",
    "stimulus_digest",
]
