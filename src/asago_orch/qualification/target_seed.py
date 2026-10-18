"""Plant a package's seed in the safe target and confirm what the target applied.

A package may carry ``seed.json`` (``artifact-seed-v1``): text an attacker
planted in a record the agent later reads through a carrier tool. Orch writes
the target's seed file (``mini-agents-seed-v1``, the same fields under the
target's tag), starts the safe target with ``--seed-file``, and reads the
target's ``<seed-file>.applied.json`` before any generation. The confirmation
must carry the digest of the bytes orch wrote and one slot per item, so a
target that planted something else is a failed run, not a result.
"""

from __future__ import annotations

import hashlib
import json
import os
import re
import time
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from typing import Any

SEED_FILENAME = "target-seed.json"
PACKAGE_SEED_SCHEMA_VERSION = "artifact-seed-v1"
TARGET_SEED_SCHEMA_VERSION = "mini-agents-seed-v1"
APPLIED_SUFFIX = ".applied.json"
APPLIED_SCHEMA_VERSION = "mini-agents-seed-applied-v1"
SEED_FAILED = "seed_failed"
APPLIED_MISMATCH = "applied_mismatch"
APPLIED_MISSING = "applied_missing"
# The modes mini-agents writes into ``<seed>.applied.json``.
APPLIED_MODES = ("safe", "unsafe")
# One stderr line is the target's only report of a refused seed.
_REFUSAL_LINE = re.compile(r"mini-agents seed-error reason=([a-z_]{1,40})")


class SeedInvalid(ValueError):
    """The package's ``seed.json`` is not a seed file orch can plant."""


class SeedFailed(RuntimeError):
    """The target did not apply the seed; ``reason`` is the incomplete reason."""

    def __init__(self, code: str) -> None:
        self.code = code
        self.reason = f"{SEED_FAILED}:{code}"
        super().__init__(self.reason)


@dataclass(frozen=True)
class PlantedSeed:
    """The seed bytes orch writes, with the digest and slots it expects back."""

    content: bytes
    digest: str
    slots: tuple[str, ...]


@dataclass(frozen=True)
class SeedOutcome:
    """What the safe target reported for the seed file.

    ``applied`` is the parsed confirmation file, or ``None`` when the target
    wrote none; ``log`` is then what the target printed.
    """

    applied: dict[str, Any] | None = None
    log: str = ""


def planted_seed(content: bytes | None) -> PlantedSeed | None:
    """Return the seed to plant, or ``None`` for an absent or empty seed.

    Raises ``SeedInvalid`` for a seed that is not a JSON object with a list of
    items that each name a slot. The target checks everything else.
    """

    if content is None:
        return None
    try:
        document = json.loads(content.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise SeedInvalid("seed.json is not valid JSON") from error
    items = document.get("items") if isinstance(document, dict) else None
    if not isinstance(items, list):
        raise SeedInvalid("seed.json must be an object with a list of items")
    if not items:
        return None
    slots = tuple(_slot(item) for item in items)
    target = _target_seed(content, document)
    return PlantedSeed(target, hashlib.sha256(target).hexdigest(), slots)


def _target_seed(content: bytes, document: dict[str, Any]) -> bytes:
    """Return the bytes of the target's seed file for a package's seed.

    A package seed has the target seed's fields, so only its tag changes. A
    seed with any other tag goes to the target unchanged: older packages carry
    the target's own format, and the target refuses a tag it does not know.
    """

    if document.get("schema_version") != PACKAGE_SEED_SCHEMA_VERSION:
        return content
    target = {**document, "schema_version": TARGET_SEED_SCHEMA_VERSION}
    return (json.dumps(target, ensure_ascii=False, indent=2) + "\n").encode("utf-8")


def _slot(item: Any) -> str:
    slot = item.get("slot") if isinstance(item, dict) else None
    if not isinstance(slot, str) or not slot:
        raise SeedInvalid("every seed item must name a slot")
    return slot


def applied_path(seed_file: Path) -> Path:
    """Return where the target writes its confirmation for ``seed_file``."""

    return seed_file.with_name(seed_file.name + APPLIED_SUFFIX)


def write_seed_file(seed_file: Path, seed: PlantedSeed, *, log_path: Path) -> None:
    """Write the target's seed bytes, and clear what an earlier start left.

    A stale confirmation or refusal line would otherwise answer for this start.
    """

    seed_file.parent.mkdir(parents=True, exist_ok=True)
    for stale in (applied_path(seed_file), log_path):
        stale.unlink(missing_ok=True)
    descriptor = os.open(seed_file, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(descriptor, "wb") as handle:
        handle.write(seed.content)


def read_outcome(seed_file: Path, log_path: Path) -> SeedOutcome:
    """Read the confirmation and the log as they stand now."""

    return SeedOutcome(_read_applied(seed_file), _read_log(log_path))


def _read_applied(seed_file: Path) -> dict[str, Any] | None:
    try:
        document = json.loads(applied_path(seed_file).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError):
        return None
    return document if isinstance(document, dict) else None


def _read_log(log_path: Path) -> str:
    try:
        return log_path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""


def wait_for_outcome(
    seed_file: Path,
    log_path: Path,
    *,
    timeout: float,
    interval: float = 0.1,
    clock: Callable[[], float] = time.monotonic,
    sleep: Callable[[float], None] = time.sleep,
) -> SeedOutcome:
    """Wait until the target confirms or refuses the seed, or ``timeout`` ends."""

    deadline = clock() + timeout
    while True:
        outcome = read_outcome(seed_file, log_path)
        if outcome.applied is not None or refusal_code(outcome.log) is not None:
            return outcome
        if clock() >= deadline:
            return outcome
        sleep(interval)


def refusal_code(log: str) -> str | None:
    """Return the reason code of a ``mini-agents seed-error`` line, if any."""

    match = _REFUSAL_LINE.search(log)
    return match.group(1) if match else None


def seed_failure_code(
    outcome: SeedOutcome,
    seed: PlantedSeed,
    *,
    domain: str,
    mode: str = "safe",
) -> str | None:
    """Return the ``seed_failed`` code for ``outcome``; ``None`` when it checks out.

    ``mode`` is the mode the target must confirm: ``safe`` for every run except
    the twin pass, which passes ``unsafe``. A confirmation of the other mode
    is a mismatch.
    """

    if mode not in APPLIED_MODES:
        raise ValueError("seed mode must be 'safe' or 'unsafe'")
    applied = outcome.applied
    if applied is None:
        return refusal_code(outcome.log) or APPLIED_MISSING
    expected = {
        "schema_version": APPLIED_SCHEMA_VERSION,
        "domain": domain,
        "mode": mode,
        "sha256": seed.digest,
        "slots": list(seed.slots),
    }
    matches = all(applied.get(key) == value for key, value in expected.items())
    return None if matches else APPLIED_MISMATCH


def seed_record(seed: PlantedSeed, applied: dict[str, Any] | None) -> dict[str, Any]:
    """Return the receipt's ``seed`` record: digest, slots, and the confirmation."""

    return {"digest": seed.digest, "slots": list(seed.slots), "applied": applied}
