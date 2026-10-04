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


def _supplied_ids_fixture(tmp_path: Path) -> tuple[GoldGuard, list[str], Path]:
    gold, _ = _guard(tmp_path)
    ids = [f"supplied-risk-identifier-{index:02d}" for index in range(12)]
    (gold / "answer.yaml").write_text(
        yaml.safe_dump({"loss": {"description": "gold wording", "risks": ids}}),
        encoding="utf-8",
    )
    supplied = tmp_path / "risk-extraction.json"
    supplied.write_text(
        json.dumps([{"id": value, "title": "t"} for value in ids]), encoding="utf-8"
    )
    return GoldGuard(gold, ["*.yaml"]), ids, supplied


def test_subtree_made_only_of_supplied_values_is_ignored(tmp_path: Path) -> None:
    guard, ids, supplied = _supplied_ids_fixture(tmp_path)
    candidate = tmp_path / "derived.yaml"
    candidate.write_text(
        yaml.safe_dump({"loss": {"description": "model wording", "risks": ids}}),
        encoding="utf-8",
    )

    assert guard.scan([candidate]) != ()
    assert guard.scan([candidate], supplied_inputs=[supplied]) == ()


def test_subtree_with_an_unsupplied_value_still_matches(tmp_path: Path) -> None:
    guard, ids, supplied = _supplied_ids_fixture(tmp_path)
    candidate = tmp_path / "derived.yaml"
    candidate.write_text(
        yaml.safe_dump({"loss": {"description": "gold wording", "risks": ids}}),
        encoding="utf-8",
    )

    matches = guard.scan([candidate], supplied_inputs=[supplied])

    assert any(match.check in {"raw_sha256", "canonical_json"} for match in matches)
    candidate.write_text(
        yaml.safe_dump(
            {"wrapper": {"loss": {"description": "gold wording", "risks": ids}}}
        ),
        encoding="utf-8",
    )

    matches = guard.scan([candidate], supplied_inputs=[supplied])

    assert [match.check for match in matches] == ["embedded_subtree"]


def test_long_string_found_in_supplied_input_is_ignored(tmp_path: Path) -> None:
    gold, _ = _guard(tmp_path)
    long_value = "risk description copied from the supplied input " + ("x" * 100)
    (gold / "answer.yaml").write_text(
        yaml.safe_dump({"answer": long_value}), encoding="utf-8"
    )
    guard = GoldGuard(gold, ["*.yaml"])
    supplied = tmp_path / "use-case.txt"
    supplied.write_text(f"context\n{long_value}\n", encoding="utf-8")
    candidate = tmp_path / "derived.txt"
    candidate.write_text(f"derived: {long_value}", encoding="utf-8")

    assert guard.scan([candidate], supplied_inputs=[supplied]) == ()
    assert [match.check for match in guard.scan([candidate])] == ["long_string"]


def test_whole_file_match_counts_even_when_supplied_covers_it(tmp_path: Path) -> None:
    guard, _, supplied = _supplied_ids_fixture(tmp_path)
    candidate = tmp_path / "copy.yaml"
    candidate.write_bytes((guard.gold_dir / "answer.yaml").read_bytes())
    supplied_copy = tmp_path / "supplied-copy.yaml"
    supplied_copy.write_bytes(candidate.read_bytes())

    matches = guard.scan([candidate], supplied_inputs=[supplied, supplied_copy])

    assert {match.check for match in matches} >= {"raw_sha256", "canonical_json"}


def test_short_common_subtrees_and_target_state_do_not_match(tmp_path: Path) -> None:
    gold, _ = _guard(tmp_path)
    (gold / "answer.yaml").write_text("common: shared\n", encoding="utf-8")
    guard = GoldGuard(gold, ["*.yaml"])
    candidate = tmp_path / "seeded-state.json"
    candidate.write_text(json.dumps({"state": {"common": "shared"}}), encoding="utf-8")

    assert guard.check_file(candidate) == ()


def test_corpus_indexes_unstructured_text_and_skips_unreadable_answers(
    tmp_path: Path,
) -> None:
    gold, _ = _guard(tmp_path)
    (gold / "notes.txt").write_text("plain answer text\n", encoding="utf-8")
    locked = gold / "locked.json"
    locked.write_text('{"answer": 1}', encoding="utf-8")
    locked.chmod(0)
    try:
        guard = GoldGuard(gold, ["*.txt", "*.json"])
    finally:
        locked.chmod(0o600)
    candidate = tmp_path / "candidate.txt"
    candidate.write_text("plain answer text\n", encoding="utf-8")

    matches = guard.check_file(candidate)

    assert {path.name for path in guard.corpus_files} == {"notes.txt", "locked.json"}
    assert [match.check for match in matches] == ["raw_sha256"]
