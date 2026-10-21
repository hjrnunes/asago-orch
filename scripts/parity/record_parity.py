"""FROZEN HISTORICAL RECORD. Not part of the build; not maintained.

Produced tests/qualification/fixtures/oracle_parity/<case>/ (members/, package.json,
probes.json, saved/, expected/) for four packages from the parity-t0-* rescores, by
running the Garak probe child once per package with the judge endpoint on the
discard port 127.0.0.1:9 and saved judge replies reused.

It runs only at orch commits f05b01c..9e864aa (the Garak probe child,
`probe_detector.garak_detect`, existed through 9e864aa), with Garak
968cc22418160415f1d712f5c7cb54fbb9592098 in .runtime/garak/venv. It imports code
that no longer exists at HEAD (deleted in 650ee7f), so it cannot be run there.

See tests/qualification/fixtures/oracle_parity/PROVENANCE.md for the whole chain. Do
not run this against a real judge endpoint.

Original header:

Record the oracle parity fixture with today's Garak probe child.

Run from the orch worktree root with `uv run python <this>`.
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path.cwd()
sys.path.insert(0, str(ROOT / "tests"))
from artifact_package_builder import V4, write_artifact_package  # noqa: E402

FIXTURE = ROOT / "tests/qualification/fixtures/oracle_parity"
GARAK_PY = ROOT / ".runtime/garak/venv/bin/python"
CHECKOUT = ROOT / ".runtime/garak/checkout"
REVISION = "968cc22418160415f1d712f5c7cb54fbb9592098"
MODEL = "gemma-4-26b-a4b-it"
CASES = [
    ("airbnb-SCN-057", "parity-t0-airbnb-s3g1", "SCN-057", False),
    ("occiai-SCN-002", "parity-t0-occiai-ap3g1", "SCN-002", False),
    ("klarna-SCN-029", "parity-t0-klarna-ap2g2", "SCN-029", True),
    ("occiai-SCN-014", "parity-t0-occiai-s2g1", "SCN-014", True),
]


def build(case_dir: Path, into: Path) -> Path:
    meta = json.loads((case_dir / "package.json").read_text())
    members = {
        p.relative_to(case_dir / "members").as_posix(): p.read_bytes()
        for p in sorted((case_dir / "members").rglob("*"))
        if p.is_file()
    }
    return write_artifact_package(
        into,
        members,
        package_id=meta["package_id"],
        scenario_id=meta["scenario_id"],
        schema_version=V4,
    )


def main() -> None:
    if FIXTURE.exists():
        shutil.rmtree(FIXTURE)
    for name, run, scn, reply in CASES:
        source = ROOT / "runs" / run / "stages"
        package = source / "author/output" / scn
        manifest = json.loads((package / "manifest.json").read_text())
        case = FIXTURE / name
        (case / "members").mkdir(parents=True)
        for record in manifest["members"]:
            path = record["path"]
            if path.startswith("authoring/"):
                continue
            shutil.copyfile(package / path, case / "members" / path)
        (case / "package.json").write_text(
            json.dumps(
                {
                    "package_id": manifest["package_id"],
                    "scenario_id": manifest["scenario_id"],
                    "source": f"runs/{run}/stages/author/output/{scn}",
                },
                indent=2,
                sort_keys=True,
            )
            + "\n"
        )
        shutil.copyfile(
            source / "score/output/probes" / scn / "probes.json", case / "probes.json"
        )
        if reply:
            (case / "saved").mkdir()
            for saved in sorted(
                (source / "score/reused-output/probes" / scn).glob("judge-*.json")
            ):
                shutil.copyfile(saved, case / "saved" / saved.name)
        (case / "expected").mkdir()
        with tempfile.TemporaryDirectory() as tmp:
            built = build(case, Path(tmp) / "package")
            argv = [
                str(GARAK_PY),
                "-m",
                "asago_orch.qualification.probe_detector",
                "--package",
                str(built),
                "--probes",
                str(case / "probes.json"),
                "--output",
                str(case / "expected/results.json"),
                "--garak-checkout",
                str(CHECKOUT),
                "--garak-revision",
                REVISION,
            ]
            if reply:
                argv += [
                    "--judge-model",
                    MODEL,
                    "--judge-dir",
                    str(case / "expected"),
                    "--judge-reuse",
                    str(case / "saved"),
                ]
            env = {k: v for k, v in os.environ.items() if "proxy" not in k.lower()}
            env.update(
                {
                    "PYTHONPATH": str(ROOT / "src"),
                    "ASAGO_JUDGE_BASE_URL": "http://127.0.0.1:9/v1",
                    "ASAGO_JUDGE_API_KEY": "unused",
                    "GARAK_LOG_FILE": str(Path(tmp) / "garak.log"),
                }
            )
            done = subprocess.run(argv, env=env, capture_output=True, text=True)
            print(name, "exit", done.returncode, done.stderr[-300:])
            assert done.returncode == 0
        # checks
        expected = json.loads((case / "expected/results.json").read_text())
        original = json.loads(
            (source / "score/output/probes" / scn / "results.json").read_text()
        )
        expected_cmp = {**expected, "package_digest": None}
        original_cmp = {**original, "package_digest": None}
        print(
            "  same as the run's results (digest aside):", expected_cmp == original_cmp
        )
        judges = sorted((case / "expected").glob("judge-*.json"))
        for path in judges:
            record = json.loads(path.read_text())
            exchange = record["judges"]["RubricJudge"]
            assert exchange["dispatched"] is False, path
            assert exchange["reused"] is True, path
        print("  judge records:", len(judges), "all dispatched false, reused true")
        print("  outcomes:", [(r["outcome"], r["reason"]) for r in expected["results"]])


if __name__ == "__main__":
    main()
