"""Offline tests for opting use cases into the score stage."""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import pytest
import yaml
from evaluate_support import WRITERS, read_json
from run_record_builder import create_run_record
from test_score import (  # noqa: F401  # consumer_preflight is an autouse fixture
    TARGET,
    _config,
    _fake_probe_runner,
    _writer,
    consumer_preflight,
)

from asago_orch import __main__ as cli
from asago_orch.config import ConfigError, load_config
from asago_orch.run import RunRunner
from asago_orch.run.evaluate import make_evaluate_runner
from asago_orch.run.score import make_score_runner


def _stages(config, bundle, *, score_calls=None):
    stages = {stage: _writer(writer) for stage, writer in WRITERS.items()}
    stages["evaluate"] = make_evaluate_runner(config, bundle)
    if score_calls is not None:
        stages["score"] = make_score_runner(
            config, bundle, command_runner=_fake_probe_runner(score_calls)
        )
    return stages


def _mutate_score_settings(tmp_path: Path, mutate: Callable[[dict[str, Any]], object]):
    config = _config(tmp_path)
    document = yaml.safe_load(config.source.read_text(encoding="utf-8"))
    score = next(stage for stage in document["stages"] if stage["id"] == "score")
    mutate(score["settings"])
    config.source.write_text(yaml.safe_dump(document), encoding="utf-8")
    return load_config(config.source)


def _config_without_gold_set(tmp_path: Path):
    return _mutate_score_settings(
        tmp_path, lambda settings: settings["gold_sets"].pop(TARGET)
    )


def _assert_score_not_planned(ledger) -> None:
    document = read_json(ledger.path / "run.json")
    assert document["stages"]["score"] == "not_planned"
    assert document["not_planned"]["score"] == "no_gold_set"
    assert document["observations"]["authored_test_recovery"] == {
        "status": "no_gold_set"
    }


def test_inactive_gold_set_still_plans_through_score(tmp_path: Path) -> None:
    config = _config(tmp_path)
    assert config.stage("score").settings["gold_sets"][TARGET]["active"] is False
    bundle = config.use_case(TARGET)
    ledger = create_run_record(config, tmp_path / "runs", "plan-gold", persist=False)

    planned = RunRunner(
        config,
        ledger,
        use_case=bundle,
        in_process=_stages(config, bundle, score_calls=[]),
    ).plan()

    assert tuple(outcome.stage_id for outcome in planned) == (
        "discover",
        "generate",
        "author",
        "adapt",
        "execute",
        "evaluate",
        "score",
    )


def test_a_use_case_without_gold_ends_at_evaluate_and_records_why(
    tmp_path: Path,
) -> None:
    config = _config_without_gold_set(tmp_path)
    bundle = config.use_case(TARGET)
    ledger = create_run_record(config, tmp_path / "runs", "run-no-gold")

    result = RunRunner(
        config,
        ledger,
        use_case=bundle,
        in_process=_stages(config, bundle),
    ).execute()

    assert result.selected == (
        "discover",
        "generate",
        "author",
        "adapt",
        "execute",
        "evaluate",
    )
    assert result.succeeded == result.selected
    _assert_score_not_planned(ledger)
    assert not (ledger.path / "stages" / "score").exists()


def test_an_earlier_explicit_end_still_records_score_as_not_planned(
    tmp_path: Path,
) -> None:
    config = _config_without_gold_set(tmp_path)
    bundle = config.use_case(TARGET)
    ledger = create_run_record(config, tmp_path / "runs", "run-through-execute")

    result = RunRunner(
        config,
        ledger,
        use_case=bundle,
        in_process=_stages(config, bundle),
    ).execute(to_stage="execute")

    assert result.selected == (
        "discover",
        "generate",
        "author",
        "adapt",
        "execute",
    )
    assert result.succeeded == result.selected
    _assert_score_not_planned(ledger)


@pytest.mark.parametrize(
    ("operation", "selection"),
    [
        ("plan", {"to_stage": "score"}),
        ("execute", {"from_stage": "score"}),
    ],
)
def test_selecting_score_without_gold_fails_before_any_stage_runs(
    tmp_path: Path, operation: str, selection: dict[str, str]
) -> None:
    config = _config_without_gold_set(tmp_path)
    bundle = config.use_case(TARGET)
    ledger = create_run_record(config, tmp_path / "runs", f"refused-{operation}")
    runner = RunRunner(
        config,
        ledger,
        use_case=bundle,
        in_process=_stages(config, bundle),
    )

    with pytest.raises(ConfigError, match=rf"use case '{TARGET}' has no gold set"):
        getattr(runner, operation)(**selection)

    assert all(stage.status == "not_attempted" for stage in ledger.stages)
    assert not (ledger.path / "stages").exists()


