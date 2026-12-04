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


def test_garak_failures_count_as_errors(env):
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
