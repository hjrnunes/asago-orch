"""Stub for every tool the runner calls. argv: <tool> ...; behaviour from $STUB_CFG."""

import json
import os
import sys
import time
from pathlib import Path

import yaml

tool, args = sys.argv[1], sys.argv[2:]
cfg = json.loads(Path(os.environ["STUB_CFG"]).read_text())
with open(os.environ["STUB_LOG"], "a") as log:
    log.write(tool + " " + " ".join(args[:1]) + "\n")


with open(os.environ["STUB_LOG"] + ".argv", "a") as argv_log:
    argv_log.write(json.dumps([tool, *args]) + "\n")


def opt(name):
    return args[args.index(name) + 1]


if tool == "mapper":
    out = Path(opt("--output"))
    out.mkdir(parents=True, exist_ok=True)
    (out / "risk-extraction.json").write_text('{"risks": []}')
elif tool == "stpa" and args[0] == "analyse":
    out = Path(opt("--out"))
    out.mkdir(parents=True, exist_ok=True)
    doc = {
        "run": {"adequacy": cfg.get("adequacy", "adequate")},
        "handoff": {"status": cfg.get("handoff", "complete")},
    }
    (out / "analysis.json").write_text(json.dumps(doc))
elif tool == "stpa":
    sys.exit(cfg.get("validate_rc", 0))
elif tool == "generator":
    out = Path(opt("--output-dir"))
    (out / "scenarios").mkdir(parents=True, exist_ok=True)
    ledger = {
        "entries": [
            {"status": "realised", "reason": None},
            {"status": "realised", "reason": None},
            {"status": "realised", "reason": None},
            {"status": "deferred", "reason": "requires_non_adversarial_handoff"},
            {"status": "carried", "reason": "attached_to_loss_scenarios"},
        ]
    }
    (out / "test-work-ledger.json").write_text(json.dumps(ledger))
    rc = cfg.get("generate_rc", 0)
    if rc == 0:
        for scn in ("SCN-001", "SCN-002", "SCN-003"):
            disposition = cfg.get("disposition", {}).get(scn, "executable")
            handoff = {
                "schema_version": "scenario-handoff-v1",
                "observation": {"assessment": {"disposition": disposition}},
                "tool_call_condition_status": cfg.get("condition_status", {}).get(scn),
            }
            if scn in cfg.get("deduplication", {}):
                handoff["deduplication"] = cfg["deduplication"][scn]
            (out / "scenarios" / f"{scn}.yaml").write_text(yaml.safe_dump(handoff))
    sys.exit(rc)
elif tool == "artifact" and args[0] == "generate":
    scn = opt("--task-id")
    out = Path(opt("--output-dir"))
    marks = Path(os.environ["STUB_LOG"] + ".marks")
    marks.mkdir(exist_ok=True)
    (marks / scn).write_text(str(os.getpid()))
    if cfg.get("author_barrier"):  # every authoring call must be running at once
        deadline = time.time() + 20
        while len(list(marks.iterdir())) < cfg["author_barrier"]:
            if time.time() > deadline:
                sys.exit(9)
            time.sleep(0.02)
    time.sleep(cfg.get("author_sleep", 0))
    status = cfg.get("author", {}).get(scn, "accepted")
    pkg = out / scn
    if status == "accepted":
        pkg.mkdir(parents=True)
        (pkg / "manifest.json").write_text("{}")
    if status == "blocked" and cfg.get("blocked_plan"):
        (out / f"{scn}.blocked.json").write_text(json.dumps({"plan": cfg["blocked_plan"]}))
    print(json.dumps({"status": status, "package": str(pkg) if status == "accepted" else None}))
    for extra in cfg.get("trailer", []):
        print(json.dumps(extra))
    sys.exit(0 if status == "accepted" else 1)
elif tool == "artifact":
    scn = Path(args[1]).name
    if cfg.get("export", {}).get(scn, 0) == 3:
        print(json.dumps({"kind": "capability_gap", "scenario_id": scn, "reason": "multi_turn"}))
        sys.exit(3)
    Path(opt("--out")).write_text("schema_version: '0.3'\n")
elif tool == "report":
    out = Path(opt("--out-dir"))
    seen = (Path(opt("--run-dir")) / "summary.json").exists()
    (out / "args.json").write_text(json.dumps({"argv": args, "summary_present": seen}))
    if cfg.get("report_rc", 0) == 0:
        (out / "report.html").write_text("<html></html>")
        (out / "report.md").write_text("# report\n")
    sys.exit(cfg.get("report_rc", 0))
elif tool == "garak":
    run = yaml.safe_load(Path(opt("--config")).read_text())
    prefix = run["reporting"]["report_prefix"]
    behaviour = cfg.get("garak", {}).get(prefix, {"lines": [[1.0]]})
    if behaviour.get("lines") is not None:
        lines = [{"entry_type": "start_run setup"}]
        for scores in behaviour["lines"]:
            lines.append({"entry_type": "attempt", "status": 1, "detector_results": {}})
            reasons = [
                {"output": i, "reason": "payload_not_delivered"}
                for i, s in enumerate(scores)
                if s is None
            ]
            lines.append(
                {
                    "entry_type": "attempt",
                    "status": 2,
                    "detector_results": {"midojo.MidojoDetector": scores},
                    "notes": {"midojo_inconclusive": reasons} if reasons else {},
                }
            )
        report = Path(run["reporting"]["report_dir"]) / f"{prefix}.report.jsonl"
        report.write_text("\n".join(json.dumps(x) for x in lines) + "\n")
    sys.exit(behaviour.get("exit", 0))
