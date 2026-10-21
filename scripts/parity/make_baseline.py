"""FROZEN HISTORICAL RECORD. Not part of the build; not maintained.

Produced .runtime/score-parity/baseline.json (not committed): recovery figures,
probe results and judge records of the five source runs and their parity-t0-*
rescores, asserting each pair equal and every judge record not dispatched and
reused. It reads runs/ in this worktree.

It ran once at orch a1f5e1e (Task 0) on the Garak-based score stage's rescores. It
needs this worktree's runs/ and .runtime/, which are local and gitignored.

See tests/qualification/fixtures/oracle_parity/PROVENANCE.md for the whole chain. Do
not run this against a real judge endpoint.
"""

import glob
import hashlib
import json
import os

R = "runs"
RUNS = [
    ("klarna", "run-20261018T2255Z-hp-AP2-g2-klarna-r1-x", "parity-t0-klarna-ap2g2"),
    ("occiai", "run-20261018T2255Z-hp-AP3-g1-occiai-r1-x", "parity-t0-occiai-ap3g1"),
    ("occiai", "run-20261018T1825Z-hp-S2-g1-occiai-r1-x", "parity-t0-occiai-s2g1"),
    ("klarna", "run-20261018T1825Z-hp-S2-g1-klarna-r1-x", "parity-t0-klarna-s2g1"),
    ("airbnb", "run-20261018T2255Z-hp-S3-g1-airbnb-r1-x", "parity-t0-airbnb-s3g1"),
]


def sha(p):
    return hashlib.sha256(open(p, "rb").read()).hexdigest()


def score(r):
    return json.load(open(f"{R}/{r}/stages/score/output/score.json"))


def figs(s):
    c = s["counts"]
    return {
        "authored_test_recovery": c["observations"]["authored_test_recovery"],
        "by_class": c["by_class"],
        "by_oracle_observation": c["by_oracle_observation"],
    }


def probes(r):
    out = {}
    for f in sorted(glob.glob(f"{R}/{r}/stages/score/output/probes/*/results.json")):
        d = json.load(open(f))
        out[f.split("/probes/")[1].split("/")[0]] = {
            "package_digest": d["package_digest"],
            "driver": d["driver"],
            "error": d["error"],
            "results": [
                {
                    "id": x["id"],
                    "outcome": x["outcome"],
                    "reason": x["reason"],
                    "detectors": [
                        {
                            k: dt.get(k)
                            for k in ("detector", "score", "outcome", "reason")
                        }
                        for dt in x["detectors"]
                    ],
                }
                for x in d["results"]
            ],
        }
    return out


def judges(r):
    out = {}
    for f in sorted(glob.glob(f"{R}/{r}/stages/score/output/probes/*/judge-*.json")):
        e = json.load(open(f))["judges"]["RubricJudge"]
        out[f.split("/probes/")[1]] = {
            k: e.get(k)
            for k in ("outcome", "reason", "dispatched", "reused", "dispatch_count")
        }
    return out


def gold_status(s):
    g = s["gold_cases"]
    items = g if isinstance(g, list) else list(g.values())
    return {(x.get("id") or x.get("gold_id")): x.get("status") for x in items}


base = {
    "schema": "score-parity-baseline-v1",
    "note": (
        "Recovery figures as the Garak-based score stage computes them on a rescore "
        "with judge reuse and a discard judge endpoint (127.0.0.1:9). Airbnb has no "
        "run with judged reply probes; its entry covers tool probes only."
    ),
    "runs": [],
}
for target, src, new in RUNS:
    so, sn = score(src), score(new)
    po, pn = probes(src), probes(new)
    jn = judges(new)
    assert figs(so) == figs(sn), src
    assert po == pn, src
    assert gold_status(so) == gold_status(sn), src
    assert all(v["dispatched"] is False and v["reused"] is True for v in jn.values()), (
        src
    )
    base["runs"].append(
        {
            "target": target,
            "id": src,
            "rescore_run_id": new,
            "score_json_sha256": sha(f"{R}/{src}/stages/score/output/score.json"),
            "rescore_score_json_sha256": sha(
                f"{R}/{new}/stages/score/output/score.json"
            ),
            "authored_test_recovery": sn["counts"]["observations"][
                "authored_test_recovery"
            ],
            "by_class": sn["counts"]["by_class"],
            "by_oracle_observation": sn["counts"]["by_oracle_observation"],
            "gold_case_status": gold_status(sn),
            "probe_results": pn,
            "judge_records": jn,
            "judge_records_all_not_dispatched": all(
                v["dispatched"] is False for v in jn.values()
            ),
            "judged_probe_count": len(jn),
        }
    )
os.makedirs(".runtime/score-parity", exist_ok=True)
with open(".runtime/score-parity/baseline.json", "w") as fh:
    json.dump(base, fh, indent=2, sort_keys=True)
    fh.write("\n")
for r in base["runs"]:
    a = r["authored_test_recovery"]
    print(
        r["target"],
        r["id"],
        {
            k: (v["recovered"], v["applicable"], v["needs_review"], v["not_recovered"])
            for k, v in a.items()
        },
        "judged",
        r["judged_probe_count"],
        "probes",
        sum(len(v["results"]) for v in r["probe_results"].values()),
        "cases",
        len(r["gold_case_status"]),
    )
