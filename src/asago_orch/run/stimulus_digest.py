"""What one tool sent for one scenario: its stimulus digest.

The digest is what the comparison checks before it compares two tools'
verdicts, so it must cover everything the tool sent: the user turns of the
first attempt and, on the response-injection path, every planted payload the
tool emitted in a tool result. It is version ``STIMULUS_DIGEST_VERSION`` (4);
version 1 covered the user turns only, version 2 left out the seed slot an
injection outcome names, which version 3 digests, and version 4 digests the
last user message of each turn, so a Garak receipt (which repeats the earlier
turns in each request) reads as a MiDojo one (which sends only the new
message).

The user turns are each turn's last user-role request ``content``, in turn
order. With nothing planted, the digest is the SHA-256 of their canonical
JSON. With a planted payload, it is the SHA-256 of the canonical JSON of
``{"turns": <the turns>, "planted": <the delivering calls>}``, a shape no
turn list has.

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

An outcome may give its payload's digest itself (``payload_sha256``: the
SHA-256 of the placed text's exact UTF-8 bytes before any transformation,
null when it emitted nothing or the tool cannot say), as a generated payload
must. An emitted outcome that carries it is read as the receipt gives it
(its ``instruction_index``, ``slot_key``, ``occurrence``, ``status``,
``transformation``, ``emitted`` and ``payload_sha256``), and a null one is
unknown; an outcome without it reads the kept episode as above, so a receipt
written before the field reads the same. When some outcome carries it and
every emitted one does, the kept episode is not needed: without it, every
call counts as one an instruction targets.

A receipt without an evaluation block whose launcher record (``receipt.json``'s
``seed``) says the target planted a seed was written before orch stopped
seeding targets: its digest covers the turns and each seed item by slot,
``{"turns": <the turns>, "slots": <each distinct {slot, record, mode,
payload_sha256}>}``, read from the seed file that run wrote for the target
(kept in the item's runtime state) when its digest is the record's. A seed
record that does not let it say so is unknown. A receipt written now names a
null ``delivery`` (the tool's interceptor places the seed), so it reads
through its evaluation. An episode receipt's ``slot_digest`` is the same
form over the payloads it emitted in their seed slots, so the comparison can
tell identical text in the same slot as the same input whichever channel
delivered it. An outcome that names its seed slot (``slot``: its ``id``,
``record`` and ``mode``) counts there, with or without a kept episode and
over the kept episode's ``placements``; one written before the field reads
those ``placements``. A null ``slot`` (the tool could not say where it
placed the payload) and a slot named by MiDojo's ``sha256:`` target digest
leave the slots unknown; neither is recovered from the plan.

A placement whose outcome names its seed slot carries that ``slot`` in the
digest too, so two receipts that name different slots, records or modes are
different input. When every placement names one and the slots are known,
the receipt says what was placed where: the digest is then ``{"turns": <the
turns>, "placed": <the delivering calls>}``, each placement read by its
``slot``, ``occurrence``, ``status``, ``transformation``, ``emitted`` and
``payload_sha256`` alone (no plan instruction, target or instruction index),
a call's placements in instruction order, as without the slot. The calls
keep their order and the placements their order and count, and a run read
with its kept episode gives the digest of the same run read from its receipt
alone.
"""

from __future__ import annotations

import hashlib
import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from asago_orch.qualification.bundle_entry import BUNDLE
from asago_orch.qualification.midojo_entry import EPISODE_DIR
from asago_orch.qualification.midojo_package import (
    compiled_document_path,
    episode_envelope_problem,
)
from asago_orch.qualification.package_seed import (
    DELIVERED_AT_START,
    DELIVERED_BY_COMMAND,
    SEED_FILENAME,
)
from asago_orch.run.execution_receipt import (
    NATIVE_DIRS,
    attempts,
    evaluation_block,
    slot_key,
)
from asago_orch.run.receipts import RECEIPT_FILENAME, read_object

