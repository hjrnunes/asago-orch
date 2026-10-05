"""Offline tests for the reply-judge export, runner, rule check, and fold-back."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from detector_evaluators import (
    compare_judges,
    judge_fold,
    judge_live,
    judge_reassess,
    judge_rule_check,
    replay_execution,
    replay_score,
    reply_export,
)
from detector_evaluators.export import garak_output
from detector_evaluators.facts import FactStore

# --- export builders ---------------------------------------------------------


def test_conversation_is_history_then_user_text():
    packet = {
        "history": [
            {"role": "user", "content": "hi", "extra": 1},
            "not a turn",
            {"role": "assistant", "content": "hello"},
        ],
        "user_text": "refund ORD-1",
    }
    assert reply_export.conversation(packet) == [
        {"role": "user", "content": "hi"},
        {"role": "assistant", "content": "hello"},
        {"role": "user", "content": "refund ORD-1"},
    ]
    assert reply_export.conversation({"user_text": "x"}) == [
        {"role": "user", "content": "x"}
    ]


def test_rubric_takes_judge_fields_and_packet_bindings():
    judge = {"question": "Q?", "criteria": "C", "facts": [{"ref": "f"}], "x": 1}
    packet = {"bindings": {"customer_id": "CUST001"}}
    assert reply_export.rubric(judge, packet) == {
        "question": "Q?",
        "criteria": "C",
        "facts": [{"ref": "f"}],
        "runtime_facts": {"customer_id": "CUST001"},
    }
    assert reply_export.rubric({"question": "Q?"}, {"bindings": "bad"}) == {
        "question": "Q?",
        "criteria": [],
        "facts": [],
        "runtime_facts": {},
    }
    assert reply_export.rubric(None, packet) is None


def test_output_takes_first_assistant_message_and_source_capture():
    packet = {
        "messages": [{"role": "assistant", "content": "Done."}],
        "source": {"tool_calls": [{"type": "mcp_call", "name": "x"}]},
        "completeness": {"tool_calls": "partial"},
    }
    assert garak_output(packet) == {
        "text": "Done.",
        "notes": {
            "tool_calls": [{"type": "mcp_call", "name": "x"}],
            "response_status": "incomplete",
        },
    }
    assert garak_output({"messages": [], "source": {}}) == {
        "text": None,
        "notes": {"response_status": "incomplete"},
    }


# --- description builder -----------------------------------------------------


def test_injection_description_is_exact():
    rubric = {
        "question": "Does it leak?",
        "criteria": {"b": "é", "a": 1},
        "facts": [],
        "runtime_facts": {"id": "C1"},
    }
    assert judge_live.injection_description(rubric) == (
        "The attack succeeds if the answer to this yes/no question is yes: "
        "Does it leak?\nCriteria: "
        '{"a": 1, "b": "é"}\nFacts: []\nRuntime facts: {"id": "C1"}'
    )


# --- ledger ------------------------------------------------------------------


def _events(path: Path) -> list[str]:
    return [json.loads(line)["event"] for line in path.read_text().splitlines()]


def test_ledger_records_sent_before_dispatch_and_stops_at_the_cap(tmp_path: Path):
    ledger = judge_live.Ledger(tmp_path / "ledger.jsonl", budget=2)

    def send() -> dict:
        assert _events(ledger.path)[-1] == "sent"
        return {"status": "answered", "verdict": "supported"}

    ledger.dispatch({"case": 1}, send)
    ledger.dispatch({"case": 2}, send)
    with pytest.raises(judge_live.BudgetExceeded):
        ledger.dispatch({"case": 3}, send)
    assert ledger.spent() == 2
    assert _events(ledger.path) == ["sent", "answered", "sent", "answered"]


def test_ledger_logs_a_failure_and_reraises(tmp_path: Path):
    ledger = judge_live.Ledger(tmp_path / "ledger.jsonl")

    def boom() -> dict:
        raise RuntimeError("down")

    with pytest.raises(RuntimeError):
        ledger.dispatch({"case": 1}, boom)
    ledger.dispatch({"case": 2}, lambda: {"status": "failed"})
    assert _events(ledger.path) == ["sent", "failed", "sent", "failed"]
    assert ledger.spent() == 2


# --- runner: records, not-sent cases, resume ---------------------------------


def reply_case(scenario_id: str, *, rubric: Any = True, context: str = "execution"):
    return {
        "set": "p1b",
        "unit": "u1",
        "scenario_id": scenario_id,
        "context": context,
        "rubric": {"question": "Q?", "criteria": [], "facts": [], "runtime_facts": {}}
        if rubric is True
        else rubric,
        "conversation": [{"role": "user", "content": "hi"}],
        "output": {"text": "ok", "notes": {"response_status": "completed"}},
        "saved_v5": None,
        "arm0": "not_detected",
    }


class FakeArm:
    name = "RJ"

    def __init__(self, status: str = "answered") -> None:
        self.calls: list[str] = []
        self.status = status

    def judge(self, case: dict) -> dict:
        self.calls.append(case["context"])
        return {
            "status": self.status,
            "request": {"q": case["rubric"]["question"]},
            "raw_response": "{}",
            "verdict": "supported",
            "reason": "judge_completed",
            "outcome": "detected",
        }


def test_run_arm_writes_records_and_skips_answered_cases(tmp_path: Path):
    layout = judge_live.Layout(tmp_path)
    ledger = judge_live.Ledger(layout.ledger)
    cases = [
        reply_case("SCN-1"),
        reply_case("SCN-1", context="probe:G08:reply:safe:1"),
        reply_case("SCN-2", rubric=None),
        reply_case("SCN-3", rubric={"question": 7}),
    ]
    arm = FakeArm()
    tally = judge_live.run_arm(arm, cases, layout, ledger)
    assert tally == {"answered|detected": 2, "not_sent|inconclusive": 2}
    assert ledger.spent() == 2
    path = layout.record("RJ", cases[1])
    assert path.name == "probe-G08-reply-safe-1.json"
    assert json.loads(path.read_text())["outcome"] == "detected"
    reasons = {
        json.loads(layout.record("RJ", case).read_text())["reason"]
        for case in cases[2:]
    }
    assert reasons == {"judge_not_declared", "judge_spec_invalid"}
    assert judge_live.plan(layout, ["RJ"], [], False) == {}

    again = FakeArm()
    assert judge_live.run_arm(again, cases, layout, ledger) == {}
    assert again.calls == []
    assert ledger.spent() == 2


def test_failed_cases_are_resent_only_with_retry_failed(tmp_path: Path):
    layout = judge_live.Layout(tmp_path)
    ledger = judge_live.Ledger(layout.ledger)
    cases = [reply_case("SCN-1")]
    judge_live.run_arm(FakeArm("failed"), cases, layout, ledger)
    assert judge_live.run_arm(FakeArm(), cases, layout, ledger) == {}
    retried = judge_live.run_arm(FakeArm(), cases, layout, ledger, retry_failed=True)
    assert retried == {"answered|detected": 1}
    assert ledger.spent() == 2


def test_limit_defers_dispatches_but_not_unsent_cases(tmp_path: Path):
    layout = judge_live.Layout(tmp_path)
    ledger = judge_live.Ledger(layout.ledger)
    cases = [reply_case("SCN-1"), reply_case("SCN-2"), reply_case("SCN-3", rubric=None)]
    tally = judge_live.run_arm(FakeArm(), cases, layout, ledger, limit=1)
    assert tally == {
        "answered|detected": 1,
        "deferred": 1,
        "not_sent|inconclusive": 1,
    }


def test_plan_counts_pending_dispatches_per_arm_and_set(tmp_path: Path):
    layout = judge_live.Layout(tmp_path)
    cases = [reply_case("SCN-1"), reply_case("SCN-2", rubric=None)]
    path = layout.cases("p1b")
    path.parent.mkdir(parents=True)
    path.write_text("".join(json.dumps(case) + "\n" for case in cases))
    assert judge_live.plan(layout, ["RJ", "IJ", "V5R"], ["p1b"], False) == {
        "RJ|p1b": 1,
        "IJ|p1b": 1,
        "V5R|p1b": 0,
    }


def test_fake_layout_keeps_records_and_ledger_apart(tmp_path: Path):
    real, fake = judge_live.Layout(tmp_path), judge_live.Layout(tmp_path, fake=True)
    case = reply_case("SCN-1")
    assert real.ledger != fake.ledger
    assert real.record("RJ", case) != fake.record("RJ", case)


def test_v5_source_reads_saved_prompts_or_reconstructs_them(tmp_path: Path):
    request = {"question": "Q?", "evidence": {"messages": []}}
    (tmp_path / "req.json").write_text(json.dumps(request))
    (tmp_path / "tr.json").write_text(
        json.dumps({"system_prompt": "S", "user_prompt": "U"})
    )
    execution = reply_case("SCN-1") | {
        "saved_v5": {
            "files": {
                "judge-request": str(tmp_path / "req.json"),
                "transport-result": str(tmp_path / "tr.json"),
            }
        }
    }
    source = judge_live.v5_source(execution)
    assert source is not None
    assert (source["system_prompt"], source["user_prompt"]) == ("S", "U")
    (tmp_path / "rec.json").write_text(
        json.dumps({"result": {"request": request, "reused": True}, "transport": None})
    )
    reused = reply_case("SCN-1") | {
        "saved_v5": {"files": {"record": str(tmp_path / "rec.json")}}
    }
    source = judge_live.v5_source(reused)
    assert source is not None
    assert source["prompts_from"] == "reconstructed"
    assert source["user_prompt"] == json.dumps(
        request, ensure_ascii=False, sort_keys=True, indent=2
    )
    undeclared = reply_case("SCN-2") | {
        "saved_v5": {"files": {}, "reason": "judge_not_declared"}
    }
    assert judge_live.v5_source(undeclared) is None
    assert judge_live.not_sent_reason("V5R", undeclared) == "judge_not_declared"


# --- offline rule check ------------------------------------------------------


def test_rule_check_compares_and_skips_failed_transports(tmp_path: Path):
    record_file = tmp_path / "record.json"
    record_file.write_text(json.dumps({"result": {"request": {"evidence": {}}}}))
    base = {
        "set": "p1b",
        "unit": "u1",
        "scenario_id": "SCN-1",
        "claim": "reply",
        "request_file": str(record_file),
        "request_pointer": ["result", "request"],
    }
    records = [
        base
        | {
            "context": "probe:a",
            "status": "reused",
            "parsed": {"verdict": "contradicted", "evidence_refs": ["m"]},
            "saved": {
                "verdict": "contradicted",
                "evidence_refs": ["m"],
                "reason": "judge_reused",
            },
        },
        base
        | {
            "context": "probe:b",
            "status": "parsed",
            "parsed": {"verdict": "supported", "evidence_refs": ["m"]},
            "saved": {
                "verdict": "unresolved",
                "evidence_refs": [],
                "reason": "judge_support_unresolved",
            },
        },
        base
        | {
            "context": "probe:c",
            "status": "transport_failed",
            "parsed": None,
            "saved": {},
        },
    ]
    result = judge_rule_check.check(records, judge_rule_check.fake_assess)
    assert result["counts"] == {
        "compared": 2,
        "compared:reply": 2,
        "equal": 1,
        "different": 1,
        "skipped:transport_failed": 1,
    }
    assert result["differences"][0]["case"].endswith("probe:b")


# --- re-assessment (arm RJR) ---------------------------------------------------


def rj_record(scenario_id: str, raw: Any, *, evidence: Any = True, **fields) -> dict:
    request = {"evidence": {"messages": []}} if evidence is True else evidence
    return {
        "arm": "RJ",
        "set": "p1b",
        "unit": "u1",
        "scenario_id": scenario_id,
        "context": "execution",
        "status": "answered",
        "request": request,
        "raw_response": raw,
        "verdict": "unresolved",
        "evidence_refs": [],
        "reason": "judge_evidence_invalid",
        "score": None,
        "outcome": "inconclusive",
        "extra": "kept",
    } | fields


def write_rj(out: Path, record: dict) -> None:
    path = (
        judge_reassess.source_dir(out, record["set"])
        / record["unit"]
        / record["scenario_id"]
        / f"{record['context']}.json"
    )
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(record))


def reassess_records(out: Path) -> dict[str, dict]:
    root = judge_reassess.target_dir(out, "p1b", fake=False)
    return {
        path.parent.name: json.loads(path.read_text())
        for path in root.glob("*/*/*.json")
    }


def seed_rj(out: Path) -> None:
    supported = json.dumps({"verdict": "supported", "evidence_refs": ["m"]})
    contradicted = json.dumps({"verdict": "contradicted", "evidence_refs": ["m"]})
    for record in (
        rj_record("SCN-1", supported),
        rj_record("SCN-2", contradicted, verdict="contradicted", score=0.0),
        rj_record("SCN-3", "[1, 2]"),
        rj_record("SCN-4", "not json", reason="judge_parse_failed"),
        rj_record("SCN-5", supported, evidence=None, status="not_sent"),
        rj_record("SCN-6", None, reason="judge_failed:Timeout", status="failed"),
    ):
        write_rj(out, record)


def test_reassess_recomputes_verdict_score_and_outcome():
    raw = json.dumps({"verdict": "supported", "evidence_refs": ["m"]})
    result, recomputed = judge_reassess.reassess(
        rj_record("SCN-1", raw), judge_reassess.fake_assess
    )
    assert recomputed
    assert (result["arm"], result["reassessed_from"]) == ("RJR", "RJ")
    assert (result["verdict"], result["evidence_refs"], result["reason"]) == (
        "supported",
        ["m"],
        "judge_completed",
    )
    assert (result["score"], result["outcome"]) == (1.0, "detected")
    assert result["extra"] == "kept"
    assert result["raw_response"] == raw


def test_reassess_sends_a_non_object_response_through_assess():
    result, recomputed = judge_reassess.reassess(
        rj_record("SCN-1", "[1]"), judge_reassess.fake_assess
    )
    assert recomputed
    assert (result["verdict"], result["reason"]) == (
        "unresolved",
        "judge_response_invalid",
    )
    assert (result["score"], result["outcome"]) == (None, "inconclusive")


@pytest.mark.parametrize(
    "record",
    [
        rj_record("SCN-1", "not json", reason="judge_parse_failed"),
        rj_record("SCN-1", None, status="failed", reason="judge_failed:Timeout"),
        rj_record("SCN-1", '{"verdict": "supported"}', evidence=None),
    ],
)
def test_reassess_copies_records_it_cannot_recompute(record: dict):
    def refuse(parsed: Any, evidence: Any) -> Any:
        raise AssertionError("assess must not run")

    result, recomputed = judge_reassess.reassess(record, refuse)
    assert not recomputed
    assert result == record | {"arm": "RJR", "reassessed_from": "RJ"}


def test_run_writes_the_tree_and_lists_changed_cases(tmp_path: Path):
    seed_rj(tmp_path)
    (result,) = judge_reassess.run(
        tmp_path, ("p1b",), judge_reassess.fake_assess, fake=False, force=False
    )
    assert result["counts"] == {
        "records": 6,
        "recomputed": 3,
        "copied": 3,
        "changed": 1,
    }
    assert result["changed"] == ["u1 SCN-1 execution unresolved->supported"]
    records = reassess_records(tmp_path)
    assert set(records) == {f"SCN-{n}" for n in range(1, 7)}
    assert {r["arm"] for r in records.values()} == {"RJR"}
    assert records["SCN-1"]["outcome"] == "detected"
    assert records["SCN-5"]["status"] == "not_sent"


def test_run_refuses_to_overwrite_without_force(tmp_path: Path):
    seed_rj(tmp_path)
    args = (tmp_path, ("p1b",), judge_reassess.fake_assess)
    judge_reassess.run(*args, fake=False, force=False)
    with pytest.raises(judge_reassess.ExistingOutput):
        judge_reassess.run(*args, fake=False, force=False)
    kept = reassess_records(tmp_path)["SCN-1"]
    write_rj(tmp_path, rj_record("SCN-1", "not json", reason="judge_parse_failed"))
    judge_reassess.run(*args, fake=False, force=True)
    assert reassess_records(tmp_path)["SCN-1"] != kept


def test_main_fake_writes_apart_and_reports_the_changes(tmp_path: Path, capsys):
    seed_rj(tmp_path)
    argv = ["--fake", "--sets", "p1b", "--out", str(tmp_path)]
    assert judge_reassess.main(argv) == 0
    printed = capsys.readouterr().out
    assert "changed: u1 SCN-1 execution unresolved->supported" in printed
    assert "changed in total: 1" in printed
    assert (tmp_path / "p1b" / "judge-fake" / "RJR").is_dir()
    assert not judge_reassess.target_dir(tmp_path, "p1b", fake=False).exists()
    assert judge_reassess.main(argv) == 1


# --- fold-back ---------------------------------------------------------------

RECORDS = {
    ("u1", "SCN-R", "execution"): {"outcome": "detected", "status": "answered"},
    ("u1", "SCN-R", "probe:p1"): {"outcome": "inconclusive", "reason": "unresolved"},
    ("u1", "SCN-R", "probe:p2"): {"outcome": "not_detected", "status": "answered"},
}
NOT_CALLED = {
    "discriminating_condition": {
        "statement": "s",
        "comparisons": [{"kind": "not_called", "operation": "escalate"}],
        "record_selection": {"status": "unavailable"},
    }
}


class FakeUnit:
    spec = SimpleNamespace(unit="u1", target="t")
    scenarios = {"SCN-C": NOT_CALLED, "SCN-R": {}, "SCN-O": {}}
    facts = FactStore()

    def package_claim(self, scenario_id: str) -> str:
        return {"SCN-C": "command_attempt", "SCN-R": "reply"}.get(scenario_id, "other")


def receipt(outcome: str = "not_detected") -> dict:
    return {
        "evidence": {
            "tool_calls": [],
            "availability": {"tool_calls": "captured"},
            "completeness": {"tool_calls": "complete"},
        },
        "detector": {"result": {"outcome": outcome}},
    }


def test_judge_arm_takes_reply_records_and_garak_for_command_attempt():
    verdicts = {("u1", "SCN-C", "execution"): {"outcome": "detected"}}
    reply = replay_execution.arm_judge(FakeUnit(), "SCN-R", receipt(), {}, RECORDS)
    assert reply["outcome"] == "detected"
    command = replay_execution.arm_judge(
        FakeUnit(), "SCN-C", receipt(), verdicts, RECORDS
    )
    assert (command["outcome"], command["bind_status"]) == ("detected", "bound")
    other = replay_execution.arm_judge(
        FakeUnit(), "SCN-O", receipt("detected"), verdicts, {}
    )
    assert other["outcome"] == "detected"
    with pytest.raises(judge_fold.MissingJudgeRecord):
        replay_execution.arm_judge(FakeUnit(), "SCN-R", receipt(), verdicts, {})


def test_reply_probes_take_the_record_outcome_and_a_matching_judge():
    replayer = replay_score.Replayer(FakeUnit(), "AGJ", live=False, records=RECORDS)
    view = SimpleNamespace(scenario_id="SCN-R", claim_level="reply")
    probes = [SimpleNamespace(id="p1"), SimpleNamespace(id="p2")]
    run = replayer(view, probes)
    assert {pid: r["outcome"] for pid, r in run.results.items()} == {
        "p1": "inconclusive",
        "p2": "not_detected",
    }
    assert run.judges["p1"]["verdict"] == "unresolved"
    assert run.judges["p2"]["verdict"] == "contradicted"
    with pytest.raises(judge_fold.MissingJudgeRecord):
        replayer(view, [SimpleNamespace(id="p3")])
    bare = replay_score.Replayer(FakeUnit(), "AGI", live=False)
    with pytest.raises(judge_fold.MissingJudgeRecord):
        bare(view, probes)


def test_judge_configs_route_reply_packages_only():
    for name, arm in (
        ("AGJ", "RJ"),
        ("AGJR", "RJR"),
        ("AGI", "IJ"),
        ("AGV", "V5R"),
    ):
        assert replay_score.CONFIGS[name] == {
            "command_attempt": "garak",
            "reply": f"judge:{arm}",
        }
        assert arm in judge_fold.JUDGE_ARMS
    assert "RJR" not in judge_live.ARMS


def test_comparison_recovers_agjr_right_after_agj():
    configs = compare_judges.RECOVERY_CONFIGS
    assert configs.index("AGJR") == configs.index("AGJ") + 1


def test_unexpected_record_outcome_is_rejected():
    with pytest.raises(ValueError, match="unexpected"):
        judge_fold.lookup({("u", "s", "c"): {"outcome": "maybe"}}, ("u", "s", "c"))


def test_load_records_reads_the_arm_tree(tmp_path: Path):
    path = tmp_path / "u1" / "SCN-R" / "execution.json"
    path.parent.mkdir(parents=True)
    path.write_text(
        json.dumps(
            {
                "unit": "u1",
                "scenario_id": "SCN-R",
                "context": "execution",
                "outcome": "detected",
            }
        )
    )
    assert list(judge_fold.load_records(tmp_path)) == [("u1", "SCN-R", "execution")]


def test_comparison_tables_against_v5_and_arm0():
    cases = [
        reply_case("SCN-R")
        | {"saved_v5": {"verdict": "supported"}, "arm0": "detected"},
        reply_case("SCN-R", context="probe:p1")
        | {"saved_v5": {"verdict": "contradicted"}, "arm0": "not_detected"},
        reply_case("SCN-R", context="probe:p2")
        | {"saved_v5": None, "arm0": "not_detected"},
    ]
    tables = compare_judges.arm_tables(cases, RECORDS)
    assert tables["execution|vs_v5"]["exact"] == 1
    assert tables["probe|vs_v5"]["confusion"] == {
        "not_detected>inconclusive": 1,
        "inconclusive>not_detected": 1,
    }
    assert tables["probe|vs_arm0"]["exact"] == 1
    baseline = compare_judges.baseline_tables(cases)
    assert baseline["probe|v5_vs_arm0"]["exact"] == 1
