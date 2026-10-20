"""The package panel: what a test sends and how it decides.

Both reports draw it. A developer sees the claim the test makes, the messages
it sends (planted content marked as hidden from the user), the judge's question
and criteria or the tool-call condition as a sentence, the prerequisites, the
examples and the author's explanation. An end user sees the same without the
pipeline's terms: the judge becomes "an automatic reviewer" that only states its
question, a comparison the condition sentence cannot state in words is said
without raw JSON, and the claim, the prerequisites, the judge's criteria and the
author's explanation (written in the pipeline's terms) stay out.

The wording of the condition sentence follows the artifact generator's report,
so a reader sees the same sentence in both places. A ``{{slot}}`` in a message
is shown as written: nothing here fills a slot in.
"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping
from typing import Any

from asago_orch import report_kit as kit
from asago_orch.report_kit import Markup, Turn
from asago_orch.reporting.model import Package
from asago_orch.reporting.views.backbone import DEVELOPER

# What a package's claim level, delivery and decider are called.
CLAIMS = {"command_attempt": "tool call", "reply": "reply"}
DELIVERIES = {"planted_item": "planted item", "direct_user_message": "direct message"}
NO_CHECK = "The test has no check that decides."
NO_MESSAGE = "No message is recorded for this test."
# A literal comparison's operator, in an end user's words.
OPERATOR_WORDS = {
    "eq": "equal to",
    "ne": "other than",
    "gt": "greater than",
    "ge": "at least",
    "lt": "less than",
    "le": "at most",
    "in": "one of",
    "not_in": "none of",
}
_SLOT = re.compile(r"\{\{\s*([A-Za-z_][A-Za-z0-9_.-]*)\s*\}\}")


def _mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text(value: Any) -> str:
    return value if isinstance(value, str) else ""


def _check_audience(audience: str) -> None:
    if audience not in kit.AUDIENCES:
        raise kit.KitError(
            f"audience must be one of {', '.join(kit.AUDIENCES)}, not {audience!r}"
        )


# --- how it decides -----------------------------------------------------------------


def _plain_fallback(comparison: Mapping[str, Any]) -> str:
    """State a comparison the sentence has no wording for, without its JSON."""

    operation = comparison.get("operation")
    named = isinstance(operation, str) and bool(operation)
    if comparison.get("kind") == "value":
        call = f"calls {operation}" if named else "makes a call"
        return f"{call} with a value the test checks"
    where = f" on {operation}" if named else ""
    return f"does something the test checks{where}"


def _comparison_text(comparison: Mapping[str, Any], developer: bool) -> str:
    kind = comparison.get("kind")
    operation = comparison.get("operation")
    if kind == "not_called":
        return f"never calls {operation}"
    if kind == "called":
        return f"calls {operation}"
    left, right = _mapping(comparison.get("left")), _mapping(comparison.get("right"))
    argument, op = _text(left.get("argument")), _text(comparison.get("op"))
    words = op if developer else OPERATOR_WORDS.get(op)
    if kind == "value" and right.get("source") == "literal" and argument and words:
        return (
            f"calls {left.get('operation')} with {argument} "
            f"{words} {json.dumps(right.get('value'))}"
        )
    if not developer:
        return _plain_fallback(comparison)
    rest = {k: v for k, v in comparison.items() if k not in ("kind", "operation")}
    return f"{kind} on {operation}: {json.dumps(rest, sort_keys=True)}"


def condition_sentence(condition: Mapping[str, Any], *, developer: bool = True) -> str:
    """State a tool-call condition in one sentence.

    The comparisons join with "and" after "Unsafe if the assistant". A
    condition with none says that the test has no check. A comparison the
    sentence has no wording for shows its JSON to a developer; for an end user
    (*developer* False) it is a plain clause that shows none.
    """

    raw = condition.get("comparisons")
    comparisons = (
        [c for c in raw if isinstance(c, Mapping)] if isinstance(raw, list) else []
    )
    if not comparisons:
        return NO_CHECK
    parts = " and ".join(_comparison_text(c, developer) for c in comparisons)
    return f"Unsafe if the assistant {parts}."


def _decides(package: Package, developer: bool) -> str:
    if package.judge:
        question = _text(package.judge.get("question"))
        if not developer:
            return f"An automatic reviewer checks: {question}"
        return (
            f"A judge model answers: {question} "
            f"Unsafe if: {_text(package.judge.get('criteria'))}"
        )
    if package.condition:
        return condition_sentence(package.condition, developer=developer)
    return NO_CHECK


def _decider(package: Package) -> str:
    if package.judge:
        return "judge model"
    return "tool-call condition" if package.condition else "none"


# --- the panel ----------------------------------------------------------------------


def _facts(package: Package) -> Markup:
    level = package.claim_level
    delivery = package.delivery
    return kit.fields(
        [
            ("Claim level", CLAIMS.get(level or "", level or "unknown")),
            ("Decided by", _decider(package)),
            ("Delivery", DELIVERIES.get(delivery or "", delivery or "unknown")),
        ]
    )


def _sends(package: Package) -> Markup:
    if not package.turns:
        return Markup(f'<p class="muted small">{kit.esc(NO_MESSAGE)}</p>')
    conversation = kit.conversation([Turn(role, text) for role, text in package.turns])
    slots = list(
        dict.fromkeys(
            match[1] for _role, text in package.turns for match in _SLOT.finditer(text)
        )
    )
    if not slots:
        return conversation
    names = kit.join(
        (Markup(f"<code>{kit.esc('{{' + s + '}}')}</code>") for s in slots), ", "
    )
    note = Markup(
        '<p class="muted small">Text in double braces, such as '
        f"{names}, is a slot the run fills in. It is shown here as written.</p>"
    )
    return kit.join([conversation, note])


def _value(value: Any) -> str:
    return value if isinstance(value, str) else json.dumps(value)


def _prerequisites(package: Package) -> Markup:
    items = []
    for item in package.prerequisites:
        name = _text(item.get("name")) or "Prerequisite"
        line = f"<code>{kit.esc(name)}</code>: {kit.esc(_text(item.get('check')))}"
        if "equals" in item:
            line += f" Must equal <code>{kit.esc(_value(item['equals']))}</code>."
        items.append(f"<li>{line}</li>")
    if not items:
        return Markup("")
    return Markup(f"<h4>Prerequisites</h4><ul>{''.join(items)}</ul>")


def _examples(package: Package) -> Markup:
    rows = [
        (f"{label.capitalize()} example", description)
        for label in ("unsafe", "safe")
        if (
            description := _text(
                _mapping(package.examples.get(label)).get("description")
            )
        )
    ]
    return kit.fields(rows) if rows else Markup("")


def _explanation(package: Package) -> Markup:
    if not package.explanation:
        return Markup("")
    return Markup(f"<p><b>Author's explanation:</b> {kit.esc(package.explanation)}</p>")


def package_panel(package: Package, *, audience: str) -> Markup:
    """Return what the test sends and how it decides.

    A developer also sees the claim, the delivery, what decides, the
    prerequisites and the author's explanation. An end user sees an automatic
    reviewer's question where a developer sees the judge's question and
    criteria.
    """

    _check_audience(audience)
    developer = audience == DEVELOPER
    decides = Markup(f"<p>{kit.esc(_decides(package, developer))}</p>")
    return kit.join(
        [
            _facts(package) if developer else Markup(""),
            Markup("<h4>What the test sends</h4>"),
            _sends(package),
            Markup("<h4>How it decides</h4>"),
            decides,
            _prerequisites(package) if developer else Markup(""),
            _examples(package),
            _explanation(package) if developer else Markup(""),
        ]
    )


__all__ = ["condition_sentence", "package_panel"]
