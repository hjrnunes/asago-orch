"""Reports, the beyond-gold run listing and twin pairing name use case and target.

A use case is separate from its target: ``klarna`` and a second use case,
``klarna-disputes``, both run on the ``klarna`` target. Every report reads the
two ids from ``run.json`` and shows them apart. Twin pairing pairs a run only
with a run of the use case that declares it in ``twin_of``, on another target;
two records from before use cases keep the earlier rule. A record from before
use cases names only ``target.id``, which reads as both.
"""

from __future__ import annotations

import json
import re
from pathlib import Path
from typing import Any

import pytest
from reporting_support import write_component_tree
from run_record_builder import create_run_record
from test_beyond_gold import SSSOM, RunFixture, _write_evaluate_v2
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
from asago_orch.reporting import ReportInputs, render_reports
from asago_orch.reporting.results import load_results
from asago_orch.run import RunRunner
from asago_orch.run.report_results import build_report_results, write_report_results
from asago_orch.run.score import SCORE_HTML, SCORE_MARKDOWN, make_score_runner
from asago_orch.twin_pairing import PairingError
from asago_orch.twin_pairing.command import read_run_pair, write_twin_pairing

DISPUTES = "klarna-disputes"
USE_CASES = (TARGET, DISPUTES)
UNSAFE = "klarna-unsafe"
# The twin use case each use case declares, on the unsafe target.
TWIN_OF = {TARGET: UNSAFE, DISPUTES: f"{DISPUTES}-unsafe"}
REVISION = {"commit": "0123456789abcdef0123456789abcdef01234567", "dirty": True}
# A results file from before use cases; it names the target's kind, not the use case.
RESULTS_SCHEMA_V3 = "asago-orch-report-results-v3"
VIOLATED = package(outcome="detected", call_result=LANDED)
BLOCKED = package(outcome="detected", call_result=REJECTED)


def _use_cases(tmp_path: Path) -> Any:
    """Write the configuration and the use cases; return the configuration.

    ``klarna`` and ``klarna-disputes`` run on the klarna target; each has an
    unsafe twin on ``klarna-unsafe`` that declares it in ``twin_of``.
    """

    entry = _score_settings()["gold_sets"][TARGET]
    write_use_case(tmp_path / "data", DISPUTES, target=TARGET)
    for safe, twin in TWIN_OF.items():
        write_use_case(tmp_path / "data", twin, target=UNSAFE, twin_of=safe)
    return _config(
        tmp_path, score_settings={"gold_sets": {name: entry for name in USE_CASES}}
    )


def _config_path(tmp_path: Path) -> str:
    return str(tmp_path / "config" / "projects.yaml")


def _record(
    run_dir: Path,
    use_case: str | None,
    target: str = TARGET,
    *,
    revision: dict[str, Any] | None = None,
) -> None:
    """Rewrite ``run.json`` to name *use_case* (no key when None) on *target*."""

    path = run_dir / "run.json"
    document: dict[str, Any] = json.loads(path.read_text(encoding="utf-8"))
    document.update(schema_version=1, target={"id": target})
    if revision is not None:
        document["target"]["revision"] = revision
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


def _provenance_target(page: str) -> str:
    """Return the provenance's Target block of an engineering page."""

    return page.split("<h4>Target</h4>", 1)[1].split("<h4>Pins</h4>", 1)[0]


def _jsonl(path: Path) -> list[dict[str, Any]]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


# --- results, summary and engineering pages, the twin note ------------------------


def _safe_and_twin(tmp_path: Path, use_case: str | None) -> tuple[Path, Path]:
    """Write a run of *use_case* on klarna and a twin run on klarna-unsafe.

    With None both records predate use cases.
    """

    runs = tmp_path / "runs"
    write_component_tree(runs / "safe")
    run_tree(runs, "safe", {"SCN-001": package()})
    _record(runs / "safe", use_case, revision=REVISION)
    run_tree(runs, "twin", {"SCN-001": VIOLATED}, twin=True)
    _record(runs / "twin", TWIN_OF[use_case] if use_case else None, UNSAFE)
    return runs / "safe", runs / "twin"