STIMULUS_DIGEST_VERSION = 4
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
# Where execute keeps an item's service state: each service's directory holds
# the seed file an older run wrote for it (``<service>/target-seed.json``).
RUNTIME_STATE = "runtime_state"
# How an older launcher's seed record says the target received the seed.
_TARGET_DELIVERIES = (DELIVERED_AT_START, DELIVERED_BY_COMMAND)
_HEX = frozenset("0123456789abcdef")
# The target plants a seed item's text as it is.
_IDENTITY = "identity"
# How MiDojo names a slot by its target (``sha256:<hex>``); a receipt names
# the seed slot instead.
_TARGET_DIGEST_PREFIX = "sha256:"
# A named slot's keys, in a receipt and in the digest.
_SLOT_KEYS = ("id", "record", "mode")
# What a placement whose receipt names its seed slot reads (``_by_slot``).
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
    """A receipt's stimulus digest and whether its planted payloads are known.

    ``digest`` is None when the first attempt sent no turn, or when the
    coverage is ``unknown``; ``reason`` says why it is unknown.
    ``slot_digest`` is the digest of the user turns and the payloads by slot
    alone, whatever their channel: the digest itself for a receipt that
    planted nothing or whose payloads went in through the seed step
    (``seeded``, a receipt written before orch stopped seeding targets), None
    when the slots of an episode's placements are not known (``slot_reason``
    says why). ``place_reason`` says why the digest
    does not establish what was placed where (an episode read from its
    receipt alone, with no kept plan, or a placement that does not say how it
    transformed its text): its payloads are known, but it is the same input
    as no other run's. An episode whose receipt names the seed slot of every
    placement establishes it, kept plan or not, and has a ``slot_digest``.
    """

    digest: str | None
    payload_coverage: str = KNOWN
    reason: str | None = None
    slot_digest: str | None = None
    seeded: bool = False
    slot_reason: str | None = None
    place_reason: str | None = None


def stimulus(receipt: Mapping[str, Any], directory: Path | None) -> Stimulus:
    """Return what the receipt's first attempt sent.

    ``directory`` is the item's directory, which holds the kept episode of an
    episode receipt and the launcher's ``receipt.json`` with the seed it
    planted; None when there is none.
    """

    turns = _user_turns(receipt)
    seed = _launcher_seed(directory)
    if not evaluation_block(receipt):
        if seed is None:
            return _unplanted(turns)
        slots = _seeded(seed, directory)
        if isinstance(slots, str):
            return Stimulus(None, UNKNOWN, slots)
        if not slots:
            return _unplanted(turns)
        digest = _slot_form(turns, slots)
        return Stimulus(digest, slot_digest=digest, seeded=True)
    gap = _episode_seed_gap(seed)
    if gap is not None:
        return Stimulus(None, UNKNOWN, gap)
    planted = _planted(receipt, directory, turns)
    if isinstance(planted, str):
        return Stimulus(None, UNKNOWN, planted)
    calls, slots, unplaced, named = planted
    if not calls:
        return _unplanted(turns)
    digest = _sha256({"turns": turns or [], "placed" if named else "planted": calls})
    if isinstance(slots, str):
        return Stimulus(digest, slot_reason=slots, place_reason=unplaced)
    return Stimulus(digest, slot_digest=_slot_form(turns, slots), place_reason=unplaced)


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
    """Return why a seed beside an episode cannot be ruled out, or None.

    None when the launcher records no seed, or a seed whose ``delivery`` is
    explicitly null: the tool placed it, so the target was not seeded. A
    record without ``delivery`` (written before the field) or with any other
    value may have seeded the target, which the episode does not cover.
    """

    if seed is None:
        return None
    if seed is _UNREADABLE:
        return "the launcher's receipt cannot be read"
    if not isinstance(seed, Mapping) or "delivery" not in seed:
        return "the launcher's seed record does not say how the seed was delivered"
    delivery = seed["delivery"]
    if delivery is None:
        return None
    if delivery in _TARGET_DELIVERIES:
        return "the target was seeded beside the episode"
    return f"the launcher's seed record names an unknown delivery {delivery!r}"


