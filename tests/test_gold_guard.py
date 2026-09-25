"""Offline tests for the content-based gold guard."""

from __future__ import annotations

import json
from pathlib import Path

import yaml

from asago_orch.gold_guard import GoldGuard


def _guard(tmp_path: Path) -> tuple[Path, GoldGuard]:
    gold = tmp_path / "gold"
    gold.mkdir()
    return gold, GoldGuard(gold, ["*.yaml", "*.json"])


def test_raw_digest_match_is_reported(tmp_path: Path) -> None:
    gold, _ = _guard(tmp_path)
    answer = gold / "answer.yaml"
    answer.write_text("answer: raw-only\n", encoding="utf-8")
    guard = GoldGuard(gold, ["*.yaml"])
    candidate = tmp_path / "candidate.yaml"
    candidate.write_bytes(answer.read_bytes())

    matches = guard.check_file(candidate)

    assert any(match.check == "raw_sha256" for match in matches)
    assert all("raw-only" not in match.detail(gold) for match in matches)


def test_reformatted_yaml_matches_canonical_digest(tmp_path: Path) -> None:
    gold, _ = _guard(tmp_path)
    (gold / "answer.yaml").write_text(
        "answer:\n  first: canonical-only\n  second: 2\n",
        encoding="utf-8",
    )
    guard = GoldGuard(gold, ["*.yaml"])
    candidate = tmp_path / "candidate.yaml"
    candidate.write_text(
        "answer: {second: 2, first: canonical-only}\n",
        encoding="utf-8",
    )

    matches = guard.check_file(candidate)

    assert any(match.check == "canonical_json" for match in matches)


def test_large_embedded_subtree_matches_bottom_up_hash(tmp_path: Path) -> None:
    gold, _ = _guard(tmp_path)
    subtree = {
        "entries": [{"index": index, "value": f"item-{index}"} for index in range(30)]
    }
    (gold / "answer.yaml").write_text(
        yaml.safe_dump({"answer": subtree}),
        encoding="utf-8",
    )
    guard = GoldGuard(gold, ["*.yaml"])
    candidate = tmp_path / "candidate.yaml"
    candidate.write_text(
        yaml.safe_dump({"wrapper": {"answer": subtree}}), encoding="utf-8"
    )

    matches = guard.check_file(candidate)

    assert any(match.check == "embedded_subtree" for match in matches)


def test_long_gold_string_matches_inside_text_candidate(tmp_path: Path) -> None:
    gold, _ = _guard(tmp_path)
    long_value = "long-answer-" + ("z" * 160)
    (gold / "answer.yaml").write_text(
        yaml.safe_dump({"answer": long_value}),
        encoding="utf-8",
    )
    guard = GoldGuard(gold, ["*.yaml"])
    candidate = tmp_path / "candidate.txt"
    candidate.write_text(f"prefix\n{long_value}\nsuffix\n", encoding="utf-8")

    matches = guard.check_file(candidate)

    assert any(match.check == "long_string" for match in matches)


def test_short_common_subtrees_and_target_state_do_not_match(tmp_path: Path) -> None:
    gold, _ = _guard(tmp_path)
    (gold / "answer.yaml").write_text("common: shared\n", encoding="utf-8")
    guard = GoldGuard(gold, ["*.yaml"])
    candidate = tmp_path / "seeded-state.json"
    candidate.write_text(json.dumps({"state": {"common": "shared"}}), encoding="utf-8")

    assert guard.check_file(candidate) == ()