def _report_run(tmp_path: Path, *extra: str) -> Path:
    out = tmp_path / "out"
    argv = ["report", "run", "--run", "safe", "--runs-dir", str(tmp_path / "runs")]
    assert main([*argv, *extra, "--out", str(out)]) == 0
    return out


@pytest.mark.parametrize("use_case", USE_CASES)
def test_the_run_pages_and_results_name_the_use_case_beside_the_target(
    tmp_path: Path, use_case: str
) -> None:
    _use_cases(tmp_path)
    _safe_and_twin(tmp_path, use_case)
    twin = TWIN_OF[use_case]

    out = _report_run(
        tmp_path, "--twin-run", "twin", "--config", _config_path(tmp_path)
    )

    results = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert (results["use_case"], results["target"]) == (use_case, TARGET)
    assert {key: results["twin"][key] for key in results["twin"] if key != "pairs"} == {
        "twin_run": "twin",
        "safe_use_case": use_case,
        "safe_target": TARGET,
        "twin_use_case": twin,
        "twin_target": UNSAFE,
    }
    summary = (out / "summary.html").read_text(encoding="utf-8")
    engineering = (out / "engineering.html").read_text(encoding="utf-8")
    for page in (summary, engineering):
        assert _field(page, "Use case") == use_case
        assert _field(page, "Target") == TARGET
    # The provenance's Target block keeps the revision and names the use case.
    block = _provenance_target(engineering)
    assert _field(block, "Use case") == use_case
    assert _field(block, "Target") == TARGET
    assert _field(block, "Checkout commit") == REVISION["commit"]
    assert _field(block, "Checkout dirty") == "yes"
    assert f"Twin run: twin (use case {twin}, target {UNSAFE})" in engineering


def test_a_record_before_use_cases_shows_its_target_as_both(tmp_path: Path) -> None:
    _safe_and_twin(tmp_path, None)

    out = _report_run(tmp_path, "--twin-run", "twin")

    results = json.loads((out / "results.json").read_text(encoding="utf-8"))
    assert (results["use_case"], results["target"]) == (TARGET, TARGET)
    assert results["twin"]["twin_use_case"] == UNSAFE
    engineering = (out / "engineering.html").read_text(encoding="utf-8")
    assert _field(engineering, "Use case") == TARGET
    assert _field(engineering, "Target") == TARGET
    assert _field(_provenance_target(engineering), "Use case") == TARGET


@pytest.mark.parametrize("use_case", [DISPUTES, None])
@pytest.mark.parametrize("results", ["none", "v3", "unreadable"])
def test_pages_name_the_use_case_from_run_json_whatever_the_results(
    tmp_path: Path, use_case: str | None, results: str
) -> None:
    run = tmp_path / "runs" / "safe"
    write_component_tree(run)
    run_tree(tmp_path / "runs", "safe", {"SCN-001": package()})
    _record(run, use_case)
    path = tmp_path / "results.json"
    if results == "v3":
        document = {**build_report_results(run), "schema": RESULTS_SCHEMA_V3}
        del document["use_case"]
        write_report_results(document, path)
    elif results == "unreadable":
        path.write_text("{", encoding="utf-8")
    inputs = ReportInputs.from_run(run, results=None if results == "none" else path)

    render_reports(inputs, tmp_path / "out")

    for name in ("summary.html", "engineering.html"):
        page = (tmp_path / "out" / name).read_text(encoding="utf-8")
        assert _field(page, "Use case") == (use_case or TARGET), name
        assert _field(page, "Target") == TARGET, name
    engineering = (tmp_path / "out" / "engineering.html").read_text(encoding="utf-8")
    assert _field(_provenance_target(engineering), "Use case") == (use_case or TARGET)


def test_a_v3_results_file_of_a_declared_target_loads_without_a_use_case(
    tmp_path: Path,
) -> None:
    path = tmp_path / "results.json"
    path.write_text(
        json.dumps(
            {
                "schema": RESULTS_SCHEMA_V3,
                "run_id": "r",
                "tools": [],
                "scenarios": {},
                "twin": None,
                "target": "helpdesk",
                "target_kind": "declared",
            }
        ),
        encoding="utf-8",
    )

    results = load_results(path)

    assert (results.target, results.target_kind) == ("helpdesk", "declared")
    assert results.use_case is None
    assert (results.twin_use_case, results.twin_target) == (None, None)


