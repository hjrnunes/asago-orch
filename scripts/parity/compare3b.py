"""FROZEN HISTORICAL RECORD. Not part of the build; not maintained.

Compared the parity-t3b-* rescores (score without Garak, run at orch 650ee7f) with
.runtime/score-parity/baseline.json: recovery, by-class, by-oracle-observation, gold
statuses, probe results and judge records. It printed ALL OK. It reuses the helper
functions of make_baseline.py (its sibling in this directory; the original read the
scratchpad copy).

It ran once at orch 650ee7f. It needs this worktree's runs/ and .runtime/score-
parity/baseline.json, which are local and gitignored.

See tests/qualification/fixtures/oracle_parity/PROVENANCE.md for the whole chain. Do
not run this against a real judge endpoint.
"""

import json
import os
import sys

os.chdir(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
sys.path.insert(0, ".")

src = open(
    os.path.join(os.path.dirname(os.path.abspath(__file__)), "make_baseline.py")
).read()
head = src.split("base = {")[0]
ns = {}
exec(head, ns)
base = json.load(open(".runtime/score-parity/baseline.json"))
ok = True
for entry in base["runs"]:
    new = "parity-t3b-" + entry["rescore_run_id"].split("parity-t0-")[1]
    s = ns["score"](new)
    got = {
        "authored_test_recovery": s["counts"]["observations"]["authored_test_recovery"],
        "by_class": s["counts"]["by_class"],
        "by_oracle_observation": s["counts"]["by_oracle_observation"],
        "gold_case_status": ns["gold_status"](s),
        "probe_results": ns["probes"](new),
        "judge_records": ns["judges"](new),
    }
    checks = {k: got[k] == entry[k] for k in got}
    j = got["judge_records"]
    nd = all(v["dispatched"] is False for v in j.values())
    nre = all(v["reused"] is True for v in j.values())
    nprobes = sum(len(v["results"]) for v in got["probe_results"].values())
    print(entry["target"], entry["id"], new)
    print("  equal:", checks)
    print(
        "  judge records:",
        len(j),
        "baseline",
        entry["judged_probe_count"],
        "all dispatched:false",
        nd,
        "all reused",
        nre,
    )
    a = got["authored_test_recovery"]
    print(
        "  recovery:",
        {
            k: (v["recovered"], v["applicable"], v["needs_review"], v["not_recovered"])
            for k, v in a.items()
        },
        "probes",
        nprobes,
    )
    ok = ok and all(checks.values()) and nd and len(j) == entry["judged_probe_count"]
print("ALL OK" if ok else "DIFFERENCE")
