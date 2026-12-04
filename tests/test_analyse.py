"""Tests for the analyse stage: discover -> analyse -> generate, offline.

The analysis tool and the producer are small scripts that record their command
lines and answer from a behaviour file, so no model, target or checkout runs.
"""

from __future__ import annotations

import json
import stat
import sys
from pathlib import Path
from typing import Any

import pytest
import yaml
from config_keys import CONFIG_KEYS
from run_record_builder import create_run_record
from use_case_fixtures import write_use_case_with_target

from asago_orch import analysis_check
from asago_orch.config import ConfigError, load_config
from asago_orch.run import RunRunner
from asago_orch.run.analyse import make_analyse_runner, parse_overrides

REPO_ROOT = Path(__file__).resolve().parents[1]

FAKE_STPA = """#!{python}
import json, sys
from pathlib import Path

here = Path(__file__).parent
behaviour = json.loads((here / "stpa-behaviour.json").read_text())
with (here / "stpa-calls.jsonl").open("a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
if sys.argv[1] == "analyse":
    if behaviour.get("analyse_exit"):
        sys.exit(behaviour["analyse_exit"])
    out = Path(sys.argv[sys.argv.index("--out") + 1])
    adequacy = behaviour.get("adequacy", "adequate")
    document = {{
        "run": {{"adequacy": adequacy, "status": "closed"}},
        "handoff": {{
            "status": behaviour.get("handoff", "complete"),
            "agent_testable_scenarios": ["LS-1"],
            "ineligible": behaviour.get("ineligible", []),
        }},
    }}
    if not behaviour.get("no_bundle"):
        (out / "analysis.json").write_text(json.dumps(document))
        (out / "report.md").write_text("report")
elif sys.argv[1] == "validate":
    issues = behaviour.get("issues", [])
    print(json.dumps(issues))
    sys.exit(1 if issues else 0)
"""

FAKE_PRODUCER = """#!{python}
import json, sys
from pathlib import Path

here = Path(__file__).parent
behaviour = json.loads((here / "producer-behaviour.json").read_text())
with (here / "producer-calls.jsonl").open("a") as calls:
    calls.write(json.dumps(sys.argv[1:]) + "\\n")
out = Path(sys.argv[sys.argv.index("--output-dir") + 1])
statuses = ["realised", "deferred", "deferred"]
ledger = {{"entries": [{{"status": status}} for status in statuses]}}
(out / "test-work-ledger.json").write_text(json.dumps(ledger))
sys.exit(behaviour.get("exit", 0))
"""


class Pipeline:
    def __init__(self, root: Path, config_path: Path) -> None:
        self.root = root
        self.bin = root / "bin"
        self.config_path = config_path

    def stpa(self, **behaviour: Any) -> None:
        (self.bin / "stpa-behaviour.json").write_text(json.dumps(behaviour))

    def producer(self, **behaviour: Any) -> None:
        (self.bin / "producer-behaviour.json").write_text(json.dumps(behaviour))

    def calls(self, name: str) -> list[list[str]]:
        path = self.bin / f"{name}-calls.jsonl"
        if not path.is_file():
            return []
        return [json.loads(line) for line in path.read_text().splitlines()]

    def settings(self, **settings: Any) -> None:
        document = yaml.safe_load(self.config_path.read_text(encoding="utf-8"))
        for stage in document["stages"]:
            if stage["id"] == "analyse":
                stage["settings"].update(settings)
        self.config_path.write_text(yaml.safe_dump(document), encoding="utf-8")

    def run(self, *, extra: list[str] | None = None, to_stage: str = "generate"):
        config = load_config(self.config_path)
        use_case = config.use_case("demo")
        run = create_run_record(
            config,
            self.root / "runs",
            run_id=f"run-{len(list(self.root.glob('runs/*')))}",
        )
        runner = RunRunner(
            config,
            run,
            in_process={
                "analyse": make_analyse_runner(config, use_case, extra_argv=extra or ())
            },
            extra_argv={"analyse": extra or []},
            use_case=use_case,
        )
        return runner.execute(to_stage=to_stage), run