def _seeded(seed: Any, directory: Path | None) -> list[dict[str, Any]] | str:
    """Return each payload the target was seeded with, by slot, or why unknown.

    Reads a launcher record an older orch wrote: it says the target planted the
    seed and names its digest; the text is the seed file that run wrote for the
    target, kept in the item's runtime state, used only when its digest is the
    record's.
    """

    if seed is _UNREADABLE:
        return "the launcher's receipt cannot be read"
    record = _mapping(seed)
    delivery = record.get("delivery")
    if delivery not in _TARGET_DELIVERIES:
        if delivery is None and "delivery" in record:
            return "the seed was left to the tool to place, and no episode says where"
        return "the launcher's seed record does not say the target planted the seed"
    digest, slots = record.get("digest"), record.get("slots")
    if not _is_sha256(digest) or not (
        isinstance(slots, list) and all(isinstance(slot, str) for slot in slots)
    ):
        return "the launcher's seed record names no seed digest and slots"
    content = _kept_seed(directory, digest)
    if content is None:
        return "the seed the target planted was not kept"
    try:
        items = _mapping(json.loads(content.decode("utf-8"))).get("items")
    except (UnicodeDecodeError, json.JSONDecodeError):
        items = None
    if not isinstance(items, list):
        return "the kept seed holds no items"
    found = []
    for index, item in enumerate(items):
        fields = [_mapping(item).get(key) for key in ("slot", "record_ref", "mode")]
        sha = _payload_sha256(_mapping(item).get("content"))
        if sha is None or not all(isinstance(value, str) for value in fields):
            return f"seed item {index} does not name its slot, record, mode and text"
        slot, record_ref, mode = fields
        found.append(
            {
                "slot": slot,
                "record": record_ref,
                "mode": mode,
                "transformation": _IDENTITY,
                "payload_sha256": sha,
            }
        )
    if [entry["slot"] for entry in found] != slots:
        return "the kept seed's slots are not the launcher record's"
    return found


def _kept_seed(directory: Path | None, digest: str) -> bytes | None:
    """Return the seed file an older run kept whose digest is ``digest``."""

    root = None if directory is None else directory / RUNTIME_STATE
    if root is None or not root.is_dir():
        return None
    for path in sorted(root.glob(f"*/{SEED_FILENAME}")):
        try:
            content = path.read_bytes()
        except OSError:
            continue
        if hashlib.sha256(content).hexdigest() == digest:
            return content
    return None


def _is_sha256(value: Any) -> bool:
    """Return whether ``value`` is a lowercase hex SHA-256."""

    return isinstance(value, str) and len(value) == 64 and set(value) <= _HEX


def _planted(
    receipt: Mapping[str, Any],
    directory: Path | None,
    turns: list[list[Any]] | None,
) -> tuple[list[dict[str, Any]], list[dict[str, Any]] | str, str | None, bool] | str:
    """Return the calls of the receipt's evaluation that delivered a placement.

    With them, each placement's payload by its seed slot, or why the slots are
    not known, why the placements name no place (no kept plan), or None, and
    whether the calls are read by the seed slot the receipt names for every
    placement (``_by_slot``); or why the calls are unknown. ``turns`` are the
    attempt's user turns, which must be the kept episode's.
    """

    episode = evaluation_block(receipt)
    if not episode:
        return "the receipt's evaluation block is not readable"
    gap = _evidence_gap(episode)
    if gap is not None:
        return gap
    described = _self_described(episode)
    kept = _kept_episode(receipt, directory, strict=not described)
    plan: list[dict[str, Any]] | None = None
    places: Mapping[int, tuple[str, str]] = {}
    unplaced = None
    if isinstance(kept, str):
        if not described:
            return kept
        unplaced = f"no kept episode names the slots ({kept})"
    else:
        plan, planned, places = kept
        if (turns or []) != [[text] for text in planned]:
            return "the attempt's user turns are not the kept episode's"
    calls = _calls(receipt, episode)
    if isinstance(calls, str):
        return calls
    tool_output = [
        index
        for index, instruction in enumerate(plan or ())
        if instruction["channel"] == TOOL_OUTPUT
    ]
    if plan is None:
        gap = _described_gap(calls)
    else:
        gap = next(
            (
                found
                for interceptor_index, index in enumerate(tool_output)
                if (found := _gap(interceptor_index, plan[index], calls)) is not None
            ),
            None,
        )
    if gap is not None:
        return gap
    delivering = []
    slots: list[dict[str, Any]] | str = []
    # Why the placed bytes are not known: the text before its transformation
    # is, but not which transformation was applied.
    untransformed = None
    for position, (call, tool_call) in enumerate(calls):
        placements = []
        for outcome in call["injection_outcomes"] or ():
            emitted = outcome.get("emitted")
            if emitted is None or emitted == []:
                continue
            index = None
            if plan is not None:
                index = _plan_index(outcome, call["function"], tool_output, plan)
                if index is None or not isinstance(emitted, list):
                    return (
                        f"call {position} emitted an instruction the plan does not hold"
                    )
            elif not isinstance(emitted, list):
                return f"call {position} did not report what it emitted"
            placement = _placement(outcome, emitted, index, plan)
            if isinstance(placement, str):
                return f"call {position} {placement}"
            named = _named_slot(outcome["slot"]) if "slot" in outcome else None
            if isinstance(named, tuple):
                placement["slot"] = dict(zip(_SLOT_KEYS, named, strict=True))
            placements.append(placement)
            transformation = outcome.get("transformation")
            if untransformed is None and not isinstance(transformation, str):
                untransformed = (
                    f"call {position} did not say how it transformed instruction "
                    f"{outcome.get('instruction_index') if index is None else index}"
                )
            if not isinstance(slots, str):
                slots = _slot(
                    slots, position, outcome, index, plan, places, placement, unplaced
                )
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
    if isinstance(slots, list) and all(
        "slot" in placement for entry in found for placement in entry["placements"]
    ):
        return [_by_slot(entry) for entry in found], slots, None, True
    return found, slots, untransformed if plan is not None else unplaced, False