def test_selecting_a_later_stage_without_gold_refuses_the_score_in_its_range(
    tmp_path: Path,
) -> None:
    config = _config_without_gold_set(tmp_path)
    document = yaml.safe_load(config.source.read_text(encoding="utf-8"))
    document["stages"].append(
        {
            "id": "report",
            "owner": "orch",
            "mode": "in_process",
            "reads": ["score"],
        }
    )
    config.source.write_text(yaml.safe_dump(document), encoding="utf-8")
    config = load_config(config.source)
    bundle = config.use_case(TARGET)
    ledger = create_run_record(config, tmp_path / "runs", "refused-later-stage")
    runner = RunRunner(
        config,
        ledger,
        use_case=bundle,
        in_process=_stages(config, bundle),
    )

    with pytest.raises(
        ConfigError,
        match=(
            rf"use case '{TARGET}' has no gold set; "
            r"the score stage cannot be selected"
        ),
    ):
        runner.execute(to_stage="report")

    assert all(stage.status == "not_attempted" for stage in ledger.stages)
    assert not (ledger.path / "stages").exists()


def test_missing_gold_sets_setting_ends_the_plan_at_evaluate(tmp_path: Path) -> None:
    config = _mutate_score_settings(
        tmp_path, lambda settings: settings.pop("gold_sets")
    )
    bundle = config.use_case(TARGET)
    ledger = create_run_record(config, tmp_path / "runs", "plan-no-gold-settings")

    planned = RunRunner(
        config,
        ledger,
        use_case=bundle,
        in_process=_stages(config, bundle),
    ).plan()

    assert tuple(outcome.stage_id for outcome in planned) == (
        "discover",
        "generate",
        "author",
        "adapt",
        "execute",
        "evaluate",
    )
    _assert_score_not_planned(ledger)


def test_null_gold_set_entry_is_not_a_gold_set(tmp_path: Path) -> None:
    def null_entry(settings: dict[str, Any]) -> None:
        settings["gold_sets"][TARGET] = None

    config = _mutate_score_settings(tmp_path, null_entry)
    assert config.has_gold_set(TARGET) is False
    bundle = config.use_case(TARGET)
    ledger = create_run_record(config, tmp_path / "runs", "plan-null-gold")

    planned = RunRunner(
        config,
        ledger,
        use_case=bundle,
        in_process=_stages(config, bundle),
    ).plan()

    assert tuple(outcome.stage_id for outcome in planned)[-1] == "evaluate"
    _assert_score_not_planned(ledger)


NO_GOLD = (
    f"error: use case '{TARGET}' has no gold set; the score stage cannot be selected"
)


@pytest.mark.parametrize(
    ("selection", "message"),
    [
        (("--to", "score"), NO_GOLD),
        (("--from", "nope", "--to", "score"), NO_GOLD),
        (("--from", "score", "--to", "evaluate"), NO_GOLD),
        (("--from", "adapt", "--to", "score"), NO_GOLD),
        # Coverage prep checks the stage names first, so its refusals win.
        (
            ("--from", "nope", "--to", "score", "--coverage"),
            "error: unknown stage 'nope'",
        ),
        (
            ("--from", "score", "--to", "evaluate", "--coverage"),
            "error: stage range is reversed: score comes after evaluate",
        ),
        (
            ("--to", "score", "--coverage"),
            "error: --coverage found no component subprocess stage in the "
            "selected range",
        ),
    ],
    ids=[
        "to-score",
        "unknown-from",
        "reversed",
        "from-without-reuse",
        "coverage-unknown-from",
        "coverage-reversed",
        "coverage-prep",
    ],
)
def test_the_cli_refuses_score_without_gold_before_creating_the_run(
    tmp_path: Path, selection: tuple[str, ...], message: str
) -> None:
    config = _config_without_gold_set(tmp_path)
    document = yaml.safe_load(config.source.read_text(encoding="utf-8"))
    document["tools"] = {
        "garak": {"repository": "r", "revision": "0" * 40, "adapter": "adapter"}
    }
    document["default_tools"] = ["garak"]
    config.source.write_text(yaml.safe_dump(document), encoding="utf-8")
    runs = tmp_path / "runs"

    with pytest.raises(SystemExit) as excinfo:
        cli.main(
            [
                "run",
                "--config",
                str(config.source),
                "--runs-dir",
                str(runs),
                "--use-case",
                TARGET,
                "--run-id",
                "cli-no-gold",
                *selection,
            ]
        )

    assert excinfo.value.code == message
    assert not (runs / "cli-no-gold").exists()
    assert not runs.exists() or not any(runs.iterdir())
