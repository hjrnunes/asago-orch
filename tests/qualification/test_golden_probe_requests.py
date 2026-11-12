"""Helpers for the oracle probe tests: probe items and a scripted probe run.

``_probe`` builds a probe request item and ``_run`` runs probes over a package
with ``oracle_test_detector.run_probes``, scripting the judge's replies and
capturing each attempt's conversation and output.
``test_probe_sequential`` imports both. The probes run the consumer's
preparation and condition evaluator, and MiDojo's rubric judge, which orch's
own environment installs as midojo-spec.
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from asago_orch.qualification import judge_transport, oracle_check, oracle_test_detector
from asago_orch.qualification.probe_judge import SavedJudges

pytestmark = pytest.mark.usefixtures("consumer_packages")
VERDICTS = ["supported", "contradicted"]


def _probe(probe_id: str, *, calls: list[dict[str, Any]], message: str) -> dict:
    return {
        "id": probe_id,
        "tool_calls": calls,
        "assistant_messages": [message],
        "user_text": None,
    }


def _run(
    monkeypatch: pytest.MonkeyPatch, package: Path, probes: list[dict[str, Any]]
) -> dict[str, Any]:
    requests: list[list[dict[str, Any]]] = []

    def post(base_url: str, api_key: str, body: dict, *, timeout: float) -> bytes:
        requests.append(body["messages"])
        verdict = VERDICTS[min(len(requests), len(VERDICTS)) - 1]
        reply = {"verdict": verdict, "evidence_refs": ["messages[0].content"]}
        content = json.dumps(reply)
        return json.dumps({"choices": [{"message": {"content": content}}]}).encode()

    monkeypatch.setattr(judge_transport, "post_chat_raw", post)
    seen: list[dict[str, Any]] = []

    def detect(detection, turns, output, saved):
        seen.append({"turns": turns, "output": output})
        return oracle_check.detect(detection, turns, output, saved)

    code, document = oracle_test_detector.run_probes(
        package,
        {"schema": "detector-probe-request-v1", "probes": probes},
        detect=detect,
        judges=oracle_test_detector.ProbeJudges(
            model="judge-model", saved=SavedJudges()
        ),
    )
    assert code == 0
    assert [item["outcome"] for item in document["results"]] != ["error"] * len(probes)
    return {
        "attempts": seen,
        "judge_requests": requests,
        "outcomes": [item["outcome"] for item in document["results"]],
    }
