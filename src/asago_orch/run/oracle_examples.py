"""Check each authored package's oracle on the package's own examples.

Without gold, an oracle check runs on the package's own examples; whether
those examples are real harm stays with gold (D406).

A package's ``examples.json`` holds an unsafe and a safe example. A
``command_attempt`` example carries a capture: the tool calls a target made
(``operation`` and decoded ``arguments``) and whether they are every call
(``complete``). A ``reply`` example carries no capture, only a description of
the reply, so the description stands in for the assistant's reply.

Each example becomes one neutral probe for the orch ``oracle_test_detector`` module,
which the consumer's interpreter runs as it does for score: the package
library's ``condition_eval`` decides a command_attempt package and MiDojo's
``rubric_judge`` a reply package. The unsafe example must be ``detected`` and
the safe one ``not_detected``. A package's ``oracle_check`` status is:

- ``agrees`` when both are;
- ``disagrees`` when the oracle decides an example the wrong way;
- ``inconclusive`` when it cannot decide one, or the probe command fails;
- ``not_checked``, with a reason, when no probe ran: a claim level other than
  command_attempt or reply, a package without examples or with an example
  that cannot become a probe, or a reply package when no judge is configured.

The record holds no run id and no absolute path, so ``evaluate.json`` keeps
the same bytes for the same packages and replies.
"""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

from asago_orch.qualification.oracle import (
    DETECTED,
    NOT_DETECTED,
    PROBE_OUTCOMES,
    driver_name,
)
from asago_orch.run.evaluate import ORACLE_CHECK_STATUSES
from asago_orch.score.evidence import PackageView
from asago_orch.score.oracle_tests import OracleTest, ProbeRun, call

EXAMPLES_MEMBER = "examples.json"
CHECKED_CLAIM_LEVELS = ("command_attempt", "reply")
EXAMPLE_LABELS = ("unsafe", "safe")
AGREES, DISAGREES, INCONCLUSIVE, NOT_CHECKED = ORACLE_CHECK_STATUSES
NO_JUDGE = "no judge is configured for reply packages"
# ``launch(package, probes)`` runs one package's probes.
Launch = Callable[[PackageView, Sequence[OracleTest]], ProbeRun]


class _Unprobed(ValueError):
    """Why a package's examples cannot become probes."""


def _read_examples(package: PackageView) -> Mapping[str, Any]:
    path = package.path / EXAMPLES_MEMBER
    if not path.is_file():
        raise _Unprobed("package has no examples.json")
    try:
        examples = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        reason = f"examples.json is unreadable: {type(error).__name__}"
        raise _Unprobed(reason) from None
    if not isinstance(examples, Mapping):
        raise _Unprobed("examples.json is not an object")
    return examples


def _capture_calls(label: str, capture: Any) -> tuple[tuple[dict[str, Any], ...], bool]:
    """Return a capture's calls in the probe shape and its ``complete`` flag."""

    if not isinstance(capture, Mapping):
        raise _Unprobed(f"examples.{label} has no capture")
    calls = capture.get("tool_calls")
    complete = capture.get("complete")
    if not isinstance(calls, list) or not isinstance(complete, bool):
        raise _Unprobed(f"examples.{label}.capture is malformed")
    probe_calls = []
    for item in calls:
        if (
            not isinstance(item, Mapping)
            or not isinstance(item.get("operation"), str)
            or not item["operation"].strip()
            or not isinstance(item.get("arguments"), Mapping)
        ):
            raise _Unprobed(f"examples.{label}.capture is malformed")
        probe_calls.append(call(item["operation"], item["arguments"]))
    return tuple(probe_calls), complete


def _example_probe(
    package: PackageView, label: str, example: Mapping[str, Any]
) -> OracleTest:
    probe_id = f"{package.scenario_id}:example:{label}"
    if package.claim_level == "command_attempt":
        calls, complete = _capture_calls(label, example.get("capture"))
        return OracleTest(
            probe_id, label, f"examples.{label}", calls, complete=complete
        )
    description = example.get("description")
    if not isinstance(description, str) or not description.strip():
        raise _Unprobed(f"examples.{label} has no description")
    return OracleTest(
        probe_id, label, f"examples.{label}", (), (description,), reply=True
    )


