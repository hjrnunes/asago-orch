"""Reports, the beyond-gold run listing and twin pairing name use case and target.

A use case is separate from its target: ``klarna`` and a second use case,
``klarna-disputes``, both run on the ``klarna`` target. Every report reads the
two ids from ``run.json`` and shows them apart, and twin pairing never pairs
two runs on one target. A record from before use cases names only
``target.id``, which reads as both.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from reporting_support import write_component_tree
from run_record_builder import create_run_record
from test_beyond_gold import SSSOM, RunFixture
from test_score import (
    TARGET,
    _config,
    _evaluation_stages,
    _fake_probe_runner,
    _score_settings,
    _write_author,
    _write_discover,
    _write_execute,
    _write_generate_with_coverage,
    _writer,
    consumer_preflight,  # noqa: F401 - an autouse fixture, active here too
)
from twin_pairing_support import LANDED, REJECTED, package, run_tree
from use_case_fixtures import write_use_case

from asago_orch.__main__ import main
from asago_orch.beyond_gold import write_beyond_gold
from asago_orch.run import RunRunner
from asago_orch.run.report_results import build_report_results
from asago_orch.run.score import SCORE_HTML, SCORE_MARKDOWN, make_score_runner
from asago_orch.twin_pairing import PairingError
from asago_orch.twin_pairing.command import write_twin_pairing

DISPUTES = "klarna-disputes"
USE_CASES = (TARGET, DISPUTES)
VIOLATED = package(outcome="detected", call_result=LANDED)
BLOCKED = package(outcome="detected", call_result=REJECTED)


def _record(run_dir: Path, use_case: str | None, target: str = TARGET) -> None:
    """Rewrite ``run.json`` to name *use_case* (no key when None) on *target*."""

    path = run_dir / "run.json"
    document: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    document.update(schema_version=1, target={"id": target})
    document.pop("use_case", None)
    if use_case is not None:
        document["use_case"] = {"id": use_case}
    path.write_text(json.dumps(document), encoding="utf-8")


def _field(page: str, label: str) -> str | None:
    """Return the value the first header item or field of *label* shows."""

    label = re.escape(label)
    found = re.search(
        rf"<dt>{label}</dt><dd>(?P<field>[^<]*)</dd>"
        rf"|<span>{label} <b>(?P<header>[^<]*)</b></span>",
        page,
    )
    return (found.group("field") or found.group("header")) if found else None


def _report_run(tmp_path: Path, run_id: str, use_case: str | None) -> Path:
    runs = tmp_path / "runs"
    write_component_tree(runs / run_id, with_execute=True)
    _record(runs / run_id, use_case)
    out = tmp_path / f"out-{run_id}"
    argv = ["report", "run", "--run", run_id, "--runs-dir", str(runs)]
    assert main([*argv, "--out", str(out)]) == 0
    return out


# --- results, summary and engineering pages --------------------------------------


@pytest.mark.parametrize("use_case", USE_CASES)
def test_the_run_pages_and_results_name_the_use_case_beside_the_target(
    tmp_path: Path, use_case: str
) -> None:
    out = _report_run(tmp_path, "run-1", use_case)

    results = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert (results["use_case"], results["target"]) == (use_case, TARGET)
    summary = (out / "summary.html").read_text(encoding="utf-8")
    engineering = (out / "engineering.html").read_text(encoding="utf-8")
    for page in (summary, engineering):
        assert _field(page, "Use case") == use_case
        assert _field(page, "Target") == TARGET
    # The provenance's Target block keeps the revision and names the use case.
    block = engineering.split("<h4>Target</h4>", 1)[1].split("<h4>Pins</h4>", 1)[0]
    assert _field(block, "Use case") == use_case
    assert _field(block, "Target") == TARGET
    assert _field(block, "Checkout commit") == "not recorded"


def test_a_record_before_use_cases_shows_its_target_as_both(tmp_path: Path) -> None:
    out = _report_run(tmp_path, "run-1", None)

    results = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert (results["use_case"], results["target"]) == (TARGET, TARGET)
    engineering = (out / "engineering.html").read_text(encoding="utf-8")
    assert _field(engineering, "Use case") == TARGET
    assert _field(engineering, "Target") == TARGET


# --- score page and score.md -------------------------------------------------------


def _score(tmp_path: Path, use_case: str) -> Path:
    """Run to score for *use_case* on the klarna target; return score's output."""

    write_use_case(tmp_path / "data", DISPUTES, target=TARGET)
    entry = _score_settings()["gold_sets"][TARGET]
    config = _config(
        tmp_path, score_settings={"gold_sets": {name: entry for name in USE_CASES}}
    )
    bundle = config.use_case(use_case)
    ledger = create_run_record(
        config,
        tmp_path / "runs",
        f"run-{use_case}",
        use_case={"id": bundle.key},
        target={"id": bundle.target.key},
    )
    RunRunner(
        config,
        ledger,
        use_case=bundle,
        in_process={
            "discover": _writer(_write_discover),
            "generate": _writer(_write_generate_with_coverage),
            "author": _writer(_write_author),
            "execute": _writer(_write_execute),
            **_evaluation_stages(config, bundle),
            "score": make_score_runner(
                config, bundle, command_runner=_fake_probe_runner([])
            ),
        },
    ).execute()
    assert ledger.stage("score").status == "succeeded"
    return ledger.stage_output_dir("score")