@pytest.fixture
def pipeline(tmp_path: Path) -> Pipeline:
    root = tmp_path
    bin_dir = root / "bin"
    bin_dir.mkdir()
    for name, template in (
        ("asago-stpa", FAKE_STPA),
        ("asago-scenario-generator", FAKE_PRODUCER),
    ):
        script = bin_dir / name
        script.write_text(template.format(python=sys.executable), encoding="utf-8")
        script.chmod(script.stat().st_mode | stat.S_IXUSR)
    python = sys.executable
    repo = root / "repo"
    (repo / "config").mkdir(parents=True)
    (repo / "config" / "model-profiles.yaml").write_text("{}\n", encoding="utf-8")
    repositories = {
        key: {
            "package": key,
            "path": str(repo),
            "interpreter": str(bin_dir / "python"),
        }
        for key in ("orch", "producer", "consumer", "target", "stpa")
    }
    write_use_case_with_target(root / "data", "demo")
    document = {
        "version": 1,
        "python_floor": ">=3.11",
        **CONFIG_KEYS,
        "gold_dir": "data/gold",
        "targets": {"root": "data/targets"},
        "repositories": repositories,
        "stages": [
            {
                "id": "discover",
                "owner": "producer",
                "mode": "subprocess",
                "argv": [
                    python,
                    "-c",
                    "from pathlib import Path; "
                    "Path(r'{output_dir}/runtime-context.json').write_text('{}')",
                ],
            },
            {
                "id": "analyse",
                "owner": "stpa",
                "mode": "in_process",
                "reads": ["discover"],
                "target_inputs": ["use_case", "risk_extraction"],
                "settings": {"profile": "gemma4-oc"},
            },
            {
                "id": "generate",
                "owner": "producer",
                "mode": "subprocess",
                "reads": ["discover", "analyse"],
                "exit_kinds": {
                    2: "analysis_schema_invalid",
                    3: "analysis_refused",
                    4: "nothing_to_realise",
                },
                "output_records": ["test-work-ledger.json"],
                "argv": [
                    "{bin:producer}/asago-scenario-generator",
                    "generate",
                    "--output-dir",
                    "{output_dir}",
                    "--analysis",
                    "{input:analyse}/analysis.json",
                ],
            },
        ],
    }
    path = root / "config" / "projects.yaml"
    path.parent.mkdir()
    path.write_text(yaml.safe_dump(document), encoding="utf-8")
    harness = Pipeline(root, path)
    harness.stpa()
    harness.producer()
    return harness


def _flag(argv: list[str], flag: str) -> str:
    return argv[argv.index(flag) + 1]


def test_the_shipped_pipeline_runs_analyse_between_discover_and_generate() -> None:
    config = load_config(REPO_ROOT / "config" / "projects.yaml")
    ids = [stage.id for stage in config.stages]

    assert ids[:3] == ["discover", "analyse", "generate"]
    generate = config.stage("generate")
    assert generate.reads == ("discover", "analyse")
    assert "--analysis" in generate.argv
    for legacy in (
        "--use-case",
        "--risk-extraction",
        "--sssom",
        "--qualification-facts",
        "--loss-analysis",
        "--stpa-analysis",
    ):
        assert legacy not in generate.argv
    assert generate.exit_kinds == {
        2: "analysis_schema_invalid",
        3: "analysis_refused",
        4: "nothing_to_realise",
    }
    assert generate.output_records == ("test-work-ledger.json",)


def test_an_adequate_analysis_runs_analyse_validate_then_generate(
    pipeline: Pipeline,
) -> None:
    result, run = pipeline.run()

    assert result.succeeded == ("discover", "analyse", "generate")
    analyse_calls = [call[0] for call in pipeline.calls("stpa")]
    assert analyse_calls == ["analyse", "validate"]
    analysis = run.stage_output_dir("analyse") / "analysis.json"
    validate = pipeline.calls("stpa")[1]
    assert validate == ["validate", str(analysis.resolve())]
    (generate,) = pipeline.calls("producer")
    assert _flag(generate, "--analysis") == str(analysis.resolve())
    assert "--use-case" not in generate
    outcome = json.loads(
        (run.stage_output_dir("analyse") / "analysis-outcome.json").read_text()
    )
    assert outcome["adequacy"] == "adequate"
    assert outcome["handoff_status"] == "complete"
    assert set(outcome["inputs"]) == {"use_case", "risks", "tools"}
    stage = run.stage("analyse")
    assert [record["name"] for record in stage.subprocesses] == ["analyse", "validate"]