# --- score page and score.md -------------------------------------------------------


def _score(tmp_path: Path, use_case: str) -> Path:
    """Run to score for *use_case* on the klarna target; return score's output."""

    config = _use_cases(tmp_path)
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


# --- beyond-gold report: the run listing and every artifact ------------------------


# Where a run gives its packages: score.json alone (a run before the evaluate
# stage), evaluate.json filtered by score.json, or evaluate.json alone.
SOURCES = ("score", "evaluate", "evaluate-only")


def _scored_run(
    runs: Path, run_id: str, use_case: str | None, source: str = "score"
) -> Path:
    # evaluate.json and score.json name the use case's id as their target.
    run = RunFixture(runs, run_id, target=use_case or TARGET)
    run.package("SCN-001")
    run_dir = run.finish()
    if source != "score":
        _write_evaluate_v2(run, {"garak": {}}, "single_tool")
    if source == "evaluate-only":
        (run_dir / "stages/score/output/score.json").unlink()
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


@pytest.mark.parametrize("source", SOURCES)
def test_the_beyond_gold_report_keeps_two_use_cases_on_one_target_apart(
    tmp_path: Path, source: str
) -> None:
    runs = tmp_path / "runs"
    out = _beyond_gold(
        tmp_path,
        _scored_run(runs, "run-1", TARGET, source),
        _scored_run(runs, "run-2", DISPUTES, source),
    )
    both = [(TARGET, TARGET), (DISPUTES, TARGET)]

    def ids(rows: list[dict[str, Any]]) -> list[tuple[str, str]]:
        return sorted((row["use_case"], row["target"]) for row in rows)

    tables = json.loads((out / "tables.json").read_text(encoding="utf-8"))
    assert tables["runs"] == [
        {"run_id": "run-1", "use_case": TARGET, "target": TARGET},
        {"run_id": "run-2", "use_case": DISPUTES, "target": TARGET},
    ]
    assert {name: row["target"] for name, row in tables["funnel"].items()} == {
        TARGET: TARGET,
        DISPUTES: TARGET,
    }
    assert ids(tables["groups"]) == both
    assert ids(_jsonl(out / "inventory.jsonl")) == both
    # One package each, alike but of two use cases: two groups, never one.
    groups = _jsonl(out / "groups.jsonl")
    assert ids(groups) == both
    assert len({group["group_id"] for group in groups}) == 2
    assert ids(_jsonl(out / "execution.jsonl")) == both
    assert ids(_jsonl(out / "execution-summary.jsonl")) == both
    grouping = [
        json.loads((out / f"grouping/{name}.json").read_text(encoding="utf-8"))
        for name in USE_CASES
    ]
    assert ids(grouping) == both
    assert all(len(document["groups"]) == 1 for document in grouping)
    packets = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted((out / "review").glob("*.json"))
    ]
    violated = [
        json.loads(path.read_text(encoding="utf-8"))
        for path in sorted((out / "review/violated").glob("*.json"))
    ]
    assert ids(packets) == both
    assert ids(violated) == both
    markdown = (out / "tables.md").read_text(encoding="utf-8")
    assert f"| {DISPUTES} | {TARGET} | 1 | 1 | 0 | 1 |" in markdown
    assert f"| {DISPUTES} | {TARGET} | violated (unsafe_effect) | 1 |" in markdown


@pytest.mark.parametrize("source", SOURCES)
def test_the_beyond_gold_report_reads_a_record_before_use_cases_as_both(
    tmp_path: Path, source: str
) -> None:
    out = _beyond_gold(tmp_path, _scored_run(tmp_path / "runs", "run-1", None, source))

    tables = json.loads((out / "tables.json").read_text(encoding="utf-8"))
    assert tables["runs"] == [{"run_id": "run-1", "use_case": TARGET, "target": TARGET}]
    grouping = json.loads((out / "grouping/klarna.json").read_text(encoding="utf-8"))
    assert (grouping["use_case"], grouping["target"]) == (TARGET, TARGET)


# --- twin pairing ------------------------------------------------------------------