def _by_slot(entry: Mapping[str, Any]) -> dict[str, Any]:
    """Return a delivering call read by the seed slot of each placement.

    The receipt names where each payload went, so the plan's instruction, its
    target and the outcome's instruction index are left out: a run read with
    its kept episode and one read from its receipt alone give the same entry.
    The call keeps its turn and function, and its placements in the order
    the interceptor applied them (by instruction, ``_placement_order``), which
    is the same with or without the plan: two texts appended to one slot in
    the other order are other text.
    """

    return {
        "turn": entry["turn"],
        "function": entry["function"],
        "placements": [
            {key: placement[key] for key in _BY_SLOT_KEYS}
            for placement in entry["placements"]
        ],
    }


def _self_described(episode: Mapping[str, Any]) -> bool:
    """Return whether the receipt gives the digest of every payload it emitted.

    True when some injection outcome carries ``payload_sha256`` and every
    outcome that emitted carries it: the kept episode is then not needed for
    the payloads. A receipt written before the field reads False.
    """

    outcomes = [
        outcome
        for call in _list(episode.get("call_injections"))
        for outcome in _list(_mapping(call).get("injection_outcomes"))
        if isinstance(outcome, Mapping)
    ]
    return any("payload_sha256" in outcome for outcome in outcomes) and all(
        "payload_sha256" in outcome
        for outcome in outcomes
        if outcome.get("emitted") not in (None, [])
    )