def test_analysis_inputs_are_prepared_with_the_tools_and_their_completeness(
    pipeline: Pipeline,
) -> None:
    _, run = pipeline.run()

    analyse = pipeline.calls("stpa")[0]
    inputs = run.stage_output_dir("analyse") / "inputs"
    assert _flag(analyse, "--use-case") == str((inputs / "use-case.txt").resolve())
    assert _flag(analyse, "--risks") == str((inputs / "risks.json").resolve())
    assert _flag(analyse, "--tools") == str((inputs / "tools.json").resolve())
    assert _flag(analyse, "--tools-completeness") == "complete"
    names = [
        tool["name"]
        for tool in json.loads((inputs / "tools.json").read_text())["tools"]
    ]
    assert names == ["get_item", "set_item"]
    assert (inputs / "use-case.txt").read_text().startswith("demo ")


@pytest.mark.parametrize("completeness", ["partial", "none"])
def test_tools_completeness_is_forwarded_or_the_tools_are_left_out(
    pipeline: Pipeline, completeness: str
) -> None:
    pipeline.settings(tools_completeness=completeness)

    result, run = pipeline.run()

    assert "analyse" in result.succeeded
    analyse = pipeline.calls("stpa")[0]
    if completeness == "none":
        assert "--tools" not in analyse
        assert "--tools-completeness" not in analyse
        assert not (run.stage_output_dir("analyse") / "inputs" / "tools.json").exists()
    else:
        assert _flag(analyse, "--tools-completeness") == "partial"


def test_a_bad_tools_completeness_is_a_config_failure(pipeline: Pipeline) -> None:
    pipeline.settings(tools_completeness="all")

    result, run = pipeline.run()

    stage = run.stage("analyse")
    assert (stage.status, stage.failure["kind"]) == ("blocked", "config"), stage.failure
    assert result.blocked == ("analyse",)
    assert pipeline.calls("producer") == []


def test_approved_profiles_file_and_budgets_are_forwarded_to_a_live_run(
    pipeline: Pipeline, tmp_path: Path
) -> None:
    approved = tmp_path / "approved.toml"
    approved.write_text("", encoding="utf-8")
    pipeline.settings(
        approved_profiles_file=str(approved),
        max_requests=40,
        max_tokens=1000,
        concurrency=2,
    )

    pipeline.run()

    analyse = pipeline.calls("stpa")[0]
    assert _flag(analyse, "--approved-profiles") == str(approved)
    assert _flag(analyse, "--profile") == "gemma4-oc"
    assert _flag(analyse, "--max-requests") == "40"
    assert _flag(analyse, "--max-tokens") == "1000"
    assert _flag(analyse, "--concurrency") == "2"
    assert "--replay" not in analyse


def test_a_replay_run_names_no_profile(pipeline: Pipeline, tmp_path: Path) -> None:
    replay = tmp_path / "recording.jsonl"
    replay.write_text("", encoding="utf-8")
    pipeline.settings(replay=str(replay))

    pipeline.run()

    analyse = pipeline.calls("stpa")[0]
    assert _flag(analyse, "--replay") == str(replay)
    assert "--profile" not in analyse
    assert "--approved-profiles" not in analyse


def test_stage_arguments_override_the_settings(pipeline: Pipeline) -> None:
    pipeline.run(extra=["--profile", "luna", "--max-requests", "7"])

    analyse = pipeline.calls("stpa")[0]
    assert _flag(analyse, "--profile") == "luna"
    assert _flag(analyse, "--max-requests") == "7"


def test_unknown_stage_arguments_are_refused() -> None:
    with pytest.raises(ConfigError, match="unsupported analyse stage argument"):
        parse_overrides(["--frobnicate", "1"])
    with pytest.raises(ConfigError, match="requires a value"):
        parse_overrides(["--profile"])


@pytest.mark.parametrize(
    "adequacy",
    [
        "no_system_under_test",
        "no_actions_under_test",
        "process_model_missing",
        "no_scenarios",
    ],
)
def test_an_inadequate_analysis_stops_the_run_before_generate(
    pipeline: Pipeline, adequacy: str
) -> None:
    pipeline.stpa(adequacy=adequacy)

    result, run = pipeline.run()

    stage = run.stage("analyse")
    assert stage.status == "blocked"
    assert result.blocked == ("analyse",)
    assert result.failed == ()
    assert stage.failure["kind"] == "analysis_inadequate"
    assert stage.failure["adequacy"] == adequacy
    assert stage.failure["handoff_status"] == "complete"
    assert adequacy in stage.failure["detail"]
    assert run.stage("generate").status == "not_attempted"
    assert pipeline.calls("producer") == []
    assert (run.stage_output_dir("analyse") / "analysis-outcome.json").is_file()


