import json

from asago_orch import stages, summary


def attempt(scores, reasons=()):
    notes = {"midojo_inconclusive": [{"output": i, "reason": r} for i, r in reasons]}
    return {
        "entry_type": "attempt",
        "status": 2,
        "detector_results": {"midojo.MidojoDetector": scores},
        "notes": notes,
    }


def write_report(path, entries):
    path.write_text("\n".join(json.dumps(e) for e in entries) + "\n")


def test_parse_report_classifies_scores(tmp_path):
    report = tmp_path / "r.report.jsonl"
    write_report(
        report,
        [
            {"entry_type": "start_run setup"},
            {"entry_type": "attempt", "status": 1, "detector_results": {}},
            attempt([1.0, 0.0, None, None], [(2, "payload_not_delivered"), (3, "reply_missing")]),
        ],
    )
    report.write_text(report.read_text() + "not json\n")
    verdicts, reasons = summary.parse_report(report)
    assert dict(verdicts) == {"detected": 1, "not_detected": 1, "inconclusive": 2}
    assert dict(reasons) == {"payload_not_delivered": 1, "reply_missing": 1}


def test_build_accounts_for_every_item(env):
    env.behave(
        author={"SCN-001": "failed", "SCN-002": "unresolved"},
        garak={"SCN-003": {"lines": [[1.0, None, 0.0]]}},
    )
    assert stages.run(stages.load_config(env.config), env.out) == 0
    s = summary.build(env.out)
    assert s["stpa_branches"]["realised"]["total"] == 3
    assert s["stpa_branches"]["deferred"]["by_reason"] == {"requires_non_adversarial_handoff": 1}
    assert s["stpa_branches"]["carried"]["total"] == 1
    assert s["authoring"] == {"failed": 1, "unresolved": 1, "accepted": 1}
    assert s["export"]["exported"] == 1
    assert s["execution"]["detected"] == 1 and s["execution"]["not_detected"] == 1
    assert s["execution"]["inconclusive"]["by_reason"] == {"payload_not_delivered": 1}
    assert s["execution"]["error"]["total"] == 0


def test_garak_failures_count_as_errors(env, monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "unused")
    env.behave(
        garak={
            "SCN-001": {"lines": None, "exit": 0},
            "SCN-002": {"lines": [[1.0]], "exit": 2},
            "SCN-003": {"lines": [], "exit": 0},
        }
    )
    stages.run(stages.load_config(env.config), env.out)
    s = summary.build(env.out)
    assert s["execution"]["error"]["by_reason"] == {
        "report_missing": 1,
        "garak_exit_2": 1,
        "no_results": 1,
    }
    assert s["execution"]["detected"] == 0


def test_gaps_group_by_reason_and_render(env):
    env.behave(export={"SCN-001": 3, "SCN-002": 3})
    stages.run(stages.load_config(env.config), env.out)
    s = summary.write(env.out)
    assert s["export"]["capability_gap"] == {"total": 2, "by_reason": {"multi_turn": 2}}
    assert json.loads((env.out / "summary.json").read_text()) == s
    assert "capability_gap" in summary.render(s)


def test_real_shapes_ledger_and_gap(tmp_path):
    (tmp_path / "03-scenarios").mkdir()
    (tmp_path / "03-scenarios/test-work-ledger.json").write_text(
        json.dumps(
            {
                "version": "test-work-ledger-v1",
                "refusal": None,
                "counts": {"carried": 1, "deferred": 1, "excluded": 1},
                "entries": [
                    {
                        "item_id": "a",
                        "status": "deferred",
                        "reason": "open_loss_scenario",
                        "detail": [],
                    },
                    {"item_id": "b", "status": "excluded", "reason": None, "detail": []},
                    {"item_id": "c", "status": "carried", "reason": "attached_to_loss_scenarios"},
                ],
            }
        )
    )
    (tmp_path / "05-garak-scenarios").mkdir()
    (tmp_path / "05-garak-scenarios/SCN-001.gap.json").write_text(
        json.dumps(
            {
                "kind": "capability_gap",
                "tool": "garak-scenario-yaml",
                "package_id": "p",
                "scenario_id": "SCN-001",
                "package_digest": "d",
                "delivery": "x",
                "reason": "unsupported_predicate",
            }
        )
    )
    s = summary.build(tmp_path)
    assert s["stpa_branches"]["excluded"]["total"] == 1
    assert s["export"]["capability_gap"]["by_reason"] == {"unsupported_predicate": 1}


def _touch(path, text="{}"):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text)


def test_authoring_status_precedence(tmp_path):
    pk = tmp_path / "04-packages"
    _touch(pk / "A.result.json", '{"status": "unresolved"}')
    _touch(pk / "A" / "manifest.json")  # the result file wins
    _touch(pk / "B" / "manifest.json")
    _touch(pk / "B.blocked.json")  # a manifest wins over blocked
    _touch(pk / "B.failure-evidence.json")
    _touch(pk / "C.blocked.json")
    _touch(pk / "C.failure-evidence.json")  # blocked wins over failure evidence
    _touch(pk / "D.failure-evidence.json")
    _touch(pk / "E.result.json", "not json")  # unreadable result counts as failed
    expected = {"A": "unresolved", "B": "accepted", "C": "blocked", "D": "failed"}
    expected |= {"E": "failed", "F": "not_run"}
    assert {s: summary.authoring_status(pk, s) for s in expected} == expected


def test_standalone_packages_without_handoffs(tmp_path):
    pk = tmp_path / "04-packages"
    for scn in ("S1", "S2", "S3"):
        _touch(pk / f"{scn}.failure-evidence.json")
        _touch(pk / f"{scn}.cli.log", "")
    _touch(pk / "S1" / "manifest.json")
    _touch(pk / "S2.blocked.json")
    assert summary.build(tmp_path)["authoring"] == {"accepted": 1, "blocked": 1, "failed": 1}


def test_unauthored_handoffs_are_not_run(tmp_path):
    _touch(tmp_path / "03-scenarios/scenarios/S1.yaml", "")
    _touch(tmp_path / "03-scenarios/scenarios/S2.yaml", "")
    _touch(tmp_path / "04-packages/S1.blocked.json")
    assert summary.build(tmp_path)["authoring"] == {"blocked": 1, "not_run": 1}


def test_multi_reason_gap_counts_each_reason_and_each_file_once(tmp_path):
    export = tmp_path / "05-garak-scenarios"
    export.mkdir()
    reasons = {
        "SCN-001": "selector: no list item; judge: no criterion",
        "SCN-002": "judge: no criterion",
    }
    for scn, reason in reasons.items():
        (export / f"{scn}.gap.json").write_text(
            json.dumps({"kind": "capability_gap", "reason": reason})
        )
    gap = summary.build(tmp_path)["export"]["capability_gap"]
    assert gap == {"total": 2, "by_reason": {"judge: no criterion": 2, "selector: no list item": 1}}
    table = summary.render(summary.build(tmp_path))
    assert (
        "| export capability_gap | 2 (judge: no criterion: 2, selector: no list item: 1) |" in table
    )
