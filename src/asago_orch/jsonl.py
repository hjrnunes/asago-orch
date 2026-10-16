"""Split JSONL text into its records."""

from __future__ import annotations


def jsonl_lines(text: str) -> list[str]:
    """Return the non-blank record lines of JSONL ``text``, split on ``"\\n"`` only.

    ``json.dumps(..., ensure_ascii=False)`` leaves U+0085, U+2028 and U+2029
    raw inside a string, and ``str.splitlines`` splits a record at each of
    them. Text-mode reads already turn ``"\\r\\n"`` and ``"\\r"`` into ``"\\n"``.
    """

    return [line for line in text.split("\n") if line.strip()]