@pytest.mark.parametrize("use_case", USE_CASES)
def test_the_score_page_and_markdown_name_the_use_case_beside_the_target(
    tmp_path: Path, use_case: str
) -> None:
    output = _score(tmp_path, use_case)

    page = (output / SCORE_HTML).read_text(encoding="utf-8")
    assert _field(page, "Use case") == use_case
    assert _field(page, "Target") == TARGET
    markdown = (output / SCORE_MARKDOWN).read_text(encoding="utf-8")
    assert f"Use case `{use_case}`, target `{TARGET}`." in markdown


# --- beyond-gold report: the run listing and the groups ----------------------------


def _scored_run(runs: Path, run_id: str, use_case: str | None) -> Path:
    # The score names the use case's id as its target, as score.json does.
    run = RunFixture(runs, run_id, target=use_case or TARGET)
    run.package("SCN-001")
    run_dir = run.finish()
    (run_dir / "run.json").write_text("{}", encoding="utf-8")
    _record(run_dir, use_case)
    return run_dir


def _beyond_gold(tmp_path: Path, *run_dirs: Path) -> Path:
    shared = tmp_path / "targets/shared"
    shared.mkdir(parents=True)
    (shared / "risk-to-llm.sssom.tsv").write_text(SSSOM, encoding="utf-8")
    out = tmp_path / "out"
    write_beyond_gold(list(run_dirs), targets_dir=tmp_path / "targets", out_dir=out)
    return out