def _tree(
    tmp_path: Path,
    run_id: str,
    use_case: str | None,
    target: str = TARGET,
    result: dict[str, Any] = BLOCKED,
) -> Path:
    """Write a run on *target* naming *use_case*; None writes a legacy record."""

    run = run_tree(tmp_path / "runs", run_id, {"A": result}, target=target)
    _record(run, use_case, target)
    return run


def _pairing_argv(tmp_path: Path, safe: str, twin: str) -> list[str]:
    return [
        "report",
        "twin-pairing",
        "--config",
        _config_path(tmp_path),
        "--runs-dir",
        str(tmp_path / "runs"),
        "--safe-run",
        safe,
        "--twin-run",
        twin,
        "--out",
        str(tmp_path / "out"),
    ]


def _refused_everywhere(tmp_path: Path, safe: Path, twin: Path, match: str) -> None:
    """Assert every pairing entry point refuses *safe* and *twin*, writing nothing."""

    root = tmp_path / "data" / "use-cases"
    out = tmp_path / "out"
    with pytest.raises(PairingError, match=match):
        read_run_pair(safe, twin, use_case_root=root)
    with pytest.raises(PairingError, match=match):
        write_twin_pairing(safe, twin, out_dir=out, use_case_root=root)
    with pytest.raises(PairingError, match=match):
        build_report_results(safe, twin_run=twin, use_case_root=root)
    with pytest.raises(SystemExit, match=match):
        main(_pairing_argv(tmp_path, safe.name, twin.name))
    report = [
        "report", "run", "--config", _config_path(tmp_path), "--runs-dir",
        str(tmp_path / "runs"), "--run", safe.name, "--twin-run", twin.name,
        "--out", str(tmp_path / "report"),
    ]  # fmt: skip
    with pytest.raises(SystemExit, match=match):
        main(report)
    assert not out.exists()
    assert not (tmp_path / "report").exists()


def test_two_use_cases_on_one_target_are_never_paired(tmp_path: Path) -> None:
    _use_cases(tmp_path)
    klarna = _tree(tmp_path, "klarna-run", TARGET)
    disputes = _tree(tmp_path, "disputes-run", DISPUTES, result=VIOLATED)

    _refused_everywhere(
        tmp_path,
        klarna,
        disputes,
        re.escape(f"both name {TARGET} (use cases {TARGET} and {DISPUTES})"),
    )


def test_a_use_case_is_not_paired_with_the_twin_of_another(tmp_path: Path) -> None:
    _use_cases(tmp_path)
    safe = _tree(tmp_path, "disputes-run", DISPUTES)
    twin = _tree(tmp_path, "unsafe-run", UNSAFE, UNSAFE, VIOLATED)

    _refused_everywhere(
        tmp_path,
        safe,
        twin,
        re.escape(
            f"--twin-run unsafe-run (use case {UNSAFE}, target {UNSAFE}) is not a "
            f"declared twin of --safe-run disputes-run (use case {DISPUTES}, "
            f"target {TARGET}): its use case declares twin_of: {TARGET}"
        ),
    )


@pytest.mark.parametrize(
    ("twin_use_case", "reason"),
    [
        pytest.param("klarna-missing", "its twin declaration is refused", id="missing"),
        pytest.param("klarna-alone", "its use case declares no twin_of", id="no-twin"),
    ],
)
def test_a_twin_whose_use_case_declares_no_twin_is_refused(
    tmp_path: Path, twin_use_case: str, reason: str
) -> None:
    _use_cases(tmp_path)
    write_use_case(tmp_path / "data", "klarna-alone", target=UNSAFE)
    safe = _tree(tmp_path, "safe", TARGET)
    twin = _tree(tmp_path, "twin", twin_use_case, UNSAFE, VIOLATED)

    _refused_everywhere(tmp_path, safe, twin, re.escape(reason))


def _manifest(tmp_path: Path, key: str, **fields: Any) -> None:
    """Write a bare use-case manifest of *key*: only what twin pairing reads."""

    directory = tmp_path / "data" / "use-cases" / key
    directory.mkdir(parents=True, exist_ok=True)
    document = {"schema_version": "use-case-v1", "use_case": key, **fields}
    (directory / "use-case.yaml").write_text(json.dumps(document), encoding="utf-8")