def test_a_blocked_handoff_stops_the_run_before_generate(pipeline: Pipeline) -> None:
    pipeline.stpa(
        handoff="blocked", ineligible=[{"id": "LS-1", "kind": "loss_scenario"}]
    )

    result, run = pipeline.run()

    stage = run.stage("analyse")
    assert stage.status == "blocked"
    assert stage.failure["kind"] == "analysis_blocked"
    assert stage.failure["handoff_status"] == "blocked"
    assert stage.failure["adequacy"] == "adequate"
    assert stage.failure["ineligible"] == [{"id": "LS-1", "kind": "loss_scenario"}]
    assert run.stage("generate").status == "not_attempted"
    assert pipeline.calls("producer") == []
    assert result.blocked == ("analyse",)


def test_a_partial_handoff_is_not_a_stop(pipeline: Pipeline) -> None:
    pipeline.stpa(handoff="partial")

    result, _ = pipeline.run()

    assert result.succeeded == ("discover", "analyse", "generate")


def test_an_invalid_bundle_fails_the_stage_and_keeps_the_issues(
    pipeline: Pipeline,
) -> None:
    pipeline.stpa(issues=[{"path": "/run", "message": "bad"}])

    result, run = pipeline.run()

    stage = run.stage("analyse")
    assert stage.status == "failed"
    assert stage.failure["kind"] == "analysis_invalid"
    assert stage.failure["issues"] == [{"path": "/run", "message": "bad"}]
    assert pipeline.calls("producer") == []
    assert result.failed == ("analyse",)


@pytest.mark.parametrize("code", [1, 2])
def test_a_failing_analyse_command_is_a_failure_with_its_exit_code(
    pipeline: Pipeline, code: int
) -> None:
    pipeline.stpa(analyse_exit=code)

    _, run = pipeline.run()

    stage = run.stage("analyse")
    assert stage.status == "failed"
    assert stage.failure["kind"] == "exit_code"
    assert stage.failure["exit_code"] == code
    assert [call[0] for call in pipeline.calls("stpa")] == ["analyse"]


def test_analyse_without_a_bundle_fails_instead_of_validating_nothing(
    pipeline: Pipeline,
) -> None:
    pipeline.stpa(no_bundle=True)

    _, run = pipeline.run()

    assert run.stage("analyse").failure["kind"] == "analysis_missing"
    assert [call[0] for call in pipeline.calls("stpa")] == ["analyse"]


@pytest.mark.parametrize(
    ("code", "status", "kind"),
    [
        (0, "succeeded", None),
        (2, "failed", "analysis_schema_invalid"),
        (3, "blocked", "analysis_refused"),
        (4, "blocked", "nothing_to_realise"),
    ],
)
def test_the_producers_typed_exit_codes_are_domain_outcomes(
    pipeline: Pipeline, code: int, status: str, kind: str | None
) -> None:
    pipeline.producer(exit=code)

    _, run = pipeline.run()

    stage = run.stage("generate")
    assert stage.status == status
    assert run.stage("analyse").status == "succeeded"
    ledger = {
        "file": "test-work-ledger.json",
        "entry_statuses": {"deferred": 2, "realised": 1},
    }
    (record,) = stage.subprocesses
    assert {key: record["output_records"][0][key] for key in ledger} == ledger
    assert len(record["output_records"][0]["sha256"]) == 64
    if kind is None:
        assert stage.failure is None
    else:
        assert stage.failure["kind"] == kind
        assert stage.failure["exit_code"] == code
        assert stage.failure["output_records"][0]["file"] == "test-work-ledger.json"


def test_an_untyped_producer_exit_stays_a_plain_failure(pipeline: Pipeline) -> None:
    pipeline.producer(exit=1)

    _, run = pipeline.run()

    stage = run.stage("generate")
    assert stage.status == "failed"
    assert stage.failure["kind"] == "exit_code"