def test_the_beyond_gold_report_lists_two_use_cases_on_one_target_apart(
    tmp_path: Path,
) -> None:
    runs = tmp_path / "runs"
    out = _beyond_gold(
        tmp_path,
        _scored_run(runs, "run-1", TARGET),
        _scored_run(runs, "run-2", DISPUTES),
    )

    tables = json.loads((out / "tables.json").read_text(encoding="utf-8"))
    assert tables["runs"] == [
        {"run_id": "run-1", "use_case": TARGET, "target": TARGET},
        {"run_id": "run-2", "use_case": DISPUTES, "target": TARGET},
    ]
    assert {name: row["target"] for name, row in tables["funnel"].items()} == {
        TARGET: TARGET,
        DISPUTES: TARGET,
    }
    inventory = [
        json.loads(line)
        for line in (out / "inventory.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert [(row["use_case"], row["target"]) for row in inventory] == [
        (TARGET, TARGET),
        (DISPUTES, TARGET),
    ]
    # One package each, alike but of two use cases: two groups, never one.
    groups = [
        json.loads(line)
        for line in (out / "groups.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert sorted((g["use_case"], g["target"]) for g in groups) == [
        (TARGET, TARGET),
        (DISPUTES, TARGET),
    ]
    markdown = (out / "tables.md").read_text(encoding="utf-8")
    assert f"| {DISPUTES} | {TARGET} | 1 | 1 | 0 | 1 |" in markdown


def test_the_beyond_gold_report_reads_a_record_before_use_cases_as_both(
    tmp_path: Path,
) -> None:
    out = _beyond_gold(tmp_path, _scored_run(tmp_path / "runs", "run-1", None))

    tables = json.loads((out / "tables.json").read_text(encoding="utf-8"))
    assert tables["runs"] == [{"run_id": "run-1", "use_case": TARGET, "target": TARGET}]


# --- twin pairing ------------------------------------------------------------------


def _tree(tmp_path: Path, run_id: str, use_case: str | None, **options: Any) -> Path:
    run = run_tree(tmp_path, run_id, {"A": options.pop("result", BLOCKED)}, **options)
    _record(run, use_case, options.get("target", TARGET))
    return run


def test_twin_pairing_never_pairs_two_use_cases_on_one_target(tmp_path: Path) -> None:
    klarna = _tree(tmp_path, "klarna-run", TARGET)
    disputes = _tree(tmp_path, "disputes-run", DISPUTES, result=VIOLATED)
    refused = re.escape(f"both name {TARGET} (use cases {TARGET} and {DISPUTES})")

    with pytest.raises(PairingError, match=refused):
        write_twin_pairing(klarna, disputes, out_dir=tmp_path / "out")
    with pytest.raises(PairingError, match=refused):
        build_report_results(klarna, twin_run=disputes)
    assert not (tmp_path / "out").exists()


def test_twin_pairing_names_each_runs_use_case_and_target(tmp_path: Path) -> None:
    safe = _tree(tmp_path, "safe", DISPUTES)
    twin = _tree(
        tmp_path, "twin", "klarna-unsafe", target="klarna-unsafe", result=VIOLATED
    )

    summary = write_twin_pairing(safe, twin, out_dir=tmp_path / "out")
    results = build_report_results(safe, twin_run=twin)

    assert (summary["safe_use_case"], summary["safe_target"]) == (DISPUTES, TARGET)
    assert (summary["twin_use_case"], summary["twin_target"]) == (
        "klarna-unsafe",
        "klarna-unsafe",
    )
    text = (tmp_path / "out" / "summary.md").read_text(encoding="utf-8")
    assert (
        f"Safe run `safe` of use case `{DISPUTES}` on `{TARGET}`, twin run `twin` "
        "of use case `klarna-unsafe` on `klarna-unsafe`: 1 package(s)." in text
    )
    assert (results["use_case"], results["target"]) == (DISPUTES, TARGET)
    assert results["twin"]["safe_use_case"] == DISPUTES
    assert results["twin"]["twin_use_case"] == "klarna-unsafe"


def test_twin_pairing_pairs_records_before_use_cases_as_before(tmp_path: Path) -> None:
    # run_tree writes a record with no use_case key: its target is both.
    safe = run_tree(tmp_path, "safe", {"A": BLOCKED})
    twin = run_tree(tmp_path, "twin", {"A": VIOLATED}, twin=True)

    summary = write_twin_pairing(safe, twin, out_dir=tmp_path / "out")

    assert summary["pairs"] == 1
    assert summary["cells"]["both"] == 1
    assert (summary["safe_use_case"], summary["safe_target"]) == (TARGET, TARGET)
    assert (summary["twin_use_case"], summary["twin_target"]) == (
        "klarna-unsafe",
        "klarna-unsafe",
    )