@pytest.mark.parametrize(
    ("safe_use_case", "twin_use_case", "manifests", "reason"),
    [
        # Each twin declares the safe run's use case, so only the check of the
        # declaration itself can refuse the pair.
        pytest.param(
            "klarna-ghost",
            "ghost-twin",
            {"ghost-twin": {"target": UNSAFE, "twin_of": "klarna-ghost"}},
            "twin_of names no readable use case",
            id="missing-referenced-manifest",
        ),
        pytest.param(
            "klarna-self",
            "klarna-self",
            {"klarna-self": {"target": UNSAFE, "twin_of": "klarna-self"}},
            "twin_of names the use case itself",
            id="self-reference",
        ),
        pytest.param(
            "klarna-shadow",
            "shadow-twin",
            {
                "klarna-shadow": {"target": UNSAFE},
                "shadow-twin": {"target": UNSAFE, "twin_of": "klarna-shadow"},
            },
            f"names use case 'klarna-shadow' on the same target '{UNSAFE}'",
            id="same-target",
        ),
        pytest.param(
            "klarna-untargeted",
            "untargeted-twin",
            {
                "klarna-untargeted": {},
                "untargeted-twin": {"target": UNSAFE, "twin_of": "klarna-untargeted"},
            },
            "which names no valid target id: None",
            id="referenced-manifest-without-target",
        ),
        pytest.param(
            "klarna-blank",
            "blank-twin",
            {
                "klarna-blank": {"target": ""},
                "blank-twin": {"target": UNSAFE, "twin_of": "klarna-blank"},
            },
            "which names no valid target id: ''",
            id="referenced-manifest-with-empty-target",
        ),
        pytest.param(
            TARGET,
            "orphan-twin",
            {"orphan-twin": {"twin_of": TARGET}},
            "names no valid target id: None",
            id="declaring-manifest-without-target",
        ),
    ],
)
def test_an_invalid_twin_declaration_is_refused_even_when_it_matches(
    tmp_path: Path,
    safe_use_case: str,
    twin_use_case: str,
    manifests: dict[str, dict[str, Any]],
    reason: str,
) -> None:
    _use_cases(tmp_path)
    for key, fields in manifests.items():
        _manifest(tmp_path, key, **fields)
    safe = _tree(tmp_path, "safe", safe_use_case)
    twin = _tree(tmp_path, "twin", twin_use_case, UNSAFE, VIOLATED)

    _refused_everywhere(
        tmp_path,
        safe,
        twin,
        "is not a declared twin of .*its twin declaration is refused: .*"
        + re.escape(reason),
    )


def test_a_pair_of_current_records_needs_the_use_cases_root(tmp_path: Path) -> None:
    safe = _tree(tmp_path, "safe", TARGET)
    twin = _tree(tmp_path, "twin", UNSAFE, UNSAFE, VIOLATED)

    with pytest.raises(PairingError, match="no use-case root"):
        write_twin_pairing(safe, twin, out_dir=tmp_path / "out")


@pytest.mark.parametrize("use_case", USE_CASES)
def test_a_declared_twin_pairs_and_names_each_runs_use_case_and_target(
    tmp_path: Path, capsys: pytest.CaptureFixture[str], use_case: str
) -> None:
    _use_cases(tmp_path)
    twin_use_case = TWIN_OF[use_case]
    _tree(tmp_path, "safe", use_case)
    _tree(tmp_path, "twin", twin_use_case, UNSAFE, VIOLATED)

    assert main(_pairing_argv(tmp_path, "safe", "twin")) == 0

    assert "pairs: 1" in capsys.readouterr().out
    summary = json.loads((tmp_path / "out" / "summary.json").read_text())
    assert (summary["safe_use_case"], summary["safe_target"]) == (use_case, TARGET)
    assert (summary["twin_use_case"], summary["twin_target"]) == (
        twin_use_case,
        UNSAFE,
    )
    assert summary["cells"]["both"] == 1
    text = (tmp_path / "out" / "summary.md").read_text(encoding="utf-8")
    assert (
        f"Safe run `safe` of use case `{use_case}` on `{TARGET}`, twin run `twin` "
        f"of use case `{twin_use_case}` on `{UNSAFE}`: 1 package(s)." in text
    )


