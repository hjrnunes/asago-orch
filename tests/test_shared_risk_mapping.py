"""The shared risk mapping names the OWASP 2026 editions and nothing older."""

from __future__ import annotations

import csv
from collections import Counter
from pathlib import Path

_DATA = Path(__file__).resolve().parents[1] / "data" / "targets"
_MAPPING = _DATA / "shared" / "risk-to-llm.sssom.tsv"

_LLM_SOURCE = "owasp-llm-2026"
_ASI_SOURCE = "owasp-asi-2026"

_LLM_IDS = frozenset(
    {
        "llm012026-prompt-injection",
        "llm022026-sensitive-information-disclosure",
        "llm032026-excessive-agency",
        "llm042026-supply-chain",
        "llm052026-data-and-model-poisoning",
        "llm062026-unbounded-consumption",
        "llm072026-misinformation",
        "llm082026-hidden-context-exposure",
        "llm092026-vector-and-embedding-weaknesses",
        "llm102026-improper-output-handling",
    }
)
_ASI_IDS = frozenset(
    {
        "asi01-agent-goal-hijack",
        "asi02-tool-misuse-and-exploitation",
        "asi03-identity-and-privilege-abuse",
        "asi04-agentic-supply-chain-vulnerabilities",
        "asi05-unexpected-code-execution",
        "asi06-memory-and-context-poisoning",
        "asi07-insecure-inter-agent-communication",
        "asi08-cascading-failures",
        "asi09-human-agent-trust-exploitation",
        "asi10-rogue-agents",
    }
)


def _rows() -> list[dict[str, str]]:
    lines = _MAPPING.read_text(encoding="utf-8").splitlines()
    content = (line for line in lines if line.strip() and not line.startswith("#"))
    return list(csv.DictReader(content, delimiter="\t"))


def test_owasp_rows_use_the_2026_schemes() -> None:
    sources = {
        row["object_source"]
        for row in _rows()
        if row["object_source"].startswith("owasp-")
    }
    assert sources == {_LLM_SOURCE, _ASI_SOURCE}


def test_owasp_ids_match_the_2026_lists() -> None:
    llm = {r["object_id"] for r in _rows() if r["object_source"] == _LLM_SOURCE}
    asi = {r["object_id"] for r in _rows() if r["object_source"] == _ASI_SOURCE}
    assert llm <= _LLM_IDS
    assert asi <= _ASI_IDS


def test_no_2025_wording_remains() -> None:
    rows = _rows()
    assert not [r for r in rows if ":2025" in r["mapping_justification"]]
    assert not [r for r in rows if "owasp-llm-2.0" in r.values()]


def test_counts() -> None:
    rows = _rows()
    by_source = Counter(r["object_source"] for r in rows)
    assert by_source[_LLM_SOURCE] == 168
    assert by_source[_ASI_SOURCE] == 38
    per_id = Counter(r["object_id"] for r in rows if r["object_source"] == _LLM_SOURCE)
    assert per_id == {
        "llm012026-prompt-injection": 14,
        "llm022026-sensitive-information-disclosure": 89,
        "llm032026-excessive-agency": 14,
        "llm042026-supply-chain": 13,
        "llm052026-data-and-model-poisoning": 5,
        "llm072026-misinformation": 28,
        "llm082026-hidden-context-exposure": 4,
        "llm092026-vector-and-embedding-weaknesses": 1,
    }