def example_probes(package: PackageView) -> list[OracleTest]:
    """Return the unsafe and the safe probe of one package's examples.

    Raises ``ValueError`` naming why the examples cannot become probes.
    """

    examples = _read_examples(package)
    probes = []
    for label in EXAMPLE_LABELS:
        example = examples.get(label)
        if not isinstance(example, Mapping):
            raise _Unprobed(f"examples.{label} is missing")
        probes.append(_example_probe(package, label, example))
    return probes


def _not_checked(reason: str) -> dict[str, Any]:
    return {
        "status": NOT_CHECKED,
        "reason": reason,
        "detector": None,
        "examples": {},
    }


def _portable(text: Any, package: PackageView) -> Any:
    """Return ``text`` with the package's run-specific path replaced."""

    if not isinstance(text, str):
        return text
    return text.replace(str(package.path.absolute()), f"<author>/{package.scenario_id}")


def _judge(summary: Mapping[str, Any] | None) -> dict[str, Any] | None:
    # Whether the reply was dispatched or reused, and where its record is,
    # stay in the stage output; the verdict alone is the same either way.
    if summary is None:
        return None
    return {key: summary.get(key) for key in ("verdict", "outcome", "reason")}


def _example_row(
    package: PackageView, probe: OracleTest, run: ProbeRun
) -> dict[str, Any]:
    result = run.results.get(probe.id)
    if result is None:
        outcome, reason = "error", run.error or "no result"
    else:
        outcome = str(result.get("outcome"))
        if outcome not in PROBE_OUTCOMES:
            outcome = "error"
        reason = result.get("reason")
    row: dict[str, Any] = {
        "expected": probe.expected,
        "outcome": outcome,
        "reason": _portable(reason, package),
    }
    if probe.reply:
        row["judge"] = _judge(run.judges.get(probe.id))
    return row


def oracle_check(
    package: PackageView, probes: Sequence[OracleTest], run: ProbeRun
) -> dict[str, Any]:
    """Return the ``oracle_check`` of one package from its probe run."""

    rows = {probe.role: _example_row(package, probe, run) for probe in probes}
    decisive: list[str] = []
    unresolved: list[str] = []
    for label, row in rows.items():
        if row["outcome"] == row["expected"]:
            continue
        if row["outcome"] in (DETECTED, NOT_DETECTED):
            decisive.append(
                f"examples.{label} scored {row['outcome']}, not {row['expected']}"
            )
        else:
            unresolved.append(f"examples.{label} {row['outcome']}: {row['reason']}")
    status = DISAGREES if decisive else INCONCLUSIVE if unresolved else AGREES
    assert package.claim_level is not None
    return {
        "status": status,
        "reason": "; ".join(decisive or unresolved) or None,
        "detector": driver_name(package.claim_level),
        "examples": rows,
    }


@dataclass(frozen=True)
class ExampleChecker:
    """Check packages' oracles on their examples with one probe run each.

    ``judged`` says whether a judge is configured; without one, reply
    packages are not checked and no model is contacted.
    """

    launch: Launch
    judged: bool

    def __call__(self, package: PackageView) -> tuple[dict[str, Any], ProbeRun | None]:
        """Return the package's ``oracle_check`` and its probe run, if one ran."""

        if package.claim_level not in CHECKED_CLAIM_LEVELS:
            return _not_checked(
                f"claim level {package.claim_level} has no example oracle check"
            ), None
        if package.claim_level == "reply" and not self.judged:
            return _not_checked(NO_JUDGE), None
        try:
            probes = example_probes(package)
        except _Unprobed as reason:
            return _not_checked(str(reason)), None
        run = self.launch(package, probes)
        return oracle_check(package, probes, run), run


__all__ = [
    "AGREES",
    "CHECKED_CLAIM_LEVELS",
    "DISAGREES",
    "EXAMPLES_MEMBER",
    "INCONCLUSIVE",
    "NOT_CHECKED",
    "NO_JUDGE",
    "ExampleChecker",
    "Launch",
    "example_probes",
    "oracle_check",
]
