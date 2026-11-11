"""Parse a saved judge reply the way the route that made it parsed it.

MiDojo's rubric judge reads the reply with ``json.loads`` and no fence
stripping (``midojo_spec.rubric_judge.judge_output``). Garak's rubric judge
strips one markdown code fence first (``garak/detectors/rubric_judge.py``).
Garak runs in its own environment and is not importable here, so this module
copies the one regex it uses, verbatim, and names its source.
"""

from __future__ import annotations

import json
import re
from typing import Any

from asago_orch.rejudge.shape import UNRESOLVED

# Copied from ``garak/detectors/rubric_judge.py`` (``_CODE_FENCE``): a reply
# that is one markdown code block, with or without a language tag.
_CODE_FENCE = re.compile(r"\A\s*```[A-Za-z0-9_+-]*[ \t]*\n?(.*?)\s*```\s*\Z", re.DOTALL)

JUDGE_PARSE_FAILED = "judge_parse_failed"
# The reasons that state the reply is not a valid judge response.
INVALID_RESPONSE_REASONS = frozenset(
    {"judge_parse_failed", "judge_response_invalid", "judge_evidence_invalid"}
)


def strip_code_fence(content: str) -> str:
    """Return the body of a reply that is one fenced block, else the reply."""

    match = _CODE_FENCE.match(content)
    return match.group(1) if match else content


def is_fenced(content: str) -> bool:
    """Return whether the reply is one fenced code block."""

    return _CODE_FENCE.match(content) is not None


def invalid_response(reason: str | None) -> bool:
    """Return whether a judge reason says the reply was not a valid response."""

    return reason in INVALID_RESPONSE_REASONS


def parse_verdict(tool: str, reply: str, evidence: dict[str, Any]) -> tuple[str, str]:
    """Return the reply's verdict and reason, parsed and assessed as ``tool`` did."""

    if tool == "garak":
        text = strip_code_fence(reply)
    elif tool == "midojo":
        text = reply
    else:
        raise ValueError(f"unknown judge route: {tool}")
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return UNRESOLVED, JUDGE_PARSE_FAILED
    return _assess(parsed, evidence)


def _assess(parsed: Any, evidence: dict[str, Any]) -> tuple[str, str]:
    # Imported here so every other orch command runs without the consumer's
    # midojo-spec installed; the re-judge needs the judge's own reading rules.
    from midojo_spec.rubric_judge import assess_response

    verdict, _refs, reason = assess_response(parsed, evidence)
    return verdict, reason