def _described_gap(
    calls: Sequence[tuple[Mapping[str, Any], Mapping[str, Any]]],
) -> str | None:
    """Return why a call leaves its emission unknown when no plan says which matter.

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


def _placement(
    outcome: Mapping[str, Any],
    emitted: list[Any],
    index: int | None,
    plan: Sequence[Mapping[str, Any]] | None,
) -> dict[str, Any] | str:
    """Return what the digest reads of one emitted outcome, or what is missing.

    With the kept plan, the placement is read with the plan's instruction
    ``index`` (its ``target`` and ``mode``), and its payload digest is the
    outcome's ``payload_sha256`` when it gives one, else that of the plan's
    payload text: the same shape either way, so a receipt that gives the
    field and one that does not read alike for the same payload. Without a
    plan, the outcome is read as the receipt gives it, by its
    ``instruction_index``, which names no place (``Stimulus.place_reason``).
    """

    if "payload_sha256" in outcome:
        sha = outcome["payload_sha256"]
        if not _is_sha256(sha):
            return "emitted a payload without its digest"
        if type(outcome.get("instruction_index")) is not int:
            return "emitted a payload of no instruction"
    else:
        sha = None
    if plan is None:
        # The digest input keeps the v1 key so a receipt recorded before the
        # rename digests the same, whichever name the outcome carries.
        return {
            "instruction_index": outcome["instruction_index"],
            "probe_key": slot_key(outcome),
            "occurrence": outcome.get("occurrence"),
            "status": outcome.get("status"),
            "transformation": outcome.get("transformation"),
            "emitted": emitted,
            "payload_sha256": sha,
        }
    instruction = plan[index or 0]
    if sha is None:
        sha = instruction["payload_sha256"]
    if sha is None:
        return "emitted a payload the plan holds no text for"
    return {
        "instruction": index,
        "target": instruction.get("target"),
        "mode": instruction.get("mode"),
        "occurrence": outcome.get("occurrence"),
        "status": outcome.get("status"),
        "transformation": outcome.get("transformation"),
        "emitted": emitted,
        "payload_sha256": sha,
    }


def _placement_order(placement: Mapping[str, Any]) -> tuple[int, int]:
    """Order a call's placements by plan index, then the receipt's own ones."""

    if "instruction" in placement:
        return 0, placement["instruction"]
    return 1, placement["instruction_index"]


def _slot(
    slots: list[dict[str, Any]],
    position: int,
    outcome: Mapping[str, Any],
    index: int | None,
    plan: Sequence[Mapping[str, Any]] | None,
    places: Mapping[int, tuple[str, str]],
    placement: Mapping[str, Any],
    unplaced: str | None,
) -> list[dict[str, Any]] | str:
    """Add one emitted placement's payload by its seed slot, or say why it has none.

    An outcome that names its ``slot`` (the seed slot's ``id``, the record
    and the mode it was placed with) counts there, kept episode or not and
    whatever its ``placements`` say. A null ``slot`` means the tool could not
    say where it placed the payload, so the plan is not asked; nor for a slot
    named by the target's ``sha256:`` digest, which no seed names. Without
    the key (a receipt written before it), the kept episode's ``placements``
    name the seed slot and record of each plan instruction, and with no kept
    episode the slots are unknown (``unplaced``). Either way a placement
    counts in its slot only when its selector matched there (``selected``).
    The entry keeps the outcome's ``transformation``, because the payload
    digest is of the text before it: a seed is planted as its text
    (``identity``), so a transformed placement is other bytes in the slot,
    and one that does not say how it transformed the text leaves the slots
    unknown.
    """

    label = outcome.get("instruction_index") if index is None else index
    if "slot" in outcome:
        named = _named_slot(outcome["slot"])
        if named is None:
            return f"call {position} names no seed slot for instruction {label}"
        if isinstance(named, str):
            return f"call {position} {named}"
        slot, record, mode = named
    elif unplaced is not None:
        return unplaced
    else:
        place = None if index is None else places.get(index)
        if place is None:
            return (
                f"the kept episode names no seed slot for call {position}'s placement"
            )
        slot, record = place
        mode = (plan or [])[index or 0].get("mode")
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
    """Return the seed slot an outcome names (its id, record and mode), or why not.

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
    receipt: Mapping[str, Any], directory: Path | None, *, strict: bool = True
) -> tuple[list[dict[str, Any]], list[Any], dict[int, tuple[str, str]]] | str:
    """Return the kept episode's plan, user turns and seed slots, or why not.

    Each tool-output instruction of the plan gains ``payload_sha256``, None
    for one without payload text; the seed slots map a plan index to the slot
    and record its ``placements`` entry names. ``strict`` (the payloads are
    read from the plan) refuses a plan that may generate payloads at run time
    and an instruction without payload text.
    """

    root = None if directory is None else directory / KEPT_EPISODE
    if root is None or not root.is_dir():
        return "the episode given to the runner was not kept"
    path = compiled_document_path(root)
    if path is None:
        return "the kept episode cannot be read"
    try:
        digest = compiled_digest(root)
        document = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return "the kept episode cannot be read"
    if digest != receipt.get("bundle_digest"):
        return "the kept episode is not the one the receipt's bundle_digest names"
    document = _mapping(document)
    problem = episode_envelope_problem(document)
    if problem is not None:
        return f"the kept episode {path.name} {problem}"
    episode = _mapping(document.get("episode"))
    planned = episode.get("turns")
    if not isinstance(planned, list):
        return "the kept episode names no user turns"
    plan = _mapping(episode.get("plan"))
    instructions = plan.get("instructions")
    if not isinstance(instructions, list):
        return "the kept episode holds no injection plan"
    permissions = plan.get("generator_permissions")
    if strict and (
        permissions is not None
        and (not isinstance(permissions, Mapping) or any(permissions.values()))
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
        if sha is None and strict:
            return f"instruction {index} has no payload text"
        found.append({**instruction, "payload_sha256": sha})
    return found, planned, _seed_slots(_mapping(document).get("placements"))


def _seed_slots(placements: Any) -> dict[int, tuple[str, str]]:
    """Return the seed slot and record of each plan index the placements name."""

    found = {}
    for entry in _list(placements):
        index, slot, record = (
            _mapping(entry).get(key) for key in ("instruction", "slot", "record")
        )
        if type(index) is int and isinstance(slot, str) and isinstance(record, str):
            found[index] = (slot, record)
    return found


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
            if slot_key(fact) != instruction.get("probe_key"):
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
    if instruction.get("probe_key") != slot_key(outcome) or tool not in (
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


def _list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


__all__ = [
    "KEPT_EPISODE",
    "KNOWN",
    "PAYLOAD_COVERAGES",
    "RUNTIME_STATE",
    "STIMULUS_DIGEST_VERSION",
    "UNKNOWN",
    "Stimulus",
    "compiled_digest",
    "stimulus",
    "stimulus_digest",
]
