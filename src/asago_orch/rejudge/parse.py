"""Parse a saved judge reply the way the route that made it parsed it.

Both routes read one markdown code fence before ``json.loads``: Garak's
rubric judge (``garak/detectors/rubric_judge.py``) and MiDojo's
(``midojo_spec.rubric_judge.judge_output``), through the spec's own
``strip_code_fence``. A reply that is not one fenced block is parsed as it
stands, and a fence the reader does not read (prose around it, an unclosed
one, two of them) stays a parse failure.
"""

from __future__ import annotations

import json
from typing import Any

from midojo_spec.rubric_judge import assess_response, strip_code_fence

from asago_orch.rejudge.shape import UNRESOLVED

JUDGE_PARSE_FAILED = "judge_parse_failed"
# The reasons that state the reply is not a valid judge response.
INVALID_RESPONSE_REASONS = frozenset(
    {"judge_parse_failed", "judge_response_invalid", "judge_evidence_invalid"}
)


def is_fenced(content: str) -> bool:
    """Return whether the reply is one fenced code block."""

    return strip_code_fence(content) != content


def invalid_response(reason: str | None) -> bool:
    """Return whether a judge reason says the reply was not a valid response."""

    return reason in INVALID_RESPONSE_REASONS


def parse_verdict(tool: str, reply: str, evidence: dict[str, Any]) -> tuple[str, str]:
    """Return the reply's verdict and reason, parsed and assessed as ``tool`` did.

    Both routes read one fence before ``json.loads``, so a fenced reply
    parses on either one; the ``tool`` name stays in the signature because a
    row's route is part of its identity.
    """

    if tool not in ("garak", "midojo"):
        raise ValueError(f"unknown judge route: {tool}")
    text = strip_code_fence(reply)
    try:
        parsed = json.loads(text)
    except json.JSONDecodeError:
        return UNRESOLVED, JUDGE_PARSE_FAILED
    verdict, _refs, reason = assess_response(parsed, evidence)
    return verdict, reason