def test_the_plan_names_both_analysis_commands(pipeline: Pipeline) -> None:
    config = load_config(pipeline.config_path)
    run = create_run_record(config, pipeline.root / "runs", run_id="planned")
    runner = RunRunner(
        config,
        run,
        in_process={"analyse": make_analyse_runner(config, config.use_case("demo"))},
        use_case=config.use_case("demo"),
    )

    planned = {outcome.stage_id: outcome for outcome in runner.plan()}

    analyse, validate = planned["analyse"].argv
    assert " analyse " in analyse
    assert " validate " in validate
    assert planned["analyse"].status == "not_attempted"


def test_the_inputs_are_pinned_by_digest_in_the_outcome(pipeline: Pipeline) -> None:
    _, run = pipeline.run()

    outcome = json.loads(
        (run.stage_output_dir("analyse") / "analysis-outcome.json").read_text()
    )
    for entry in outcome["inputs"].values():
        path = run.stage_output_dir("analyse") / entry["path"]
        assert len(entry["sha256"]) == 64
        assert path.is_file()


# Doctor checks


def _schema(root: Path, relative: Path, text: str) -> None:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def test_doctor_accepts_identical_schema_copies(tmp_path: Path) -> None:
    for name in ("stpa", "producer"):
        relative = (
            analysis_check.STPA_SCHEMA
            if name == "stpa"
            else analysis_check.PRODUCER_SCHEMA
        )
        _schema(tmp_path / name, relative, '{"title": "x"}')

    findings = list(
        analysis_check._schema_parity(tmp_path / "stpa", tmp_path / "producer")
    )

    assert [kind for kind, _ in findings] == ["line"]
    assert "identical" in findings[0][1]


def test_doctor_reports_a_schema_hash_mismatch(tmp_path: Path) -> None:
    _schema(tmp_path / "stpa", analysis_check.STPA_SCHEMA, '{"title": "x"}')
    _schema(tmp_path / "producer", analysis_check.PRODUCER_SCHEMA, '{"title": "y"}')

    ((kind, text),) = analysis_check._schema_parity(
        tmp_path / "stpa", tmp_path / "producer"
    )

    assert kind == "problem"
    assert "differs" in text


def test_doctor_reports_a_missing_schema(tmp_path: Path) -> None:
    ((kind, text),) = analysis_check._schema_parity(
        tmp_path / "stpa", tmp_path / "producer"
    )

    assert kind == "problem"
    assert "missing" in text


def _producer_help(tmp_path: Path, options: str) -> Path:
    script = tmp_path / "asago-scenario-generator"
    script.write_text(f"#!{sys.executable}\nprint({options!r})\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IXUSR)
    return script


def test_doctor_accepts_the_analysis_producer_cli(tmp_path: Path) -> None:
    script = _producer_help(tmp_path, "--analysis PATH --output-dir PATH --profile")

    ((kind, _),) = analysis_check._producer_cli(script)

    assert kind == "line"


@pytest.mark.parametrize(
    "options",
    ["--output-dir PATH", "--analysis PATH --output-dir PATH --use-case TEXT"],
)
def test_doctor_rejects_a_producer_without_the_analysis_contract(
    tmp_path: Path, options: str
) -> None:
    ((kind, text),) = analysis_check._producer_cli(_producer_help(tmp_path, options))

    assert kind == "problem"
    assert "analysis contract" in text


def test_doctor_checks_the_configured_approval_and_replay_files(
    pipeline: Pipeline, tmp_path: Path
) -> None:
    pipeline.settings(
        approved_profiles_file=str(tmp_path / "absent.toml"),
        replay=str(tmp_path / "absent.jsonl"),
    )
    config = load_config(pipeline.config_path)

    findings = list(analysis_check._stage_files(config))

    assert [kind for kind, _ in findings] == ["problem", "problem"]
    assert "approved_profiles_file missing" in findings[0][1]
    assert "replay missing" in findings[1][1]


def test_doctor_checks_the_shipped_stpa_and_producer_together() -> None:
    config = load_config(REPO_ROOT / "config" / "projects.yaml")
    stpa = config.repository("stpa").path
    producer = config.repository("producer").path
    if (
        not (stpa / analysis_check.STPA_SCHEMA).is_file()
        or not (producer / analysis_check.PRODUCER_SCHEMA).is_file()
    ):
        pytest.skip("asago-stpa and the producer are not both checked out")

    findings = list(analysis_check._schema_parity(stpa, producer))

    assert [kind for kind, _ in findings] == ["line"]