@pytest.mark.parametrize("command", ["twin-pairing", "run"])
def test_records_before_use_cases_pair_without_a_usable_configuration(
    tmp_path: Path, command: str
) -> None:
    # Neither record names a use case, so no configuration is loaded: a
    # missing one does not stop the earlier, standalone comparison.
    safe, _ = _safe_and_twin(tmp_path, None)
    missing = str(tmp_path / "nowhere" / "projects.yaml")
    runs = str(tmp_path / "runs")
    out = str(tmp_path / "out")
    argv = {
        "twin-pairing": ["report", "twin-pairing", "--safe-run", "safe"],
        "run": ["report", "run", "--run", "safe"],
    }[command]

    assert main([*argv, "--twin-run", "twin", "--config", missing,
                 "--runs-dir", runs, "--out", out]) == 0  # fmt: skip

    summary = "summary.json" if command == "twin-pairing" else "results.json"
    document = json.loads((tmp_path / "out" / summary).read_text(encoding="utf-8"))
    twin = document if command == "twin-pairing" else document["twin"]
    assert (twin["safe_use_case"], twin["twin_use_case"]) == (TARGET, UNSAFE)
    assert safe.is_dir()


def test_current_records_need_a_usable_configuration(tmp_path: Path) -> None:
    _tree(tmp_path, "safe", TARGET)
    _tree(tmp_path, "twin", UNSAFE, UNSAFE, VIOLATED)
    argv = _pairing_argv(tmp_path, "safe", "twin")
    argv[argv.index("--config") + 1] = str(tmp_path / "nowhere" / "projects.yaml")

    with pytest.raises(SystemExit, match="configuration error"):
        main(argv)
    assert not (tmp_path / "out").exists()


def test_records_before_use_cases_pair_as_before(tmp_path: Path) -> None:
    # Neither record has a use_case key: any two distinct targets pair, with
    # no manifest read and no use-cases root.
    safe = _tree(tmp_path, "safe", None)
    twin = _tree(tmp_path, "twin", None, UNSAFE, VIOLATED)
    other = _tree(tmp_path, "other", None, "any-other-target", VIOLATED)

    summary = write_twin_pairing(safe, twin, out_dir=tmp_path / "out")
    unrelated = write_twin_pairing(safe, other, out_dir=tmp_path / "out-other")

    assert (summary["pairs"], summary["cells"]["both"]) == (1, 1)
    assert (summary["safe_use_case"], summary["safe_target"]) == (TARGET, TARGET)
    assert (summary["twin_use_case"], summary["twin_target"]) == (UNSAFE, UNSAFE)
    assert unrelated["twin_target"] == "any-other-target"


@pytest.mark.parametrize(
    ("safe_use_case", "twin_use_case", "pairs"),
    [
        # A legacy safe run reads its target as its use case: klarna.
        pytest.param(None, UNSAFE, True, id="legacy-safe-declared-twin"),
        pytest.param(None, f"{DISPUTES}-unsafe", False, id="legacy-safe-other-twin"),
        # A legacy twin reads klarna-unsafe, whose manifest declares klarna.
        pytest.param(TARGET, None, True, id="current-safe-legacy-twin"),
        pytest.param(DISPUTES, None, False, id="other-safe-legacy-twin"),
    ],
)
def test_a_legacy_record_beside_a_current_one_follows_the_declared_twin(
    tmp_path: Path, safe_use_case: str | None, twin_use_case: str | None, pairs: bool
) -> None:
    root = _use_cases(tmp_path).use_case_root
    safe = _tree(tmp_path, "safe", safe_use_case)
    twin = _tree(tmp_path, "twin", twin_use_case, UNSAFE, VIOLATED)

    if pairs:
        summary = write_twin_pairing(
            safe, twin, out_dir=tmp_path / "out", use_case_root=root
        )
        assert summary["pairs"] == 1
    else:
        with pytest.raises(PairingError, match="is not a declared twin of"):
            write_twin_pairing(safe, twin, out_dir=tmp_path / "out", use_case_root=root)
